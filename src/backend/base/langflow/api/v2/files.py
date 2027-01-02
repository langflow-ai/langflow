import asyncio
import hashlib
import io
import re
import sys
import unicodedata
import uuid
import zipfile
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import anyio
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from lfx.log.logger import logger
from lfx.utils.file_path_security import user_storage_scope, user_storage_scope_for_path
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select

from langflow.api.schemas import UploadFileResponse
from langflow.api.utils import EMPTY_FILE_DETAIL, CurrentActiveUser, DbSession, build_content_disposition
from langflow.services.auth.context import current_auth_is_restricted_api_key
from langflow.services.authorization import FileAction, ensure_file_permission
from langflow.services.authorization.credentials import ensure_mcp_credential_file_access, is_mcp_credential_file
from langflow.services.authorization.fetch import authorized_or_owner_scoped, deny_to_404
from langflow.services.authorization.listing import (
    filter_visible_resources,
    restrict_to_owned_or_visible_scope,
    visible_scope_prefilter,
)
from langflow.services.creation_hooks import (
    RESOURCE_FILE,
    PostCreationContext,
    registered_post_creation_hooks,
    run_post_creation_hooks,
)
from langflow.services.database.models.file.model import File as UserFile
from langflow.services.database.models.user.model import User, UserRead
from langflow.services.deletion_hooks import DeletionContext, run_post_deletion_after_commit, run_pre_deletion_hooks
from langflow.services.deps import get_settings_service, get_storage_service
from langflow.services.settings.service import SettingsService
from langflow.services.storage.local import LocalStorageService
from langflow.services.storage.s3 import S3StorageService
from langflow.services.storage.service import StorageService

router = APIRouter(tags=["Files"], prefix="/files")

# Set the static name of the MCP servers file
MCP_SERVERS_FILE = "_mcp_servers"
SAMPLE_DATA_DIR = Path(__file__).parent / "sample_data"
MAX_FILENAME_BYTES = 255
UPLOAD_READ_CHUNK = 1024 * 1024
_UNSAFE_ARCHIVE_NAME_CHARS = re.compile(r'[\\/\x00-\x1f\x7f-\x9f<>:"|?*]')
_WINDOWS_DEVICE_NAME = re.compile(
    r"^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³])(?=[ .]|$)",
    re.IGNORECASE,
)
_UNSAFE_UNICODE_CATEGORIES = frozenset({"Cf", "Zl", "Zp"})
# Windows refuses these in a file name and drops a trailing space or period; a colon writes into another file.
_WINDOWS_UNSTORABLE_NAME = re.compile(r'[<>:"|?*\x00-\x1f]|[ .]$')
_WINDOWS_LOCAL_DISK = sys.platform == "win32"


def _truncate_utf8(value: str, max_bytes: int) -> str:
    return value.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def _replace_unsafe_archive_chars(value: str) -> str:
    value = _UNSAFE_ARCHIVE_NAME_CHARS.sub("_", value)
    return "".join("_" if unicodedata.category(char) in _UNSAFE_UNICODE_CATEGORIES else char for char in value)


def _safe_archive_member_name(name: str, *, extension: str = "", collision_suffix: str = "") -> str:
    """Return a portable ZIP member name of at most 255 UTF-8 bytes."""
    safe_name = _replace_unsafe_archive_chars(name).replace("..", "_").strip(" .") or "file"
    safe_extension = _replace_unsafe_archive_chars(extension).replace("..", "_").rstrip(" .")
    # Long legacy extensions must leave room for a nonempty stem and the
    # collision suffix, which can be added to an otherwise 255-byte name.
    tail = collision_suffix + _truncate_utf8(
        safe_extension, MAX_FILENAME_BYTES - len(collision_suffix.encode("utf-8")) - len("file")
    )
    stem_budget = MAX_FILENAME_BYTES - len(tail.encode("utf-8"))
    safe_name = _truncate_utf8(safe_name, stem_budget).rstrip(" .") or "file"
    if _WINDOWS_DEVICE_NAME.match(safe_name):
        safe_name = _truncate_utf8(f"_{safe_name}", stem_budget).rstrip(" .")
    return f"{safe_name}{tail}"


def _validate_file_name(name: str | None) -> str:
    """Apply the same path and length rules to uploads and renames."""
    if (
        not name
        or any(char in name for char in ("..", "/", "\\", "\x00", "\n", "\r"))
        or any(unicodedata.category(char) in _UNSAFE_UNICODE_CATEGORIES for char in name)
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid file name: paths, '..', NUL, CR/LF, and unsafe Unicode formatting are forbidden.",
        )
    if len(name.encode("utf-8")) > MAX_FILENAME_BYTES:
        raise HTTPException(status_code=400, detail="File name is too long. Maximum 255 bytes allowed.")

    basename = Path(name).name
    if not basename or basename in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid file name after sanitization")

    if _WINDOWS_DEVICE_NAME.match(basename):
        raise HTTPException(status_code=400, detail=f"Invalid file name. '{basename}' is a reserved system name.")
    return basename


def _require_storable_name(name: str, storage_service: StorageService) -> None:
    """Refuse a name a Windows server's own disk cannot hold as given, before anything is written."""
    if (
        _WINDOWS_LOCAL_DISK
        and isinstance(storage_service, LocalStorageService)
        and _WINDOWS_UNSTORABLE_NAME.search(name)
    ):
        raise HTTPException(
            status_code=400,
            detail='Invalid file name: on this Windows server a name cannot contain < > : " | ? *, '
            "a control character such as a tab, or end with a space or a period.",
        )


