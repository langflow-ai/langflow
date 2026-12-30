"""Storage service for langflow.

``StorageReadiness`` is the single readiness-probe result type, defined in
``lfx.services.storage.service`` and re-exported here so langflow backends and
the production preflight share one type rather than two structurally-identical
copies.
"""

from __future__ import annotations

import uuid
from abc import abstractmethod
from typing import TYPE_CHECKING

import anyio
from lfx.services.storage.namespace import validate_namespace
from lfx.services.storage.service import StorageReadiness

from langflow.services.base import Service

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from langflow.services.session.service import SessionService
    from langflow.services.settings.service import SettingsService

__all__ = ["StorageReadiness", "StorageService", "validate_namespace"]


def _refuse_bad_move(source_namespace: str, target_namespace: str, file_name: str) -> None:
    """Refuse a move that names no file, or moves a file onto itself.

    An empty name, ``.`` or ``..`` resolves to a directory on local disk, not a file, so a
    rename would carry every staged file across at once, unverified. A move onto itself
    would, in the read-write-delete default, delete the only copy.
    """
    if file_name in {"", ".", ".."}:
        msg = "move_file needs a file name"
        raise ValueError(msg)
    if source_namespace == target_namespace:
        msg = f"move_file of {file_name} names the same namespace as source and target"
        raise ValueError(msg)


