import asyncio
import hashlib
import os
import re
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from http import HTTPStatus
from io import BytesIO
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from lfx.log.logger import logger
from lfx.services.settings.service import SettingsService
from lfx.utils.file_path_security import flow_storage_scope
from lfx.utils.helpers import build_content_type_from_extension
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from langflow.api.utils import (
    EMPTY_FILE_DETAIL,
    CurrentActiveUser,
    DbSession,
    ValidatedFileName,
    ValidatedFolderName,
    build_content_disposition,
    release_db_transaction,
)
from langflow.api.v1.schemas import UploadFileResponse
from langflow.services.auth.context import current_auth_is_restricted_api_key
from langflow.services.authorization import FlowAction, ensure_flow_permission
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.user.model import User, UserRead
from langflow.services.deps import get_settings_service, get_storage_service
from langflow.services.storage.service import StorageService
from langflow.services.task.temp_flow_cleanup import UPLOAD_TIME_FORMAT

router = APIRouter(tags=["Files"], prefix="/files")


def _spooled_sha256(handle) -> str:
    """The SHA-256 of an upload's spooled body, for a name when it came without one, rewound for the save."""
    from langflow.api.v2.files import UPLOAD_READ_CHUNK

    digest = hashlib.sha256()
    handle.seek(0)
    while chunk := handle.read(UPLOAD_READ_CHUNK):
        digest.update(chunk)
    handle.seek(0)
    return digest.hexdigest()


async def _get_file_with_legacy_fallback(
    storage_service: StorageService,
    *,
    namespace: str,
    legacy_namespace: str,
    file_name: str,
) -> bytes:
    """Read a typed object first, then its pre-typing legacy location."""
    try:
        return await storage_service.get_file(flow_id=namespace, file_name=file_name)
    except FileNotFoundError:
        return await storage_service.get_file(flow_id=legacy_namespace, file_name=file_name)


async def _legacy_flow_storage_allowed(session: DbSession, flow_id: UUID) -> bool:
    """Return whether a flow's raw legacy namespace cannot be a user's namespace."""
    return await session.get(User, flow_id) is None


async def _get_flow_file(
    storage_service: StorageService, flow_id: UUID, file_name: str, *, allow_legacy: bool = True
) -> bytes:
    if not allow_legacy:
        return await storage_service.get_file(flow_id=flow_storage_scope(flow_id), file_name=file_name)
    return await _get_file_with_legacy_fallback(
        storage_service,
        namespace=flow_storage_scope(flow_id),
        legacy_namespace=str(flow_id),
        file_name=file_name,
    )


async def _list_flow_files(storage_service: StorageService, flow_id: UUID, *, allow_legacy: bool = True) -> list[str]:
    """List new and legacy flow attachments, preferring the typed copy of a duplicate name."""
    typed_files = await storage_service.list_files(flow_id=flow_storage_scope(flow_id))
    legacy_files = await storage_service.list_files(flow_id=str(flow_id)) if allow_legacy else []
    return list(dict.fromkeys([*typed_files, *legacy_files]))


async def _delete_flow_file(
    storage_service: StorageService, flow_id: UUID, file_name: str, *, allow_legacy: bool = True
) -> None:
    """Delete from the namespace that contains the attachment, leaving any other copy intact."""
    namespace = flow_storage_scope(flow_id)
    try:
        await storage_service.get_file_size(flow_id=namespace, file_name=file_name)
    except FileNotFoundError:
        if allow_legacy:
            namespace = str(flow_id)
    await storage_service.delete_file(flow_id=namespace, file_name=file_name)


