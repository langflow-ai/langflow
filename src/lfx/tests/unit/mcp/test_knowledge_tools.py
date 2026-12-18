"""Knowledge base tools: file types, embedding choices and names, checked the way the server and the UI do."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from lfx.mcp.server import client_scope
from lfx.mcp.tools._common import ToolCallError, ToolInputError

from tests.unit.mcp.fake_langflow import FakeLangflow, Request, api_error

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from lfx.mcp.client import LangflowAPIError

FILE = "66666666-6666-4666-8666-666666666666"
FILES_API = "/api/v2/files"
KBS = "/knowledge_bases/"
EMBEDDINGS = [
    {"provider": "OpenAI", "is_configured": True, "models": [{"model_name": "text-embedding-3-small"}]},
    {"provider": "Cohere", "is_configured": False, "models": [{"model_name": "embed-english-v3.0"}]},
]


@pytest.fixture
def fake() -> FakeLangflow:
    fake = FakeLangflow()
    fake.on("GET", "/config", {"max_file_size_upload": 1})
    fake.on("GET", "/models", EMBEDDINGS)
    fake.on("POST", KBS, {"dir_name": "my_kb", "name": "my kb", "status": "empty"})
    fake.on("POST", "/knowledge_bases/my_kb/ingest", {"id": "job-1"})
    return fake


@pytest.fixture
def local_server(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in ("lfx.mcp.tools.files", "lfx.mcp.tools.knowledge"):
        monkeypatch.setattr(f"{module}.in_http_request", lambda: False)


@pytest.mark.usefixtures("local_server")
async def test_a_local_file_of_a_type_the_ui_refuses_fails_before_creation(fake: FakeLangflow, tmp_path: Path) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    image = tmp_path / "pixel.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match=r"pixel\.png.*\.txt.*\.pdf.*\.yml"):
            await create_knowledge_base("my kb", "OpenAI", "text-embedding-3-small", paths=[str(image)])

    assert fake.sent("POST", KBS) == []


async def test_an_uploaded_file_of_a_type_the_ui_refuses_fails_before_download(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    fake.on("GET", FILES_API, [{"id": FILE, "name": "pixel", "path": "user-1/pixel.png"}])
    fake.on("GET", f"{FILES_API}/{FILE}", (b"\x89PNG", "image/png"))
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match=r"pixel\.png.*\.docx"):
            await create_knowledge_base("my kb", "OpenAI", "text-embedding-3-small", file_ids=[FILE])

    assert fake.sent("GET", f"{FILES_API}/{FILE}") == []
    assert fake.sent("POST", KBS) == []


@pytest.mark.usefixtures("local_server")
async def test_an_accepted_extension_counts_in_any_case(fake: FakeLangflow, tmp_path: Path) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    notes = tmp_path / "NOTES.MD"
    notes.write_text("# notes", encoding="utf-8")
    async with client_scope(fake):
        result = await create_knowledge_base("my kb", "OpenAI", "text-embedding-3-small", paths=[str(notes)])

    assert result["files_queued"] == 1


@pytest.mark.parametrize("provider", ["Nope", "Cohere"])
async def test_an_embedding_provider_that_is_not_configured_fails_before_creation(
    fake: FakeLangflow, provider: str
) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    async with client_scope(fake):
        with pytest.raises(ToolInputError, match=rf"'{provider}'.*OpenAI"):
            await create_knowledge_base("my kb", provider, "text-embedding-3-small")

    assert fake.sent("GET", "/models")[0].params == {"model_type": "embeddings"}
    assert fake.sent("POST", KBS) == []


async def test_an_unknown_embedding_model_fails_before_creation(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    async with client_scope(fake):
        with pytest.raises(ToolInputError, match=r"'text-embedding-9'.*text-embedding-3-small"):
            await create_knowledge_base("my kb", "OpenAI", "text-embedding-9")

    assert fake.sent("POST", KBS) == []


async def test_the_provider_matches_in_any_case_and_is_sent_as_the_server_spells_it(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    async with client_scope(fake):
        await create_knowledge_base("my kb", "openai", "text-embedding-3-small")

    assert fake.sent("POST", KBS)[0].json["embedding_provider"] == "OpenAI"


def _refuse_connection(_request: Request) -> None:
    msg = "POST /knowledge_bases/my_kb/ingest failed: connection reset"
    raise RuntimeError(msg)


@pytest.mark.parametrize("failure", [api_error(500, "storage down"), _refuse_connection])
async def test_a_failed_ingest_start_deletes_the_new_knowledge_base(
    fake: FakeLangflow, failure: LangflowAPIError | Callable[[Request], None]
) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    fake.on("GET", FILES_API, [{"id": FILE, "name": "facts", "path": "user-1/facts.txt"}])
    fake.on("GET", f"{FILES_API}/{FILE}", (b"facts", "text/plain"))
    fake.on("POST", "/knowledge_bases/my_kb/ingest", failure)
    fake.on("DELETE", "/knowledge_bases/my_kb", {"message": "deleted"})
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=r"starting ingestion failed.*deleted.*name can be used again"):
            await create_knowledge_base("my kb", "OpenAI", "text-embedding-3-small", file_ids=[FILE])

    assert len(fake.sent("DELETE", "/knowledge_bases/my_kb")) == 1


async def test_a_failed_cleanup_says_the_knowledge_base_is_still_there(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    fake.on("GET", FILES_API, [{"id": FILE, "name": "facts", "path": "user-1/facts.txt"}])
    fake.on("GET", f"{FILES_API}/{FILE}", (b"facts", "text/plain"))
    fake.on("POST", "/knowledge_bases/my_kb/ingest", api_error(500, "storage down"))
    fake.on("DELETE", "/knowledge_bases/my_kb", api_error(500, "locked"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=r"Deleting it also failed.*Langflow UI"):
            await create_knowledge_base("my kb", "OpenAI", "text-embedding-3-small", file_ids=[FILE])


@pytest.mark.parametrize(("given", "stored"), [("zzh-data sp 8512d", "zzh-data_sp_8512d"), (" my\tkb ", "my_kb")])
async def test_get_knowledge_base_accepts_the_name_shown_in_langflow(
    fake: FakeLangflow, given: str, stored: str
) -> None:
    from lfx.mcp.tools.knowledge import get_knowledge_base

    fake.on("GET", f"/knowledge_bases/{stored}", {"dir_name": stored, "name": stored.replace("_", " "), "chunks": 4})
    fake.on("GET", f"/knowledge_bases/{stored}/runs", {"runs": []})
    async with client_scope(fake):
        result = await get_knowledge_base(given)

    assert result["kb_name"] == stored
    assert result["chunks"] == 4


async def test_a_stored_name_that_kept_its_spaces_is_still_found(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import get_knowledge_base

    fake.on("GET", "/knowledge_bases/old%20kb", {"dir_name": "old kb", "name": "old kb", "status": "ready"})
    fake.on("GET", "/knowledge_bases/old%20kb/runs", {"runs": []})
    async with client_scope(fake):
        result = await get_knowledge_base("old kb")

    assert result["kb_name"] == "old kb"
    assert fake.sent("GET", "/knowledge_bases/old_kb") == []