class StorageService(Service):
    """Storage service for langflow."""

    name = "storage_service"

    def __init__(self, session_service: SessionService, settings_service: SettingsService):
        self.settings_service = settings_service
        self.session_service = session_service
        self.data_dir: anyio.Path = anyio.Path(settings_service.settings.config_dir)
        self.set_ready()

    async def check_readiness(self) -> StorageReadiness:
        """Probe whether this storage backend is usable, for production preflight.

        The default implementation targets a local filesystem ``data_dir``: it
        creates the directory if needed, writes and deletes a sentinel file to
        prove the backend is writable. Object-store backends (e.g. S3) override
        this with a credentials + reachability probe.
        """
        backend = getattr(self.settings_service.settings, "storage_type", "local")
        try:
            await self.data_dir.mkdir(parents=True, exist_ok=True)
            sentinel = self.data_dir / f".langflow-preflight-{uuid.uuid4().hex}"
            await sentinel.write_bytes(b"ok")
            await sentinel.unlink()
        except OSError as exc:
            reason = getattr(exc, "strerror", None) or str(exc)
            return StorageReadiness(
                ok=False,
                backend=backend,
                detail=f"{self.data_dir} is not writable ({reason})",
                reason="unwritable",
            )
        return StorageReadiness(ok=True, backend=backend, detail=f"writable ({self.data_dir})")

    @abstractmethod
    def build_full_path(self, flow_id: str, file_name: str) -> str:
        raise NotImplementedError

    @abstractmethod
    def parse_file_path(self, full_path: str) -> tuple[str, str]:
        """Parse a full storage path to extract flow_id and file_name.

        Args:
            full_path: Full path as returned by build_full_path

        Returns:
            tuple[str, str]: A tuple of (flow_id, file_name)

        Raises:
            ValueError: If the path format is invalid or doesn't match expected structure
        """
        raise NotImplementedError

    def set_ready(self) -> None:
        self.ready = True

    @abstractmethod
    async def save_file(self, flow_id: str, file_name: str, data: bytes, *, append: bool = False) -> None:
        raise NotImplementedError

    async def save_upload_stream(self, flow_id: str, file_name: str, chunks: AsyncIterator[bytes]) -> int:
        """Save an upload from a stream of chunks, replacing any file there, and return its size.

        Holds one chunk in memory at a time, so a large upload does not need that much memory.
        """
        written = 0
        append = False
        async for chunk in chunks:
            await self.save_file(flow_id, file_name, chunk, append=append)
            append = True
            written += len(chunk)
        if not append:  # an empty upload is still a file
            await self.save_file(flow_id, file_name, b"")
        return written

    @abstractmethod
    async def get_file(self, flow_id: str, file_name: str) -> bytes:
        raise NotImplementedError

    @abstractmethod
    def get_file_stream(
        self, flow_id: str, file_name: str, chunk_size: int = 8192, *, offset: int = 0
    ) -> AsyncIterator[bytes]:
        """Retrieve a file as a stream of chunks.

        Args:
            flow_id: The flow/user identifier for namespacing
            file_name: The name of the file to retrieve
            chunk_size: Size of chunks to yield (default: 8192 bytes)
            offset: Where in the file to start, without reading what comes before it

        Yields:
            bytes: Chunks of the file content

        Raises:
            FileNotFoundError: If the file does not exist
        """
        raise NotImplementedError

    @abstractmethod
    async def list_files(self, flow_id: str) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    async def get_file_size(self, flow_id: str, file_name: str):
        raise NotImplementedError

    async def get_file_md5(self, flow_id: str, file_name: str) -> str | None:  # noqa: ARG002
        """The file's MD5 when the backend already has it, or None when it would have to read the file."""
        return None

    @abstractmethod
    async def delete_file(self, flow_id: str, file_name: str) -> None:
        raise NotImplementedError

    async def create_upload_link(
        self,
        flow_id: str,  # noqa: ARG002
        file_name: str,  # noqa: ARG002
        *,
        expires_in: int = 3600,  # noqa: ARG002
        md5: str | None = None,  # noqa: ARG002
    ) -> str | None:
        """A URL that accepts a ``PUT`` of this one file, or ``None`` when the backend has none.

        A deploy copies a project's documents into the environment that serves it. Where the
        target can mint one of these, the bytes go straight from the source to the target's
        own store and no credential for it ever reaches the sender. Where it cannot, the
        answer is ``None`` and the caller sends the bytes the long way instead, so the return
        value is what selects the transport and no configuration flag has to say.

        The default is ``None``: a backend has to be able to hand out a scoped, expiring write
        before it says it can. ``md5``, when given, is the file's checksum for the backend to
        store with it, so ``get_file_md5`` can answer later without reading the file.
        """
        return None

    async def namespace_in_use(self, namespace: str) -> bool:
        """Check for existing files before assigning a storage namespace to a new flow."""
        return bool(await self.list_files(validate_namespace(namespace)))

    async def _has_object(self, namespace: str, file_name: str) -> bool:
        """Whether anything is stored under this key."""
        try:
            await self.get_file_size(flow_id=namespace, file_name=file_name)
        except FileNotFoundError:
            return False
        return True

    async def move_file(self, source_namespace: str, target_namespace: str, file_name: str) -> None:
        """Move a stored file into another namespace under the same name.

        A deploy stages a project's files under the copy job's own namespace and moves
        them onto the keys flows read only once the whole set has landed, so a cancelled
        copy is never half visible: until the move, flows go on reading what was there.

        Idempotent. A source that is already gone with the file in place at the target
        counts as a move that happened, which is what lets a promote interrupted partway
        be re-run without recording how far it got.

        The default reads the file and writes it back, holding it in memory, and exists so
        that a backend outside this repo keeps working rather than hitting an abstract
        method. Both shipped backends override it with a rename or a server-side copy.

        Raises:
            ValueError: If ``file_name`` is empty or the two namespaces are the same (see
                ``_refuse_bad_move``).
        """
        _refuse_bad_move(source_namespace, target_namespace, file_name)
        try:
            data = await self.get_file(flow_id=source_namespace, file_name=file_name)
        except FileNotFoundError:
            if await self._has_object(target_namespace, file_name):
                return
            raise
        await self.save_file(flow_id=target_namespace, file_name=file_name, data=data)
        await self.delete_file(flow_id=source_namespace, file_name=file_name)

    async def delete_namespace(self, namespace: str) -> int:
        """Delete every object stored under a flow or user namespace and return how many were removed.

        ``namespace`` must be a UUID string. The default implementation deletes the
        flat file list; backends that can store nested keys override it.
        """
        validated = validate_namespace(namespace)
        removed = 0
        for file_name in await self.list_files(validated):
            await self.delete_file(validated, file_name)
            removed += 1
        return removed

    @abstractmethod
    async def teardown(self) -> None:
        raise NotImplementedError