def is_permanent_storage_failure(error: Exception) -> bool:
    """Check if a storage deletion error is a permanent failure (file/storage gone).

    Permanent failures are safe to delete from DB because the file/storage is already gone.
    Transient failures (network, permissions) should keep DB record for retry.

    Args:
        error: The exception raised during storage deletion

    Returns:
        True if this is a permanent failure (safe to delete from DB), False otherwise
    """
    # Check for standard Python file not found errors (local storage)
    if isinstance(error, FileNotFoundError):
        return True

    # Check for S3 error codes (boto3/aiobotocore)
    # S3 errors have a 'response' attribute with Error.Code
    if hasattr(error, "response"):
        response = error.response
        if isinstance(response, dict):
            error_code = response.get("Error", {}).get("Code")
            # Permanent failures: file/bucket doesn't exist
            if error_code in ("NoSuchBucket", "NoSuchKey", "404"):
                return True

    # Fallback: Check error message for known permanent failure patterns
    # This is less ideal but provides a safety net for edge cases
    error_str = str(error)
    permanent_patterns = ("NoSuchBucket", "NoSuchKey", "not found", "FileNotFoundError")

    return any(pattern in error_str for pattern in permanent_patterns)


async def get_mcp_file(current_user: CurrentActiveUser, *, extension: bool = False) -> str:
    # Create a unique MCP servers file with the user id appended
    return f"{MCP_SERVERS_FILE}_{current_user.id!s}" + (".json" if extension else "")


async def _validate_uploaded_mcp_config(file: UploadFile) -> dict[str, dict]:
    """Validate an uploaded MCP servers config against MCPServerConfig.

    Security: the uploaded bytes become the user's MCP servers config, whose
    ``command``/``args`` are later spawned via the stdio transport. The structured
    ``/api/v2/mcp/servers`` endpoints validate each entry with ``MCPServerConfig``
    (command allow-list, arg/env checks); this file-upload path must apply the SAME
    validation so it cannot be used to bypass the allow-list and run an arbitrary
    command on the server. Rewinds the file so the subsequent save re-reads it.
    """
    import json

    from pydantic import ValidationError

    from langflow.api.v2.schemas import MCPServerConfig

    raw = await file.read()
    await file.seek(0)
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid MCP servers config: not valid JSON") from exc
    servers = parsed.get("mcpServers") if isinstance(parsed, dict) else None
    if not isinstance(servers, dict):
        raise HTTPException(status_code=422, detail="Invalid MCP servers config: expected an 'mcpServers' object")
    for name, cfg in servers.items():
        try:
            MCPServerConfig.model_validate(cfg)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid MCP server '{name}': {exc}") from exc
    return servers


async def byte_stream_generator(file_input, chunk_size: int = 8192) -> AsyncGenerator[bytes, None]:
    """Convert bytes object or stream into an async generator that yields chunks."""
    if isinstance(file_input, bytes):
        # Handle bytes object
        for i in range(0, len(file_input), chunk_size):
            yield file_input[i : i + chunk_size]
    # Handle stream object
    elif hasattr(file_input, "read"):
        while True:
            chunk = await file_input.read(chunk_size) if callable(file_input.read) else file_input.read(chunk_size)
            if not chunk:
                break
            yield chunk
    else:
        # Handle async iterator
        async for chunk in file_input:
            yield chunk


async def _release_restricted_file_reads(session: DbSession, *files: UserFile) -> None:
    """Keep loaded rows usable while enforcement opens its own read session."""
    if current_auth_is_restricted_api_key():
        for file in files:
            session.expunge(file)
        await session.rollback()


async def fetch_file_object(file_id: uuid.UUID, current_user: CurrentActiveUser, session: DbSession):
    # Share-aware fetch. Under the OSS pass-through this keeps the existing
    # owner-scoped query (cannot widen visibility). Authorization plugins set
    # ``SUPPORTS_CROSS_USER_FETCH=True`` so a share grant can resolve here.
    file = await authorized_or_owner_scoped(
        session,
        UserFile,
        id_column=col(UserFile.id),
        resource_id=file_id,
        owner_column=col(UserFile.user_id),
        owner_id=current_user.id,
    )

    # Check if the file exists
    if not file:
        raise HTTPException(status_code=404, detail="File not found")

    await _release_restricted_file_reads(session, file)
    await ensure_mcp_credential_file_access(
        user_id=current_user.id,
        names=(file.name, file.path),
        session=session,
    )
    return file


def _user_file_namespace(path: str, owner_id: uuid.UUID) -> str:
    """Use the recorded path's typed namespace, or its legacy raw user namespace."""
    return user_storage_scope_for_path(path, owner_id)


async def _upload_chunks(file) -> AsyncIterator[bytes]:
    while chunk := await file.read(UPLOAD_READ_CHUNK):
        yield chunk
    # Write File can upload the destination itself. Windows requires its read
    # handle to be closed before local storage replaces it with the staged file.
    await file.close()


def _spooled_md5(handle) -> str:
    """The MD5 of an upload's spooled body, read from its start and rewound for the save."""
    digest = hashlib.md5(usedforsecurity=False)
    handle.seek(0)
    while chunk := handle.read(UPLOAD_READ_CHUNK):
        digest.update(chunk)
    handle.seek(0)
    return digest.hexdigest()