def _get_allowed_profile_picture_folders(settings_service: SettingsService) -> set[str]:
    """Return the set of allowed profile picture folders.

    This enumerates subdirectories under the profile_pictures directory in both
    the user's config_dir and the package's bundled assets. This makes the API
    flexible (users may add new folders under config_dir/profile_pictures) while
    still safe because we only ever serve files contained within the resolved
    base directory and validate path containment below.

    If no directories can be found (unexpected), fall back to the curated
    defaults {"People", "Space"} shipped with Langflow.
    """
    allowed: set[str] = set()
    try:
        # Config-provided folders
        config_dir = Path(settings_service.settings.config_dir)
        cfg_base = config_dir / "profile_pictures"
        if cfg_base.exists():
            allowed.update({p.name for p in cfg_base.iterdir() if p.is_dir()})
        # Package-provided folders
        from langflow.initial_setup import setup

        pkg_base = Path(setup.__file__).parent / "profile_pictures"
        if pkg_base.exists():
            allowed.update({p.name for p in pkg_base.iterdir() if p.is_dir()})
    except Exception as _:
        import logging

        logger = logging.getLogger(__name__)
        logger.exception("Exception occurred while getting allowed profile picture folders")

    # Sensible defaults ensure tests and OOTB behavior
    return allowed or {"People", "Space"}


# Create dep that gets the flow_id from the request
# then finds it in the database and returns it while
# using the current user as the owner
async def get_flow(
    flow_id: UUID,
    current_user: CurrentActiveUser,
    session: DbSession,
):
    # AttributeError: 'SelectOfScalar' object has no attribute 'first'
    flow = await session.get(Flow, flow_id)
    # Return 404 for both non-existent flows and unauthorized access to prevent information disclosure
    if not flow or flow.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Flow not found")
    if current_auth_is_restricted_api_key():
        session.expunge(flow)
        await session.rollback()
    return flow


async def get_readable_flow(
    flow: Annotated[Flow, Depends(get_flow)],
    current_user: CurrentActiveUser,
    session: DbSession,
):
    if current_auth_is_restricted_api_key():
        if flow in session:
            session.expunge(flow)
        await session.rollback()
        await ensure_flow_permission(
            current_user,
            FlowAction.READ,
            flow_id=flow.id,
            flow_user_id=flow.user_id,
            workspace_id=flow.workspace_id,
            folder_id=flow.folder_id,
        )
    return flow


async def get_flow_for_image(flow_id: str, current_user: CurrentActiveUser, session: DbSession):
    try:
        parsed_flow_id = UUID(flow_id.removeprefix("flow-"))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Flow not found") from exc
    flow = await get_flow(parsed_flow_id, current_user, session)
    return await get_readable_flow(flow, current_user, session)


class _InvalidUploadBoundary(MultiPartException):
    """Malformed framing on a flow upload."""

    def __init__(self) -> None:
        super().__init__("Invalid multipart formatting")


# The body cap counts the multipart delimiters and part headers too; the stored file is checked exactly.
_MULTIPART_FRAMING_ALLOWANCE = 64 * 1024


class _UploadTooLarge(MultiPartException):
    """A flow upload body past the route's size limit."""

    def __init__(self, max_size_mb: int) -> None:
        super().__init__(_too_large_detail(max_size_mb))


def _too_large_detail(max_size_mb: int) -> str:
    return f"File size is larger than the maximum file size {max_size_mb}MB."


def _upload_boundary(request: Request) -> bytes:
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" not in content_type or "boundary=" not in content_type:
        raise HTTPException(
            status_code=422, detail="Content-Type header must be 'multipart/form-data' with a boundary parameter."
        )

    boundary = content_type.rsplit("boundary=", 1)[-1].strip()
    if not re.fullmatch(r"[\w\-]{1,70}", boundary):
        raise HTTPException(status_code=422, detail="Invalid boundary format")

    return f"--{boundary}".encode()


async def _validated_upload_stream(
    request: Request, boundary: bytes, max_size_mb: int | None = None
) -> AsyncGenerator[bytes, None]:
    """Validate the first and last delimiters as the parser spools the file, and stop a body past the limit."""
    closing_boundary = boundary + b"--"
    tail_size = len(closing_boundary) + 2
    prefix = tail = b""
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if max_size_mb is not None and received > max_size_mb * 1024 * 1024 + _MULTIPART_FRAMING_ALLOWANCE:
            raise _UploadTooLarge(max_size_mb)
        if len(prefix) < len(boundary):
            prefix += chunk[: len(boundary) - len(prefix)]
            if not boundary.startswith(prefix):
                raise _InvalidUploadBoundary
        tail = (tail + chunk[-tail_size:])[-tail_size:]
        yield chunk
    if prefix != boundary or not tail.endswith((closing_boundary, closing_boundary + b"\r\n")):
        raise _InvalidUploadBoundary


