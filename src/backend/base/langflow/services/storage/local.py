"""Local file-based storage service for langflow."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import aiofiles
from lfx.services.storage.namespace import remove_namespace_tree

from langflow.logging.logger import logger
from langflow.services.storage.service import StorageService, _refuse_bad_move

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import anyio

    from langflow.services.session.service import SessionService
    from langflow.services.settings.service import SettingsService

# Constants for path parsing
EXPECTED_PATH_PARTS = 2  # Path format: "flow_id/filename"


class LocalStorageService(StorageService):
    """A service class for handling local file storage operations."""

    def __init__(
        self,
        session_service: SessionService,
        settings_service: SettingsService,
    ) -> None:
        """Initialize the local storage service.

        Args:
            session_service: Session service instance
            settings_service: Settings service instance containing configuration
        """
        # Initialize base class with services
        super().__init__(session_service, settings_service)
        # Base class already sets self.data_dir as anyio.Path from settings_service.settings.config_dir

    async def _validated_path(self, flow_id: str, file_name: str) -> anyio.Path:
        """Return a path inside the flow directory or raise if traversal is attempted.

        Centralizes the path-containment check used across every file operation so
        a single bug cannot re-introduce the traversal issue on a subset of methods.
        Both flow_id and file_name must be free of separators / traversal so a
        caller-supplied flow_id like "/etc" cannot collapse data_dir via Path
        joining (absolute segment resets the join).
        """
        if not isinstance(file_name, str) or "/" in file_name or "\\" in file_name or ".." in file_name:
            await logger.aerror(
                f"Invalid file_name contains path separators or traversal sequences: flow_id='{flow_id}'"
            )
            msg = "Invalid file name: contains path separators"
            raise ValueError(msg)

        if (
            not isinstance(flow_id, str)
            or not flow_id
            or "/" in flow_id
            or "\\" in flow_id
            or ".." in flow_id
            or "\x00" in flow_id
        ):
            await logger.aerror("Invalid flow_id contains path separators or traversal sequences")
            msg = "Invalid flow_id: contains path separators"
            raise ValueError(msg)

        folder_path = self.data_dir / flow_id
        file_path = folder_path / file_name

        try:
            resolved_data_dir = await self.data_dir.resolve()
            resolved_file = await file_path.resolve()
            # Containment check is anchored at data_dir, not folder_path: an
            # attacker-controlled flow_id segment must not be allowed to define
            # the boundary it is then compared against.
            if not resolved_file.is_relative_to(resolved_data_dir):
                await logger.aerror(
                    f"Path traversal attempt detected for flow_id='{flow_id}'. "
                    "File path would escape data directory boundary."
                )
                msg = "Invalid file path: path traversal detected"
                raise ValueError(msg)
        except ValueError:
            raise
        except AttributeError:
            resolved_data_dir_str = str(await self.data_dir.resolve())
            resolved_file_str = str(await file_path.resolve())
            if not resolved_file_str.startswith(resolved_data_dir_str):
                await logger.aerror(f"Path traversal attempt detected for flow_id='{flow_id}' (fallback check)")
                msg = "Invalid file path: path traversal detected"
                raise ValueError(msg) from None
        except Exception as e:
            await logger.aerror(f"Error validating file path for flow_id='{flow_id}': {type(e).__name__}")
            msg = "Invalid file path"
            raise ValueError(msg) from e

        return file_path

    def resolve_component_path(self, logical_path: str) -> str:
        """Convert logical path to absolute filesystem path for local storage.

        Args:
            logical_path: Path in format "flow_id/filename"
        Returns:
            str: Absolute filesystem path
        """
        # Split the logical path into flow_id and filename
        parts = logical_path.split("/", 1)
        if len(parts) != EXPECTED_PATH_PARTS:
            # Handle edge case - return as-is if format is unexpected
            return logical_path

        flow_id, file_name = parts
        return self.build_full_path(flow_id, file_name)

    def build_full_path(self, flow_id: str, file_name: str) -> str:
        """Build the full path of a file in the local storage."""
        return str(self.data_dir / flow_id / file_name)

    def parse_file_path(self, full_path: str) -> tuple[str, str]:
        r"""Parse a full local storage path to extract flow_id and file_name.

        Uses pathlib.Path for robust cross-platform path handling, including
        Windows paths with backslashes.

        Args:
            full_path: Filesystem path, may or may not include data_dir
                e.g., "/data/user_123/image.png" or "user_123/image.png"
                Also handles Windows paths like "C:\\data\\user_123\\image.png"

        Returns:
            tuple[str, str]: A tuple of (flow_id, file_name)

        Examples:
            >>> parse_file_path("/data/user_123/image.png")  # with data_dir
            ("user_123", "image.png")
            >>> parse_file_path("user_123/image.png")  # without data_dir
            ("user_123", "image.png")
        """
        full_path_obj = Path(full_path)
        data_dir_path = Path(self.data_dir)

        # Remove data_dir prefix if present
        try:
            path_without_prefix = full_path_obj.relative_to(data_dir_path)
        except ValueError:
            path_without_prefix = full_path_obj

        # Normalize to forward slashes for consistent handling
        path_str = str(path_without_prefix).replace("\\", "/")

        if "/" not in path_str:
            return "", path_str

        flow_id, file_name = path_str.rsplit("/", 1)
        return flow_id, file_name

    async def save_file(self, flow_id: str, file_name: str, data: bytes, *, append: bool = False) -> None:
        """Save a file in the local storage.

        Args:
            flow_id: The identifier for the flow.
            file_name: The name of the file to be saved.
            data: The byte content of the file.
            append: If True, append to existing file; if False, overwrite.

        Raises:
            FileNotFoundError: If the specified flow does not exist.
            IsADirectoryError: If the file name is a directory.
            PermissionError: If there is no permission to write the file.
            ValueError: If path traversal is detected (security violation).
        """
        # SECURITY: Validate BEFORE creating any directories to prevent race conditions
        # and path traversal. Shared with all other read/write/delete entry points so
        # the storage boundary cannot be bypassed by any single call site.
        file_path = await self._validated_path(flow_id, file_name)
        folder_path = self.data_dir / flow_id
        await folder_path.mkdir(parents=True, exist_ok=True)

        try:
            mode = "ab" if append else "wb"
            async with aiofiles.open(str(file_path), mode) as f:
                await f.write(data)
            action = "appended to" if append else "saved"
            await logger.ainfo(f"File {file_name} {action} successfully in flow {flow_id}.")
        except Exception:
            logger.exception(f"Error saving file {file_name} in flow {flow_id}")
            raise

    async def save_upload_stream(self, flow_id: str, file_name: str, chunks: AsyncIterator[bytes]) -> int:
        """Stream an upload into a file of its own, then rename it into place, and return its size.

        Writing the live file chunk by chunk let two uploads of one name append into the same
        file, and left half a file where an upload failed. A rename shows a reader the whole old
        file or the whole new one, as ``move_file`` does: the last upload to finish wins whole,
        as on S3. The partial file sits outside every namespace, so no listing shows it.
        """
        file_path = await self._validated_path(flow_id, file_name)
        await (self.data_dir / flow_id).mkdir(parents=True, exist_ok=True)
        partials = self.data_dir / ".uploads"
        await partials.mkdir(exist_ok=True)
        partial = partials / f"{uuid.uuid4().hex}.part"
        written = 0
        try:
            async with aiofiles.open(str(partial), "wb") as f:
                async for chunk in chunks:
                    await f.write(chunk)
                    written += len(chunk)
            await partial.replace(file_path)
        except BaseException:
            with contextlib.suppress(OSError):
                await partial.unlink()
            raise
        await logger.ainfo(f"File {file_name} saved successfully in flow {flow_id}.")
        return written

    async def move_file(self, source_namespace: str, target_namespace: str, file_name: str) -> None:
        """Move a file between namespaces with a rename.

        See ``StorageService.move_file``. A rename is atomic within a filesystem and both
        namespaces sit under ``data_dir``, so a reader sees either the whole previous file
        or the whole new one. ``save_file`` cannot promise that: it opens the final path in
        ``"wb"`` or ``"ab"`` and writes into the live file.
        """
        _refuse_bad_move(source_namespace, target_namespace, file_name)
        source = await self._validated_path(source_namespace, file_name)
        target = await self._validated_path(target_namespace, file_name)
        await (self.data_dir / target_namespace).mkdir(parents=True, exist_ok=True)
        try:
            await source.replace(target)
        except FileNotFoundError:
            if await self._has_object(target_namespace, file_name):
                return
            raise
        await logger.ainfo(f"File {file_name} moved from {source_namespace} to {target_namespace}")

    async def get_file(self, flow_id: str, file_name: str) -> bytes:
        """Retrieve a file from the local storage.

        Args:
            flow_id: The identifier for the flow.
            file_name: The name of the file to be retrieved.

        Returns:
            The byte content of the file.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError: If path traversal is detected (security violation).
        """
        file_path = await self._validated_path(flow_id, file_name)
        if not await file_path.exists():
            await logger.awarning(f"File {file_name} not found in flow {flow_id}.")
            msg = f"File {file_name} not found in flow {flow_id}"
            raise FileNotFoundError(msg)

        async with aiofiles.open(str(file_path), "rb") as f:
            content = await f.read()

        logger.debug(f"File {file_name} retrieved successfully from flow {flow_id}.")
        return content

    async def get_file_stream(
        self, flow_id: str, file_name: str, chunk_size: int = 8192, *, offset: int = 0
    ) -> AsyncIterator[bytes]:
        """Retrieve a file from storage as a stream."""
        file_path = await self._validated_path(flow_id, file_name)
        if not await file_path.exists():
            await logger.awarning(f"File {file_name} not found in flow {flow_id}.")
            msg = f"File {file_name} not found in flow {flow_id}"
            raise FileNotFoundError(msg)

        async with aiofiles.open(str(file_path), "rb") as f:
            await f.seek(offset)
            while True:
                chunk = await f.read(chunk_size)
                if not chunk:
                    break
                yield chunk

    async def list_files(self, flow_id: str) -> list[str]:
        """List all files in a specific flow directory.

        Args:
            flow_id: The identifier for the flow.

        Returns:
            List of file names in the flow directory.
        """
        if not isinstance(flow_id, str):
            flow_id = str(flow_id)

        folder_path = self.data_dir / flow_id
        if not await folder_path.exists() or not await folder_path.is_dir():
            # A missing flow directory is the normal state for a flow with no
            # attachments (the directory is created on first upload), so this
            # is debug-level information, not a warning.
            await logger.adebug(f"Flow {flow_id} directory does not exist.")
            return []

        try:
            files = [p.name async for p in folder_path.iterdir() if await p.is_file()]
        except Exception:  # noqa: BLE001
            logger.exception(f"Error listing files in flow {flow_id}")
            return []
        else:
            await logger.ainfo(f"Listed {len(files)} files in flow {flow_id}.")
            return files

    async def delete_file(self, flow_id: str, file_name: str) -> None:
        """Delete a file from the local storage.

        Args:
            flow_id: The identifier for the flow.
            file_name: The name of the file to be deleted.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError: If path traversal is detected (security violation).
        """
        file_path = await self._validated_path(flow_id, file_name)
        if await file_path.exists():
            await file_path.unlink()
            await logger.ainfo(f"File {file_name} deleted successfully from flow {flow_id}.")
        else:
            await logger.awarning(f"Attempted to delete non-existent file {file_name} in flow {flow_id}.")

    async def get_file_size(self, flow_id: str, file_name: str) -> int:
        """Get the size of a file in bytes.

        Args:
            flow_id: The identifier for the flow.
            file_name: The name of the file.

        Returns:
            The size of the file in bytes.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError: If path traversal is detected (security violation).
        """
        file_path = await self._validated_path(flow_id, file_name)
        if not await file_path.exists():
            await logger.awarning(f"File {file_name} not found in flow {flow_id}.")
            msg = f"File {file_name} not found in flow {flow_id}"
            raise FileNotFoundError(msg)

        try:
            file_size_stat = await file_path.stat()
        except Exception:
            logger.exception(f"Error getting size of file {file_name} in flow {flow_id}")
            raise
        else:
            return file_size_stat.st_size

    async def delete_namespace(self, namespace: str) -> int:
        """Remove the whole ``data_dir/<namespace>`` tree, nested files included."""
        root = Path(str(await self.data_dir.resolve()))
        return await asyncio.to_thread(remove_namespace_tree, root, namespace)

    async def teardown(self) -> None:
        """Perform any cleanup operations when the service is being torn down."""
        # No specific teardown actions required for local