async def save_file_routine(
    file,
    storage_service,
    current_user: User | UserRead,
    file_content=None,
    file_name=None,
    *,
    append: bool = False,
    namespace: str | None = None,
):
    """Save file content to storage, consuming and closing streamed uploads."""
    file_id = uuid.uuid4()

    if not file_name:
        file_name = file.filename
    flow_id = namespace or user_storage_scope(current_user.id)

    # Read in pieces: FastAPI has the body on disk by now, and reading it whole is what takes
    # an Editor down once an upload is bigger than its memory.
    # shortcut: an append still reads the whole body. Local disk could stream it too, if a
    # large append ever needs to.
    if not file_content and not append:
        try:
            if isinstance(storage_service, S3StorageService):
                # S3 labels each object with its MD5. Known before the upload starts, the label goes
                # on with it; known only at the end, it costs a copy of the whole object, which took
                # a 900 MB upload past an OpenShift route's 30 s. Reading the spooled body is local.
                md5 = await asyncio.to_thread(_spooled_md5, file.file)
                await storage_service.save_upload_stream(flow_id, file_name, _upload_chunks(file), md5=md5)
            else:
                await storage_service.save_upload_stream(flow_id, file_name, _upload_chunks(file))
        finally:
            # Storage and checksum failures can happen before the first chunk is requested.
            with anyio.CancelScope(shield=True):
                await file.close()
        return file_id, file_name

    await storage_service.save_file(
        flow_id=flow_id,
        file_name=file_name,
        data=file_content or await file.read(),
        append=append,
    )

    return file_id, file_name