@router.post(
    "/upload/{flow_id}",
    status_code=HTTPStatus.CREATED,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "file": {"type": "string", "title": "File", "contentMediaType": "application/octet-stream"}
                        },
                        "required": ["file"],
                    }
                }
            },
        }
    },
)
async def upload_file(
    *,
    request: Request,
    flow: Annotated[Flow, Depends(get_flow)],
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
) -> UploadFileResponse:
    # Writing a file to a flow's storage is a flow mutation: enforce WRITE so
    # the external access ceiling (e.g. a "viewer") cannot upload via this route.
    flow_id = flow.id
    await ensure_flow_permission(
        current_user,
        FlowAction.WRITE,
        flow_id=flow_id,
        flow_user_id=flow.user_id,
        workspace_id=flow.workspace_id,
        folder_id=flow.folder_id,
    )

    # Return the connection used by the flow lookup to the pool before reading the upload.
    await release_db_transaction(session)

    try:
        max_file_size_upload = settings_service.settings.max_file_size_upload
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    # A declared UploadFile parameter makes FastAPI parse the form before running auth dependencies.
    form = await _parse_upload_form(request)
    try:
        file = _form_upload_file(form)
        return await _store_flow_upload(file, flow_id, current_user, storage_service, max_file_size_upload)
    finally:
        await form.close()


async def _parse_upload_form(request: Request, *, max_size_mb: int | None = None) -> FormData:
    boundary = _upload_boundary(request)
    parser = MultiPartParser(request.headers, _validated_upload_stream(request, boundary, max_size_mb))
    try:
        return await parser.parse()
    except _InvalidUploadBoundary as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc
    except _UploadTooLarge as exc:
        raise HTTPException(status_code=413, detail=exc.message) from exc
    except MultiPartException as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc
    except MultipartParseError as exc:
        raise HTTPException(status_code=400, detail="There was an error parsing the body") from exc


def _form_upload_file(form: FormData) -> UploadFile:
    file = form.get("file")
    if not isinstance(file, UploadFile):
        error = (
            {"type": "missing", "msg": "Field required"}
            if file is None
            else {"type": "value_error", "msg": "Expected an uploaded file"}
        )
        raise RequestValidationError([{**error, "loc": ("body", "file")}])
    return file


async def _store_flow_upload(
    file: UploadFile,
    flow_id: UUID,
    current_user: User | UserRead,
    storage_service: StorageService,
    max_size_mb: int,
    *,
    unguessable_name: bool = False,
) -> UploadFileResponse:
    if file.size == 0:
        raise HTTPException(status_code=400, detail=EMPTY_FILE_DETAIL)

    if file.size is not None and file.size > max_size_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail=_too_large_detail(max_size_mb))

    from langflow.api.v2.files import save_file_routine  # v2's router imports would loop back here

    try:
        now = datetime.now(tz=timezone.utc)
        file_name = file.filename or await asyncio.to_thread(_spooled_sha256, file.file)
        if unguessable_name:
            # The public run accepts any name in the flow's folder, so a visitor's key must not be guessable.
            # Stamped in UTC: the expiry sweep may run on a replica in another time zone.
            full_file_name = f"{now.strftime(UPLOAD_TIME_FORMAT)}_{uuid4().hex}_{file_name}"
        else:
            full_file_name = f"{now.astimezone().strftime(UPLOAD_TIME_FORMAT)}_{file_name}"
        folder = flow_storage_scope(flow_id)
        # Streamed as the v2 route streams: reading the body whole took an Editor's memory up by
        # twice the file's size.
        await save_file_routine(file, storage_service, current_user, file_name=full_file_name, namespace=folder)
        return UploadFileResponse(flow_id=str(flow_id), file_path=f"{folder}/{full_file_name}")
    except Exception as e:
        # The raw error can name the storage's address, bucket and key, no use to whoever uploaded.
        await logger.aexception("Error saving an upload to a flow's storage")
        raise HTTPException(status_code=500, detail="Error saving the file") from e


