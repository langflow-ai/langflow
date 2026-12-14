"""Knowledge base tools: create a knowledge base and ingest files in one call, then check its status.

Files come from the user's Langflow files (file_ids) or, on the local server only,
from local paths. A flow then uses the knowledge base through a Knowledge component
whose ``knowledge_base`` field holds the returned ``kb_name``.
"""

from __future__ import annotations

import mimetypes
import re
from typing import Any
from urllib.parse import quote

from lfx.mcp.client import LangflowAPIError
from lfx.mcp.server import _get_client, _tracked, in_http_request, mcp
from lfx.mcp.tool_meta import tool_kwargs
from lfx.mcp.tools._common import (
    ToolCallError,
    ToolInputError,
    call_api,
    describe_api_error,
    require_text,
    require_uuid,
)
from lfx.mcp.tools.files import max_upload_bytes, read_local_file

_MAX_FILES = 20
_KB_NAME = re.compile(r"^[\w .-]{3,100}$")
_FILES_API = "/api/v2/files"


def _kb_path(kb_name: str) -> str:
    name = str(kb_name or "").strip()
    if not _KB_NAME.fullmatch(name) or ".." in name:
        msg = "kb_name must be 3-100 letters, digits, spaces, '_', '-' or '.'"
        raise ToolInputError(msg)
    return f"/knowledge_bases/{quote(name, safe='')}"


def _check_total(total: int, limit: int) -> int:
    if total > limit:
        msg = "These files together are larger than this server's upload limit; use fewer or smaller files"
        raise ToolInputError(msg)
    return total


async def _collect_files(file_ids: list[str], paths: list[str]) -> list[tuple[str, tuple[str, bytes, str]]]:
    if len(file_ids) + len(paths) > _MAX_FILES:
        msg = f"At most {_MAX_FILES} files per call"
        raise ToolInputError(msg)
    if paths and in_http_request():
        msg = "paths are only accepted by the local (stdio) server; over HTTP upload files first and pass file_ids"
        raise ToolInputError(msg)
    limit = await max_upload_bytes()
    parts: list[tuple[str, tuple[str, bytes, str]]] = []
    total = 0
    if file_ids:
        ids = [require_uuid(file_id, "file_ids") for file_id in file_ids]
        listing = await call_api(_get_client().get(_FILES_API))
        names = {str(item.get("id")): item for item in listing or []}
        for file_id in ids:
            record = names.get(file_id)
            if record is None:
                msg = f"File {file_id} not found in this user's files"
                raise ToolInputError(msg)
            body, _, truncated = await call_api(_get_client().get_bytes(f"{_FILES_API}/{file_id}", max_bytes=limit))
            if truncated:
                msg = f"File {file_id} is larger than this server's upload limit"
                raise ToolInputError(msg)
            total = _check_total(total + len(body), limit)
            name = str(record.get("path") or record.get("name")).rsplit("/", 1)[-1]
            parts.append(("files", (name, body, mimetypes.guess_type(name)[0] or "application/octet-stream")))
    for path in paths:
        local, data = read_local_file(path, limit)
        total = _check_total(total + len(data), limit)
        parts.append(("files", (local.name, data, mimetypes.guess_type(local.name)[0] or "text/plain")))
    return parts


@mcp.tool(**tool_kwargs("create_knowledge_base"))
@_tracked
async def create_knowledge_base(
    name: str,
    embedding_provider: str,
    embedding_model: str,
    file_ids: list[str] | None = None,
    paths: list[str] | None = None,
    chunk_size: int = 1000,
    chunk_overlap: int = 200,
) -> dict[str, Any]:
    """Create a knowledge base and start ingesting files into it, in one call.

    Ingestion runs in the background: check it with get_knowledge_base. To use the
    knowledge base in a flow, set a Knowledge component's knowledge_base field to kb_name.

    Args:
        name: Knowledge base name (3-100 characters).
        embedding_provider: Embedding provider, from list_models with model_type "embeddings".
        embedding_model: Embedding model name from the same list.
        file_ids: Files already uploaded to Langflow (from list_files or upload_file). Max 20 in total.
        paths: Local file paths. Local (stdio) server only.
        chunk_size: Characters per chunk (default 1000).
        chunk_overlap: Characters shared by consecutive chunks (default 200).
    """
    body = {
        "name": require_text(name, "name", max_length=100),
        "embedding_provider": require_text(embedding_provider, "embedding_provider", max_length=100),
        "embedding_model": require_text(embedding_model, "embedding_model", max_length=200),
    }
    files = await _collect_files(file_ids or [], paths or [])
    created = await call_api(_get_client().post("/knowledge_bases/", json_data=body))
    kb_name = created.get("dir_name") or created.get("name")
    result: dict[str, Any] = {"kb_name": kb_name, "name": created.get("name"), "status": created.get("status")}
    if not files:
        result["note"] = "Created empty. Add files later in the Langflow UI."
        return result
    form = {"chunk_size": str(chunk_size), "chunk_overlap": str(chunk_overlap)}
    try:
        job = await _get_client().post_files(f"{_kb_path(kb_name)}/ingest", files=files, data=form)
    except LangflowAPIError as exc:
        msg = f"Knowledge base '{kb_name}' was created, but starting ingestion failed: {describe_api_error(exc)}"
        raise ToolCallError(msg) from exc
    except RuntimeError as exc:
        msg = f"Knowledge base '{kb_name}' was created, but starting ingestion failed: {exc}"
        raise ToolCallError(msg) from exc
    result.update({"status": "ingesting", "ingestion_job_id": job.get("id"), "files_queued": len(files)})
    return result


@mcp.tool(**tool_kwargs("get_knowledge_base"))
@_tracked
async def get_knowledge_base(kb_name: str) -> dict[str, Any]:
    """Get a knowledge base's status, size, embedding model, and its latest ingestion run.

    Args:
        kb_name: The kb_name returned by create_knowledge_base.
    """
    path = _kb_path(kb_name)
    kb = await call_api(_get_client().get(path))
    runs = await call_api(_get_client().get(f"{path}/runs", params={"limit": 1}))
    latest = (runs.get("runs") or [None])[0] if isinstance(runs, dict) else None
    result: dict[str, Any] = {
        "kb_name": kb.get("dir_name") or kb.get("name"),
        "name": kb.get("name"),
        "status": kb.get("status"),
        "failure_reason": kb.get("failure_reason"),
        "chunks": kb.get("chunks"),
        "embedding_provider": kb.get("embedding_provider"),
        "embedding_model": kb.get("embedding_model"),
    }
    if latest:
        result["latest_run"] = {
            "status": latest.get("status"),
            "files_succeeded": latest.get("succeeded"),
            "files_failed": latest.get("failed"),
            "chunks_created": latest.get("chunks_created"),
            "error": latest.get("error_message"),
            "finished_at": latest.get("finished_at"),
        }
    return result