@router.post("", status_code=HTTPStatus.CREATED)
@router.post("/", status_code=HTTPStatus.CREATED)
async def upload_user_file(
    file: Annotated[UploadFile, File(...)],
    session: DbSession,
    current_user: CurrentActiveUser,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
    *,
    append: bool = False,
    ephemeral: bool = False,
) -> UploadFileResponse:
    """Upload a file for the current user and track it in the database."""
    await ensure_file_permission(
        current_user,
        FileAction.CREATE,
        file_user_id=current_user.id,
    )
    # Get the max allowed file size from settings (in MB)
    try:
        max_file_size_upload = settings_service.settings.max_file_size_upload
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Settings error: {e}") from e

    # Validate that a file is actually provided
    if not file or not file.filename:
        raise HTTPException(status_code=400, detail="No file provided")

    if file.size == 0:
        raise HTTPException(status_code=400, detail=EMPTY_FILE_DETAIL)

    # Validate file size (convert MB to bytes)
    if file.size > max_file_size_upload * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail=f"File size is larger than the maximum file size {max_file_size_upload}MB.",
        )

    # Create a new database record for the uploaded file.
    try:
        new_filename = _validate_file_name(file.filename)
        await ensure_mcp_credential_file_access(user_id=current_user.id, names=(new_filename,), session=session)

        # Enforce unique constraint on name, except for the special _mcp_servers file
        try:
            root_filename, file_extension = new_filename.rsplit(".", 1)
        except ValueError:
            root_filename, file_extension = new_filename, ""

        # Special handling for the MCP servers config file: always keep the same root filename
        mcp_file = await get_mcp_file(current_user)
        mcp_file_ext = await get_mcp_file(current_user, extension=True)

        # Initialize existing_file for append mode
        existing_file = None

        if new_filename == mcp_file_ext:
            # Honor the MCP-servers lock on this path too. The structured
            # /api/v2/mcp/servers endpoints reject non-superuser writes when the lock
            # is on, but this branch writes the same _mcp_servers_<uid>.json that
            # get_server_list reads — so without the same guard a non-superuser could
            # replace their MCP config via the file-upload path while it's locked.
            from langflow.api.v2.mcp import ensure_mcp_stdio_access, is_mcp_servers_locked

            if is_mcp_servers_locked(settings_service.settings) and not current_user.is_superuser:
                raise HTTPException(
                    status_code=403,
                    detail="MCP server configuration is locked. "
                    "Contact an administrator to manage external MCP servers.",
                )
            # Validate the uploaded MCP servers config before storing it, so this
            # path can't bypass the command allow-list enforced by the structured
            # /api/v2/mcp/servers endpoints (otherwise an attacker-supplied command
            # would later be spawned via the stdio transport -> RCE).
            servers = await _validate_uploaded_mcp_config(file)
            for server_config in servers.values():
                ensure_mcp_stdio_access(server_config, current_user, settings_service.settings)
            # Check if an existing record exists; if so, delete it to replace with the new one
            existing_mcp_file = await get_file_by_name(mcp_file, current_user, session)
            if existing_mcp_file:
                await delete_file(existing_mcp_file.id, current_user, session, storage_service)
                # Flush the session to ensure the deletion is committed before creating the new file
                await session.flush()
            unique_filename = new_filename
        elif append:
            # In append mode, check if file exists and reuse the same filename
            existing_file = await get_file_by_name(root_filename, current_user, session)
            if existing_file:
                if current_auth_is_restricted_api_key():
                    await ensure_mcp_credential_file_access(
                        user_id=current_user.id, names=(existing_file.name, existing_file.path), session=session
                    )
                # File exists, append to it by reusing the same filename
                # Extract the filename from the path
                unique_filename = Path(existing_file.path).name
            else:
                # File doesn't exist yet, create new one with extension
                unique_filename = f"{root_filename}.{file_extension}" if file_extension else root_filename
        else:
            # For normal files, ensure unique name by appending a count if necessary
            stmt = select(UserFile).where(
                col(UserFile.name).like(f"{root_filename}%"), UserFile.user_id == current_user.id
            )
            existing_files = await session.exec(stmt)
            files = existing_files.all()  # Fetch all matching records

            if files:
                counts = []

                # Extract the count from the filename
                for my_file in files:
                    match = re.search(r"\((\d+)\)(?=\.\w+$|$)", my_file.name)
                    if match:
                        counts.append(int(match.group(1)))

                count = max(counts) if counts else 0
                root_filename = f"{root_filename} ({count + 1})"

            # Create the unique filename with extension for storage
            unique_filename = f"{root_filename}.{file_extension}" if file_extension else root_filename

        # The duplicate suffix can push an otherwise valid upload past the
        # filesystem's single-segment byte limit.
        _validate_file_name(unique_filename)
        _require_storable_name(unique_filename, storage_service)

        storage_namespace = (
            _user_file_namespace(existing_file.path, current_user.id)
            if existing_file
            else user_storage_scope(current_user.id)
        )
        if current_auth_is_restricted_api_key():
            if existing_file is not None:
                session.expunge(existing_file)
                await session.rollback()
                await ensure_file_permission(
                    current_user,
                    FileAction.WRITE,
                    file_id=existing_file.id,
                    file_user_id=existing_file.user_id,
                )
            else:
                # Ephemeral files have no permission-bearing row. A create
                # grant may create a new path, but cannot replace or append to
                # an existing path that has no resolvable resource identity.
                try:
                    await storage_service.get_file_size(flow_id=storage_namespace, file_name=unique_filename)
                except FileNotFoundError:
                    pass
                else:
                    raise HTTPException(status_code=403, detail="Existing file requires write permission")

        # Claim the name in the database before writing any bytes. Two uploads of the same
        # name can both pick it before either row exists; if the row were only inserted after
        # the write, the upload that loses the insert (409) could still be the last to write,
        # and the accepted row would point at the rejected upload's content. The claim is
        # committed right away so it does not hold the database write lock during the upload.
        reserved_file = None
        if not ephemeral and not (append and existing_file):
            reserved_file = UserFile(
                id=uuid.uuid4(),
                user_id=current_user.id,
                name=root_filename,
                path=f"{storage_namespace}/{unique_filename}",
                size=0,
            )
            session.add(reserved_file)
            try:
                await session.commit()
            except IntegrityError as db_err:
                await session.rollback()
                raise HTTPException(
                    status_code=409,
                    detail=f"Another upload named {unique_filename} finished first. Upload again to save a new copy.",
                ) from db_err

        async def discard_reservation() -> None:
            # The claim was committed before the write, so a failed upload has to remove it,
            # or the name stays taken by a row whose file was never stored.
            if reserved_file is None:
                return
            try:
                await session.rollback()
                stmt = select(UserFile).where(UserFile.id == reserved_file.id, UserFile.size == 0)
                pending = (await session.exec(stmt)).first()
                if pending is not None:
                    await session.delete(pending)
                    await session.commit()
            except Exception:  # noqa: BLE001
                await session.rollback()
                await logger.aerror(f"Failed to release the reserved file name {unique_filename}")

        # Read file content, save with unique filename, and compute file size in one routine
        try:
            file_id, stored_file_name = await save_file_routine(
                file,
                storage_service,
                current_user,
                file_name=unique_filename,
                append=append,
                namespace=storage_namespace,
            )
            file_size = await storage_service.get_file_size(
                flow_id=storage_namespace,
                file_name=stored_file_name,
            )
        except FileNotFoundError as e:
            # S3 bucket doesn't exist or file not found, or file was uploaded but can't be found
            await discard_reservation()
            raise HTTPException(status_code=404, detail=str(e)) from e
        except PermissionError as e:
            # Access denied or invalid credentials - return 500 as this is a server config issue
            await discard_reservation()
            raise HTTPException(status_code=500, detail="Error accessing storage") from e
        except asyncio.CancelledError:
            await asyncio.shield(discard_reservation())
            raise
        except Exception as e:
            # The raw error can name the storage's address, which is no use to whoever uploaded.
            await logger.aexception("Error saving an upload to storage")
            await discard_reservation()
            raise HTTPException(status_code=500, detail="Error accessing storage") from e

        if ephemeral:
            # Ephemeral uploads: file is saved to storage (servable for chat history)
            # but no UserFile record is created (won't appear in "My Files")
            file_path = f"{storage_namespace}/{stored_file_name}"
            return UploadFileResponse(id=file_id, name=root_filename, path=file_path, size=file_size)

        if append and existing_file:
            existing_file.size = file_size
            session.add(existing_file)
            await session.commit()
            await session.refresh(existing_file)
            new_file = existing_file
        elif reserved_file is not None:
            # The row claimed the name before the write; record the stored size.
            reserved_file.size = file_size
            reserved_file.path = f"{storage_namespace}/{stored_file_name}"
            new_file = reserved_file
        else:
            # Create a new file record
            new_file = UserFile(
                id=file_id,
                user_id=current_user.id,
                name=root_filename,
                path=f"{storage_namespace}/{stored_file_name}",
                size=file_size,
            )

        session.add(new_file)
        try:
            await session.flush()
            await session.refresh(new_file)
        except IntegrityError as db_err:
            # Another upload of the same name finished first, and the stored file is now that
            # upload's, so it must stay.
            raise HTTPException(
                status_code=409,
                detail=f"Another upload named {unique_filename} finished first. Upload again to save a new copy.",
            ) from db_err
        except Exception as db_err:
            # Database insert failed - clean up the uploaded file to avoid orphaned files
            try:
                await storage_service.delete_file(flow_id=storage_namespace, file_name=stored_file_name)
            except OSError as e:
                #  If delete fails, just log the error
                await logger.aerror(f"Failed to clean up uploaded file {stored_file_name}: {e}")
            await discard_reservation()

            # The raw error carries the SQL and its parameters, the user's id and the file's path.
            await logger.aexception("Error recording an upload")
            raise HTTPException(status_code=500, detail="Error inserting file metadata into database") from db_err
    except HTTPException:
        # Re-raise HTTP exceptions (like 409 conflicts) without modification
        raise
    except Exception as e:
        # Optionally, you could also delete the file from disk if the DB insert fails.
        raise HTTPException(status_code=500, detail=f"Database error: {e}") from e

    response = UploadFileResponse(id=new_file.id, name=new_file.name, path=new_file.path, size=new_file.size)
    if not existing_file and registered_post_creation_hooks(RESOURCE_FILE):
        # The route only flushed; the request would commit after it returns. Hooks must see a durable row, so commit
        # here, but only when one is registered: stock behaviour is unchanged. An append to an existing file is not
        # a creation.
        await session.commit()
        await run_post_creation_hooks(
            PostCreationContext(
                resource=RESOURCE_FILE,
                resource_id=response.id,
                owner_id=current_user.id,
                name=response.name,
            )
        )
    return response