@router.get("/download/{flow_id}/{file_name}")
async def download_file(
    file_name: ValidatedFileName,
    flow: Annotated[Flow, Depends(get_readable_flow)],
    *,
    session: DbSession = None,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
):
    # Authorization handled by get_flow dependency
    extension = file_name.split(".")[-1]

    if not extension:
        raise HTTPException(status_code=500, detail=f"Extension not found for file {file_name}")
    try:
        content_type = build_content_type_from_extension(extension)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if not content_type:
        raise HTTPException(status_code=500, detail=f"Content type not found for extension {extension}")

    try:
        allow_legacy = session is not None and await _legacy_flow_storage_allowed(session, flow.id)
        file_content = await _get_flow_file(storage_service, flow.id, file_name, allow_legacy=allow_legacy)
        headers = {
            "Content-Disposition": build_content_disposition(file_name),
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(file_content)),
        }
        return StreamingResponse(BytesIO(file_content), media_type=content_type, headers=headers)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/images/{flow_id}/{file_name}")
async def download_image(
    file_name: ValidatedFileName,
    # Security: resolve flow through get_flow so image access requires authentication and owner match.
    flow: Annotated[Flow, Depends(get_flow_for_image)],
    *,
    session: DbSession = None,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
):
    """Download image from storage for browser rendering."""
    extension = file_name.split(".")[-1]

    if not extension:
        raise HTTPException(status_code=500, detail=f"Extension not found for file {file_name}")
    try:
        content_type = build_content_type_from_extension(extension)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if not content_type:
        raise HTTPException(status_code=500, detail=f"Content type not found for extension {extension}")
    if not content_type.startswith("image"):
        raise HTTPException(status_code=500, detail=f"Content type {content_type} is not an image")

    try:
        allow_legacy = session is not None and await _legacy_flow_storage_allowed(session, flow.id)
        file_content = await _get_flow_file(storage_service, flow.id, file_name, allow_legacy=allow_legacy)
        # Defense-in-depth: a tenant-uploaded SVG/HTML served inline with a renderable content type
        # would execute scripts in the app origin if opened directly. nosniff stops MIME sniffing
        # and Content-Disposition: attachment forces a download on direct navigation (so any script
        # cannot run in-origin). <img>/blob embedding -- the intended use -- is unaffected.
        return StreamingResponse(
            BytesIO(file_content),
            media_type=content_type,
            headers={"X-Content-Type-Options": "nosniff", "Content-Disposition": "attachment"},
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/profile_pictures/{folder_name}/{file_name}")
async def download_profile_picture(
    folder_name: ValidatedFolderName,
    file_name: ValidatedFileName,
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
):
    """Download profile picture from local filesystem.

    Profile pictures are first looked up in config_dir/profile_pictures/,
    then fallback to the package's bundled profile_pictures directory.
    """
    try:
        # Only allow specific folder names (dynamic from config + package)
        allowed_folders = _get_allowed_profile_picture_folders(settings_service)
        if folder_name not in allowed_folders:
            raise HTTPException(status_code=400, detail=f"Folder must be one of: {', '.join(sorted(allowed_folders))}")

        # SECURITY: Extract only the final path component to prevent path traversal.
        # This is defense-in-depth on top of ValidatedFileName/ValidatedFolderName.
        safe_folder = Path(folder_name).name
        safe_file = Path(file_name).name

        extension = safe_file.split(".")[-1]
        config_dir = settings_service.settings.config_dir

        # SECURITY: use os.path.realpath + startswith — the sanitiser pattern
        # recognised by CodeQL's py/path-injection analysis. realpath canonicalises
        # the path and resolves symlinks, so the subsequent startswith check is
        # robust against both traversal sequences and symlink-based escapes.
        # os.path.join is deliberate here (PTH118) to match CodeQL's sanitiser model.
        allowed_base = os.path.realpath(os.path.join(str(config_dir), "profile_pictures"))  # noqa: PTH118
        candidate = os.path.realpath(os.path.join(allowed_base, safe_folder, safe_file))  # noqa: PTH118
        if candidate != allowed_base and not candidate.startswith(allowed_base + os.sep):
            raise HTTPException(status_code=404, detail="Profile picture not found")
        file_path = Path(candidate)

        # Fallback to package bundled profile pictures if not found in config_dir
        if not file_path.exists():
            from langflow.initial_setup import setup

            package_base = os.path.realpath(str(Path(setup.__file__).parent / "profile_pictures"))
            package_candidate = os.path.realpath(os.path.join(package_base, safe_folder, safe_file))  # noqa: PTH118
            if package_candidate != package_base and not package_candidate.startswith(package_base + os.sep):
                raise HTTPException(status_code=404, detail="Profile picture not found")

            package_path = Path(package_candidate)
            if package_path.exists():
                file_path = package_path
            else:
                raise HTTPException(status_code=404, detail=f"Profile picture {safe_folder}/{safe_file} not found")

        content_type = build_content_type_from_extension(extension)
        # Read file directly from local filesystem using async file operations
        file_content = await anyio.Path(file_path).read_bytes()
        return StreamingResponse(BytesIO(file_content), media_type=content_type)

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/profile_pictures/list")
async def list_profile_pictures(
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
):
    """List profile pictures from local filesystem.

    Profile pictures are first looked up in config_dir/profile_pictures/,
    then fallback to the package's bundled profile_pictures directory.
    """
    try:
        config_dir = settings_service.settings.config_dir
        config_path = Path(config_dir)  # type: ignore[arg-type]

        # Build list for all allowed folders (dynamic)
        allowed_folders = _get_allowed_profile_picture_folders(settings_service)

        results: list[str] = []
        cfg_base = config_path / "profile_pictures"
        if cfg_base.exists():
            for folder in sorted(allowed_folders):
                p = cfg_base / folder
                if p.exists():
                    results += [f"{folder}/{f.name}" for f in p.iterdir() if f.is_file()]

        # Fallback to package if config_dir produced no results
        if not results:
            from langflow.initial_setup import setup

            package_base = Path(setup.__file__).parent / "profile_pictures"
            for folder in sorted(allowed_folders):
                p = package_base / folder
                if p.exists():
                    results += [f"{folder}/{f.name}" for f in p.iterdir() if f.is_file()]
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    return {"files": results}


@router.get("/list/{flow_id}")
async def list_files(
    flow: Annotated[Flow, Depends(get_readable_flow)],
    *,
    session: DbSession = None,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
):
    try:
        allow_legacy = session is not None and await _legacy_flow_storage_allowed(session, flow.id)
        files = await _list_flow_files(storage_service, flow.id, allow_legacy=allow_legacy)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    return {"files": files}


@router.delete("/delete/{flow_id}/{file_name}")
async def delete_file(
    file_name: ValidatedFileName,
    flow: Annotated[Flow, Depends(get_flow)],
    *,
    session: DbSession = None,
    current_user: CurrentActiveUser,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
):
    # Deleting a file from a flow's storage mutates the flow's attachments;
    # enforce WRITE so the external access ceiling (e.g. a "viewer") is honored.
    await ensure_flow_permission(
        current_user,
        FlowAction.WRITE,
        flow_id=flow.id,
        flow_user_id=flow.user_id,
        workspace_id=flow.workspace_id,
        folder_id=flow.folder_id,
    )
    try:
        allow_legacy = session is not None and await _legacy_flow_storage_allowed(session, flow.id)
        await _delete_flow_file(storage_service, flow.id, file_name, allow_legacy=allow_legacy)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    return {"message": f"File {file_name} deleted successfully"}