async def get_file_by_name(
    file_name: str,  # The name of the file to search for
    current_user: CurrentActiveUser,
    session: DbSession,
) -> UserFile | None:
    """Get the file associated with a given file name for the current user."""
    try:
        # Fetch from the UserFile table
        stmt = select(UserFile).where(UserFile.user_id == current_user.id).where(UserFile.name == file_name)
        result = await session.exec(stmt)

        return result.first() or None
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching file: {e}") from e


async def load_sample_files(current_user: CurrentActiveUser, session: DbSession, storage_service: StorageService):
    # Check if the sample files in the SAMPLE_DATA_DIR exist
    for sample_file_path in Path(SAMPLE_DATA_DIR).iterdir():
        sample_file_name = sample_file_path.name
        root_filename, _ = sample_file_name.rsplit(".", 1)

        # Check if the sample file exists in the storage service
        existing_sample_file = await get_file_by_name(
            file_name=root_filename, current_user=current_user, session=session
        )
        if existing_sample_file:
            continue

        # Read the binary data of the sample file
        binary_data = sample_file_path.read_bytes()

        # Write the sample file content to the storage service
        file_id, _ = await save_file_routine(
            sample_file_path,
            storage_service,
            current_user,
            file_content=binary_data,
            file_name=sample_file_name,
        )
        file_size = await storage_service.get_file_size(
            flow_id=user_storage_scope(current_user.id),
            file_name=sample_file_name,
        )
        # Create a UserFile object for the sample file
        sample_file = UserFile(
            id=file_id,
            user_id=current_user.id,
            name=root_filename,
            path=f"{user_storage_scope(current_user.id)}/{sample_file_name}",
            size=file_size,
        )

        session.add(sample_file)

        await session.flush()
        await session.refresh(sample_file)


@router.get("")
@router.get("/", status_code=HTTPStatus.OK)
async def list_files(
    current_user: CurrentActiveUser,
    session: DbSession,
    # storage_service: Annotated[StorageService, Depends(get_storage_service)],
) -> list[UserFile]:
    """List the files available to the current user."""
    if not current_auth_is_restricted_api_key():
        await ensure_file_permission(
            current_user,
            FileAction.READ,
            file_user_id=current_user.id,
        )
    try:
        # Load sample files if they don't exist
        # TODO: Pending further testing
        # await load_sample_files(current_user, session, get_storage_service())
        # Fetch from the UserFile table
        visibility = await visible_scope_prefilter(
            current_user,
            resource_type="file",
            act=FileAction.READ,
        )
        stmt = select(UserFile)
        if visibility is None:
            stmt = stmt.where(UserFile.user_id == current_user.id)
        else:
            # UserFile has no canonical workspace/project columns. Omitting
            # them intentionally keeps domain-only grants owner-scoped.
            stmt = restrict_to_owned_or_visible_scope(
                stmt,
                id_column=UserFile.id,
                owner_clause=UserFile.user_id == current_user.id,
                visibility=visibility,
            )
        results = await session.exec(stmt)

        full_list = list(results)
        if visibility is None and current_auth_is_restricted_api_key():
            full_list = await filter_visible_resources(
                current_user,
                resource_type="file",
                candidates=full_list,
                act=FileAction.READ,
            )

        # Reserved MCP configuration files are internal implementation details.
        # Derive the reserved name from each row's true owner because a widened
        # visibility scope can return files owned by multiple users.
        return [
            file
            for file in full_list
            if file.name != f"{MCP_SERVERS_FILE}_{file.user_id!s}"
            and (
                not current_auth_is_restricted_api_key()
                or not any(is_mcp_credential_file(name) for name in (file.name, file.path))
            )
        ]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error listing files: {e}") from e


def _file_deletion_context(file: UserFile, session: DbSession) -> DeletionContext:
    return DeletionContext(
        resource=RESOURCE_FILE,
        resource_id=file.id,
        owner_id=file.user_id,
        name=file.name,
        session=session,
        extra={"path": file.path},
    )


async def _guard_file_deletion(file: UserFile, session: DbSession) -> None:
    """Pre-deletion hooks: they run before anything of the file is touched, so a refusal leaves it whole."""
    await run_pre_deletion_hooks(_file_deletion_context(file, session))


async def _delete_file_row(file: UserFile, session: DbSession) -> None:
    """The one place a tracked file's row is deleted; post-deletion hooks run once the session commits."""
    context = _file_deletion_context(file, session)
    await session.delete(file)
    run_post_deletion_after_commit(session, context)


@router.delete("/batch/", status_code=HTTPStatus.OK)
async def delete_files_batch(
    file_ids: list[uuid.UUID],
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
):
    """Delete multiple files by their IDs."""
    try:
        # Share-aware fetch: when an authorization plugin supports cross-user
        # access, the SELECT loads by id alone so each row's true owner
        # surfaces and per-row ``ensure_file_permission`` can decide. The OSS
        # pass-through keeps the owner-scoped query.
        from langflow.services.deps import get_authorization_service

        authz = get_authorization_service()
        share_aware = await authz.supports_cross_user_fetch() and await authz.is_enabled()
        stmt = select(UserFile).where(col(UserFile.id).in_(file_ids))
        if not share_aware:
            stmt = stmt.where(col(UserFile.user_id) == current_user.id)
        results = await session.exec(stmt)
        files = results.all()

        if not files:
            raise HTTPException(status_code=404, detail="No files found")

        await _release_restricted_file_reads(session, *files)
        await ensure_mcp_credential_file_access(
            user_id=current_user.id,
            names=(name for file in files for name in (file.name, file.path)),
            session=session,
        )
        # Per-file authorization. Use the true owner so a delete share on
        # someone else's file is enforced against the right object key.
        for file in files:
            await ensure_file_permission(
                current_user,
                FileAction.DELETE,
                file_id=file.id,
                file_user_id=file.user_id,
            )
            await _guard_file_deletion(file, session)

        # Track storage deletion failures
        storage_failures = []
        # Track database deletion failures
        db_failures = []

        # Delete all files from the storage service
        for file in files:
            # Extract just the filename from the path (strip user_id prefix).
            # The file lives under its owner's namespace.
            file_name = Path(file.path).name
            owner_id = _user_file_namespace(file.path, file.user_id)
            storage_deleted = False

            try:
                await storage_service.delete_file(flow_id=owner_id, file_name=file_name)
                storage_deleted = True
            except OSError as err:
                # Check if this is a "permanent" failure where file/storage is gone
                # These are safe to delete from DB even if storage deletion failed
                if is_permanent_storage_failure(err):
                    # File/storage is permanently gone - safe to delete from DB
                    await logger.awarning(
                        "File %s not found in storage (permanent failure), will remove from database: %s",
                        file_name,
                        err,
                    )
                    storage_deleted = True  # Treat as "deleted" for DB purposes
                else:
                    # Transient failure (network, timeout, permissions) - keep in DB for retry
                    storage_failures.append(f"{file_name}: {err}")
                    await logger.awarning(
                        "Failed to delete file %s from storage (transient error, keeping in database for retry): %s",
                        file_name,
                        err,
                    )

            # Only delete from database if storage deletion succeeded OR it was a permanent failure
            if storage_deleted:
                try:
                    await _delete_file_row(file, session)
                except OSError as db_error:
                    # Log database deletion failure but continue processing remaining files
                    db_failures.append(f"{file_name}: {db_error}")
                    await logger.aerror(
                        "Failed to delete file %s from database: %s",
                        file_name,
                        db_error,
                    )

        # If there were storage failures, include them in the response
        if storage_failures:
            await logger.awarning(
                "Batch delete completed with %d storage failures: %s", len(storage_failures), storage_failures
            )
        # If there were database failures, log them
        if db_failures:
            await logger.aerror("Batch delete completed with %d database failures: %s", len(db_failures), db_failures)
            # If all database deletions failed, raise an error
            if len(db_failures) == len(files):
                raise HTTPException(status_code=500, detail=f"Failed to delete any files from database: {db_failures}")

        # Calculate how many files were actually deleted from database
        # Files successfully deleted = total - (kept due to transient storage failures) - (DB deletion failures)
        files_deleted = len(files) - len(storage_failures) - len(db_failures)
        files_kept = len(storage_failures)  # Files with transient storage failures kept in DB

        # Build response message
        if files_deleted == len(files):
            message = f"{files_deleted} files deleted successfully"
        elif files_deleted > 0:
            message = f"{files_deleted} files deleted successfully"
            if files_kept > 0:
                message += f", {files_kept} files kept in database due to transient storage errors (can retry)"
        else:
            message = "No files were deleted from database"

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting files: {e}") from e

    return {"message": message}


@router.post("/batch/", status_code=HTTPStatus.OK)
async def download_files_batch(
    file_ids: list[uuid.UUID],
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
):
    """Download multiple files as a zip file by their IDs."""
    try:
        # Share-aware SELECT so a non-owner with a read share resolves the
        # row; per-row ensure_file_permission below uses the true owner.
        from langflow.services.deps import get_authorization_service

        authz = get_authorization_service()
        share_aware = await authz.supports_cross_user_fetch() and await authz.is_enabled()
        stmt = select(UserFile).where(col(UserFile.id).in_(file_ids))
        if not share_aware:
            stmt = stmt.where(col(UserFile.user_id) == current_user.id)
        results = await session.exec(stmt)
        files = results.all()

        if not files:
            raise HTTPException(status_code=404, detail="No files found")

        await _release_restricted_file_reads(session, *files)
        await ensure_mcp_credential_file_access(
            user_id=current_user.id,
            names=(name for file in files for name in (file.name, file.path)),
            session=session,
        )
        for file in files:
            await ensure_file_permission(
                current_user,
                FileAction.READ,
                file_id=file.id,
                file_user_id=file.user_id,
            )

        # Create a byte stream to hold the ZIP file
        zip_stream = io.BytesIO()

        # Create a ZIP file. Each file is read from its owner's storage
        # namespace, not the actor's.
        used_names: set[str] = set()
        with zipfile.ZipFile(zip_stream, "w") as zip_file:
            for file in files:
                file_content = await storage_service.get_file(
                    flow_id=_user_file_namespace(file.path, file.user_id), file_name=Path(file.path).name
                )

                # Get the file extension from the original filename
                file_extension = Path(file.path).suffix
                # Create the filename with extension
                filename_with_extension = _safe_archive_member_name(file.name, extension=file_extension)
                duplicate = 0
                while unicodedata.normalize("NFC", filename_with_extension).casefold() in used_names:
                    duplicate += 1
                    filename_with_extension = _safe_archive_member_name(
                        file.name, extension=file_extension, collision_suffix=f"_{file.id}_{duplicate}"
                    )
                used_names.add(unicodedata.normalize("NFC", filename_with_extension).casefold())

                # Write the file to the ZIP with the proper extension
                zip_file.writestr(filename_with_extension, file_content)

        # Seek to the beginning of the byte stream
        zip_stream.seek(0)

        # Generate the filename with the current datetime
        current_time = datetime.now(tz=ZoneInfo("UTC")).astimezone().strftime("%Y%m%d_%H%M%S")
        filename = f"{current_time}_langflow_files.zip"

        cd = build_content_disposition(filename)
        return StreamingResponse(
            zip_stream,
            media_type="application/x-zip-compressed",
            headers={"Content-Disposition": cd},
        )

    except HTTPException:
        raise
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=f"File not found: {e}") from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error downloading files: {e}") from e


async def read_file_content(file_stream: AsyncIterable[bytes] | bytes, *, decode: bool = True) -> str | bytes:
    """Read file content from a stream or bytes into a string or bytes.

    Args:
        file_stream: An async iterable yielding bytes or a bytes object.
        decode: If True, decode the content to UTF-8; otherwise, return bytes.

    Returns:
        The file content as a string (if decode=True) or bytes.

    Raises:
        ValueError: If the stream yields non-bytes chunks.
        HTTPException: If decoding fails or an error occurs while reading.
    """
    content = b""
    try:
        if isinstance(file_stream, bytes):
            content = file_stream
        else:
            async for chunk in file_stream:
                if not isinstance(chunk, bytes):
                    msg = "File stream must yield bytes"
                    raise TypeError(msg)
                content += chunk
        if not decode:
            return content
        try:
            return content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=500, detail="Invalid file encoding") from exc
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=f"Error reading file: {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error reading file: {exc}") from exc


@router.get("/{file_id}")
async def download_file(
    file_id: uuid.UUID,
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
    *,
    return_content: bool = False,
):
    """Download a file by its ID or return its content as a string/bytes.

    Args:
        file_id: UUID of the file.
        current_user: Authenticated user.
        session: Database session.
        storage_service: File storage service.
        return_content: If True, return raw content (str) instead of StreamingResponse.

    Returns:
        StreamingResponse for client downloads or str for internal use.
    """
    try:
        # Fetch the file from the DB
        file = await fetch_file_object(file_id, current_user, session)
        if not file:
            raise HTTPException(status_code=404, detail="File not found")

        try:
            await ensure_file_permission(
                current_user,
                FileAction.READ,
                file_id=file.id,
                file_user_id=file.user_id,
            )
        except HTTPException as exc:
            raise deny_to_404(exc, detail="File not found") from exc

        # Resolve the owner's typed or legacy namespace from the recorded path,
        # never the actor's namespace when a file is shared.
        file_name = Path(file.path).name
        owner_id = _user_file_namespace(file.path, file.user_id)

        # If return_content is True, read the file content and return it
        if return_content:
            # For content return, get the full file
            file_content = await storage_service.get_file(flow_id=owner_id, file_name=file_name)
            if file_content is None:
                raise HTTPException(status_code=404, detail="File not found")
            return await read_file_content(file_content, decode=True)

        # Check file exists before streaming (to catch errors before response headers are sent)
        # This is important because once StreamingResponse starts, we can't change the status code
        try:
            await storage_service.get_file_size(flow_id=owner_id, file_name=file_name)
        except FileNotFoundError as e:
            raise HTTPException(status_code=404, detail=f"File not found: {e}") from e

        # Wrap the async generator in byte_stream_generator to ensure proper iteration
        file_stream = storage_service.get_file_stream(flow_id=owner_id, file_name=file_name)
        byte_stream = byte_stream_generator(file_stream)

        # Create the filename with extension
        file_extension = Path(file.path).suffix
        filename_with_extension = f"{file.name}{file_extension}"

        # Return the file as a streaming response
        cd = build_content_disposition(filename_with_extension)
        return StreamingResponse(
            byte_stream,
            media_type="application/octet-stream",
            headers={"Content-Disposition": cd},
        )

    except HTTPException:
        raise
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=f"File not found: {e}") from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error downloading file: {e}") from e


@router.put("/{file_id}")
async def edit_file_name(
    file_id: uuid.UUID,
    name: str,
    current_user: CurrentActiveUser,
    session: DbSession,
) -> UploadFileResponse:
    """Edit the name of a file by its ID."""
    try:
        # Fetch the file from the DB
        file = await fetch_file_object(file_id, current_user, session)
        try:
            await ensure_file_permission(
                current_user,
                FileAction.WRITE,
                file_id=file.id,
                file_user_id=file.user_id,
            )
        except HTTPException as exc:
            raise deny_to_404(exc, detail="File not found") from exc

        # Use the upload rules for display names; batch export makes legacy and
        # platform-specific names portable without changing the stored name.
        _validate_file_name(name)

        # Update the file name
        file.name = name
        session.add(file)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error editing file: {e}") from e

    return UploadFileResponse(id=file.id, name=file.name, path=file.path, size=file.size)


@router.delete("/{file_id}")
async def delete_file(
    file_id: uuid.UUID,
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
):
    """Delete a file by its ID."""
    try:
        # Fetch the file object
        file_to_delete = await fetch_file_object(file_id, current_user, session)
        if not file_to_delete:
            raise HTTPException(status_code=404, detail="File not found")

        try:
            await ensure_file_permission(
                current_user,
                FileAction.DELETE,
                file_id=file_to_delete.id,
                file_user_id=file_to_delete.user_id,
            )
        except HTTPException as exc:
            raise deny_to_404(exc, detail="File not found") from exc
        await _guard_file_deletion(file_to_delete, session)

        # Extract the filename and resolve the owner's typed or legacy namespace
        # from the recorded path when a shared file is deleted by a non-owner.
        file_name = Path(file_to_delete.path).name
        owner_id = _user_file_namespace(file_to_delete.path, file_to_delete.user_id)

        # Delete the file from the storage service first
        storage_deleted = False
        try:
            await storage_service.delete_file(flow_id=owner_id, file_name=file_name)
            storage_deleted = True
        except Exception as err:
            # Check if this is a "permanent" failure where file/storage is gone
            # These are safe to delete from DB even if storage deletion failed
            if is_permanent_storage_failure(err):
                await logger.awarning(
                    "File %s not found in storage (permanent failure), will remove from database: %s",
                    file_name,
                    err,
                )
                storage_deleted = True
            else:
                # Transient failure (network, timeout, permissions) - keep in DB for retry
                await logger.awarning(
                    "Failed to delete file %s from storage (transient error, keeping in database for retry): %s",
                    file_name,
                    err,
                )
                # Don't delete from DB - user can retry
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to delete file from storage. Please try again. Error: {err}",
                ) from err

        # Only delete from database if storage deletion succeeded OR it was a permanent failure
        if storage_deleted:
            try:
                await _delete_file_row(file_to_delete, session)
            except Exception as db_error:
                await logger.aerror(
                    "Failed to delete file %s from database: %s",
                    file_to_delete.name,
                    db_error,
                )
                raise HTTPException(
                    status_code=500, detail=f"Error deleting file from database: {db_error}"
                ) from db_error

            return {"detail": f"File {file_to_delete.name} deleted successfully"}
    except HTTPException:
        # Re-raise HTTPException to avoid being caught by the generic exception handler
        raise
    except Exception as e:
        # Log and return a generic server error
        await logger.aerror("Error deleting file %s: %s", file_id, e)
        raise HTTPException(status_code=500, detail=f"Error deleting file: {e}") from e


@router.delete("")
@router.delete("/", status_code=HTTPStatus.OK)
async def delete_all_files(
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
):
    """Delete all files for the current user."""
    await ensure_file_permission(
        current_user,
        FileAction.DELETE,
        file_user_id=current_user.id,
    )
    try:
        # Fetch all files from the DB
        stmt = select(UserFile).where(UserFile.user_id == current_user.id)
        results = await session.exec(stmt)
        files = results.all()

        await _release_restricted_file_reads(session, *files)
        await ensure_mcp_credential_file_access(
            user_id=current_user.id,
            names=(name for file in files for name in (file.name, file.path)),
            session=session,
        )
        for file in files:
            await _guard_file_deletion(file, session)
        storage_failures = []
        db_failures = []

        # Delete all files from the storage service
        for file in files:
            # Extract just the filename from the path (strip user_id prefix)
            file_name = Path(file.path).name
            storage_deleted = False

            try:
                await storage_service.delete_file(
                    flow_id=_user_file_namespace(file.path, current_user.id), file_name=file_name
                )
                storage_deleted = True
            except OSError as err:
                # Check if this is a "permanent" failure where file/storage is gone
                # These are safe to delete from DB even if storage deletion failed
                if is_permanent_storage_failure(err):
                    # File/storage is permanently gone - safe to delete from DB
                    await logger.awarning(
                        "File %s not found in storage, also removing from database: %s",
                        file_name,
                        err,
                    )
                    storage_deleted = True
                else:
                    # Transient failure (network, timeout, permissions) - keep in DB for retry
                    storage_failures.append(f"{file_name}: {err}")
                    await logger.awarning(
                        "Failed to delete file %s from storage (transient error, keeping in database for retry): %s",
                        file_name,
                        err,
                    )

            # Only delete from database if storage deletion succeeded OR it was a permanent failure
            if storage_deleted:
                try:
                    await _delete_file_row(file, session)
                except OSError as db_error:
                    # Log database deletion failure but continue processing remaining files
                    db_failures.append(f"{file_name}: {db_error}")
                    await logger.aerror(
                        "Failed to delete file %s from database: %s",
                        file_name,
                        db_error,
                    )

        if storage_failures:
            await logger.awarning(
                "Batch delete completed with %d storage failures: %s", len(storage_failures), storage_failures
            )

        if db_failures:
            await logger.aerror("Batch delete completed with %d database failures: %s", len(db_failures), db_failures)
            # If all database deletions failed, raise an error
            if len(db_failures) == len(files):
                raise HTTPException(status_code=500, detail=f"Failed to delete any files from database: {db_failures}")

        # Calculate how many files were actually deleted from database
        # Files successfully deleted = total - (kept due to transient storage failures) - (DB deletion failures)
        files_deleted = len(files) - len(storage_failures) - len(db_failures)
        files_kept = len(storage_failures) + len(db_failures)

        if files_deleted == len(files):
            message = f"All {files_deleted} files deleted successfully"
        elif files_deleted > 0:
            message = f"{files_deleted} files deleted successfully"
            if files_kept > 0:
                message += f", {files_kept} files failed to delete. See logs for details."
        else:
            message = "Failed to delete files. See logs for details."

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting all files: {e}") from e

    return {"message": message}
