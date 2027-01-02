"""Data workflow tools: upload, list and read files; create and check knowledge bases."""

from __future__ import annotations

import ctypes
import stat
import sys
import tempfile
from pathlib import Path

import pytest
from lfx.mcp.server import client_scope
from lfx.mcp.tools._common import ToolCallError, ToolInputError

from tests.unit.mcp.fake_langflow import FakeLangflow, api_error

FLOW = "11111111-1111-4111-8111-111111111111"
FILE = "66666666-6666-4666-8666-666666666666"
FILES_API = "/api/v2/files"


@pytest.fixture
def fake() -> FakeLangflow:
    fake = FakeLangflow()
    fake.on("GET", "/config", {"max_file_size_upload": 1})
    fake.on("POST", FILES_API, {"id": FILE, "name": "notes", "path": "user-1/notes.txt", "size": 5})
    return fake


@pytest.fixture
def local_server(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in ("lfx.mcp.tools.files", "lfx.mcp.tools.knowledge"):
        monkeypatch.setattr(f"{module}.in_http_request", lambda: False)


def _file_flow(*, is_list: bool) -> dict:
    field = {"type": "file", "list": is_list, "value": [] if is_list else "", "file_path": [] if is_list else ""}
    node = {"id": "File-1", "data": {"id": "File-1", "type": "File", "node": {"template": {"path": field}}}}
    return {"id": FLOW, "data": {"nodes": [node], "edges": []}}


@pytest.mark.usefixtures("local_server")
async def test_upload_by_path_sends_the_file_and_attaches_it(fake: FakeLangflow, tmp_path: Path) -> None:
    from lfx.mcp.tools.files import upload_file

    source = tmp_path / "notes.txt"
    source.write_text("hello", encoding="utf-8")
    fake.on("GET", f"/flows/{FLOW}", _file_flow(is_list=True))
    fake.on("PATCH", f"/flows/{FLOW}", lambda request: request.json)
    async with client_scope(fake):
        result = await upload_file(path=str(source), attach_to_flow_id=FLOW, attach_to_component_id="File-1")

    sent = fake.sent("POST", FILES_API)[0].files
    assert sent == [("file", ("notes.txt", b"hello", "text/plain"))]
    field = fake.sent("PATCH", f"/flows/{FLOW}")[0].json["data"]["nodes"][0]["data"]["node"]["template"]["path"]
    assert field["value"] == ["notes"]
    assert field["file_path"] == ["user-1/notes.txt"]
    assert result["attached_to"]["field"] == "path"


async def test_attach_target_is_checked_before_anything_is_uploaded(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import upload_file

    fake.on("GET", f"/flows/{FLOW}", _file_flow(is_list=False))
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="Component not found"):
            await upload_file(content="x", file_name="a.txt", attach_to_flow_id=FLOW, attach_to_component_id="File-9")

    assert fake.sent("POST", FILES_API) == []


async def test_a_renamed_upload_keeps_names_and_paths_in_step(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import upload_file

    flow = _file_flow(is_list=True)
    field = flow["data"]["nodes"][0]["data"]["node"]["template"]["path"]
    field.update(value=["notes"], file_path=["user-1/notes.txt"])
    fake.on("GET", f"/flows/{FLOW}", flow)
    fake.on("PATCH", f"/flows/{FLOW}", lambda request: request.json)
    fake.on("POST", FILES_API, {"id": FILE, "name": "notes (1)", "path": "user-1/notes (1).txt", "size": 1})
    async with client_scope(fake):
        await upload_file(content="x", file_name="notes.txt", attach_to_flow_id=FLOW, attach_to_component_id="File-1")

    sent = fake.sent("PATCH", f"/flows/{FLOW}")[0].json["data"]["nodes"][0]["data"]["node"]["template"]["path"]
    assert sent["value"] == ["notes", "notes (1)"]
    assert sent["file_path"] == ["user-1/notes.txt", "user-1/notes (1).txt"]


async def test_attach_saves_only_over_the_flow_it_read(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import upload_file

    version = "77777777-7777-4777-8777-777777777777"
    fake.on("GET", f"/flows/{FLOW}", {**_file_flow(is_list=False), "version_token": version})
    fake.on("PATCH", f"/flows/{FLOW}", lambda request: request.json)
    async with client_scope(fake):
        await upload_file(content="x", file_name="a.txt", attach_to_flow_id=FLOW, attach_to_component_id="File-1")

    assert fake.sent("PATCH", f"/flows/{FLOW}")[0].headers == {"If-Match": f'"{version}"'}


async def test_a_flow_saved_during_attach_is_not_overwritten(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import upload_file

    fake.on("GET", f"/flows/{FLOW}", {**_file_flow(is_list=False), "version_token": FILE})
    fake.on("PATCH", f"/flows/{FLOW}", api_error(409, "flow_version_conflict"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=f"Uploaded as file {FILE}, but attaching it failed: .*not attached"):
            await upload_file(content="x", file_name="a.txt", attach_to_flow_id=FLOW, attach_to_component_id="File-1")

    assert fake.events == []


async def test_attach_retries_once_over_a_flow_saved_in_between(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import upload_file

    tokens = iter(["77777777-7777-4777-8777-777777777771", "77777777-7777-4777-8777-777777777772"] * 3)
    fake.on("GET", f"/flows/{FLOW}", lambda _request: {**_file_flow(is_list=False), "version_token": next(tokens)})
    answers = iter([api_error(409, "flow_version_conflict"), None])

    def patch(request):
        if (error := next(answers)) is not None:
            raise error
        return request.json

    fake.on("PATCH", f"/flows/{FLOW}", patch)
    async with client_scope(fake):
        result = await upload_file(
            content="x", file_name="a.txt", attach_to_flow_id=FLOW, attach_to_component_id="File-1"
        )

    first, second = fake.sent("PATCH", f"/flows/{FLOW}")
    assert first.headers != second.headers
    assert result["attached_to"]["field"] == "path"
    assert len(fake.sent("POST", FILES_API)) == 1


async def test_a_flow_that_keeps_changing_gets_no_attach_and_no_second_upload(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import upload_file

    fake.on("GET", f"/flows/{FLOW}", {**_file_flow(is_list=False), "version_token": FILE})
    fake.on("PATCH", f"/flows/{FLOW}", api_error(409, "flow_version_conflict"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="not attached") as raised:
            await upload_file(content="x", file_name="a.txt", attach_to_flow_id=FLOW, attach_to_component_id="File-1")

    assert "again" not in str(raised.value)
    assert len(fake.sent("PATCH", f"/flows/{FLOW}")) == 2
    assert len(fake.sent("POST", FILES_API)) == 1


async def test_a_failed_attach_still_returns_the_uploaded_file_id(
    fake: FakeLangflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lfx.mcp.tools.files import upload_file

    flows = [_file_flow(is_list=False), {"id": FLOW, "data": {"nodes": [], "edges": []}}]

    async def changing_flow(_flow_id: str) -> dict:
        return flows.pop(0)

    monkeypatch.setattr("lfx.mcp.tools.files._get_flow", changing_flow)
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=f"Uploaded as file {FILE}, but attaching it failed"):
            await upload_file(content="x", file_name="a.txt", attach_to_flow_id=FLOW, attach_to_component_id="File-1")


@pytest.mark.parametrize("name", [".env", "id_rsa", "server.pem", "putty.ppk"])
@pytest.mark.usefixtures("local_server")
async def test_secret_looking_files_are_never_uploaded(fake: FakeLangflow, tmp_path: Path, name: str) -> None:
    from lfx.mcp.tools.files import upload_file

    source = tmp_path / name
    source.write_text("secret", encoding="utf-8")
    async with client_scope(fake):
        with pytest.raises(ToolInputError):
            await upload_file(path=str(source))

    assert fake.sent("POST", FILES_API) == []


@pytest.mark.usefixtures("local_server")
async def test_files_inside_hidden_folders_are_refused(fake: FakeLangflow, tmp_path: Path) -> None:
    from lfx.mcp.tools.files import upload_file

    hidden = tmp_path / ".ssh"
    hidden.mkdir()
    (hidden / "config").write_text("Host *", encoding="utf-8")
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="hidden"):
            await upload_file(path=str(hidden / "config"))


@pytest.mark.parametrize(
    "folder", ["Library/Application Support/Chrome", "AppData/Roaming/Mozilla", "snap/chromium/common/chromium/Default"]
)
@pytest.mark.usefixtures("local_server")
async def test_files_in_the_app_data_folder_of_the_home_are_refused(
    fake: FakeLangflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    from lfx.mcp.tools.files import upload_file

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    target = tmp_path / folder
    target.mkdir(parents=True)
    (target / "Cookies").write_text("session", encoding="utf-8")
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="application data"):
            await upload_file(path=str(target / "Cookies"))

    assert fake.sent("POST", FILES_API) == []


@pytest.mark.skipif(not Path("/System/Volumes/Data").is_dir(), reason="needs the macOS data volume firmlink")
@pytest.mark.usefixtures("local_server")
async def test_app_data_is_refused_through_the_macos_data_volume_path(
    fake: FakeLangflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lfx.mcp.tools.files import upload_file

    home = tmp_path.resolve()
    monkeypatch.setattr(Path, "home", lambda: home)
    target = home / "Library" / "Keychains"
    target.mkdir(parents=True)
    (target / "login.keychain-db").write_text("secret", encoding="utf-8")
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="application data"):
            await upload_file(path=f"/System/Volumes/Data{target}/login.keychain-db")


@pytest.mark.usefixtures("local_server")
async def test_app_data_is_refused_when_the_home_is_spelled_in_another_unicode_form(
    fake: FakeLangflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import unicodedata

    from lfx.mcp.tools.files import upload_file

    home = tmp_path / unicodedata.normalize("NFC", "zoë")
    target = home / "Library" / "Cookies"
    target.mkdir(parents=True)
    (target / "Cookies").write_text("session", encoding="utf-8")
    other_spelling = tmp_path / unicodedata.normalize("NFD", "zoë") / "Library" / "Cookies" / "Cookies"
    if not other_spelling.exists():
        pytest.skip("this filesystem keeps NFC and NFD names apart")
    monkeypatch.setattr(Path, "home", lambda: home)
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="application data"):
            await upload_file(path=str(other_spelling))


@pytest.mark.parametrize(
    "folder",
    ["project/Library", "home/Library/CloudStorage/OneDrive-Personal", "home/Library/Mobile Documents/iCloud"],
)
@pytest.mark.usefixtures("local_server")
async def test_cloud_drives_and_other_library_folders_are_allowed(
    fake: FakeLangflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    from lfx.mcp.tools.files import upload_file

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    target = tmp_path / folder
    target.mkdir(parents=True)
    (target / "notes.txt").write_text("hi", encoding="utf-8")
    async with client_scope(fake):
        result = await upload_file(path=str(target / "notes.txt"))

    assert result["file_id"] == FILE


@pytest.mark.parametrize("folder", ["AppData/Local/Temp", "AppData/Local/Temp/Temp1_report.zip"])
@pytest.mark.usefixtures("local_server")
async def test_files_in_the_windows_temp_folder_are_allowed(
    fake: FakeLangflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    from lfx.mcp.tools.files import upload_file

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    target = tmp_path / folder
    target.mkdir(parents=True)
    (target / "notes.txt").write_text("hi", encoding="utf-8")
    async with client_scope(fake):
        result = await upload_file(path=str(target / "notes.txt"))

    assert result["file_id"] == FILE


def _hide(path: Path) -> None:
    attributes = path.stat().st_file_attributes | stat.FILE_ATTRIBUTE_HIDDEN
    if not ctypes.windll.kernel32.SetFileAttributesW(str(path), attributes):
        raise ctypes.WinError()


@pytest.mark.skipif(sys.platform != "win32", reason="the hidden attribute exists only on Windows")
@pytest.mark.parametrize("hidden", ["file", "folder"])
@pytest.mark.usefixtures("local_server")
async def test_files_windows_marks_hidden_are_refused(fake: FakeLangflow, tmp_path: Path, hidden: str) -> None:
    from lfx.mcp.tools.files import upload_file

    folder = tmp_path / "Private"
    folder.mkdir()
    source = folder / "passwords.txt"
    source.write_text("secret", encoding="utf-8")
    _hide(source if hidden == "file" else folder)
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="hidden"):
            await upload_file(path=str(source))

    assert fake.sent("POST", FILES_API) == []


@pytest.mark.skipif(sys.platform != "win32", reason="the hidden attribute exists only on Windows")
@pytest.mark.usefixtures("local_server")
async def test_the_hidden_app_data_folder_does_not_block_its_temp_folder(
    fake: FakeLangflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lfx.mcp.tools.files import upload_file

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    temp = tmp_path / "AppData" / "Local" / "Temp"
    temp.mkdir(parents=True)
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    _hide(tmp_path / "AppData")
    (temp / "notes.txt").write_text("hi", encoding="utf-8")
    async with client_scope(fake):
        result = await upload_file(path=str(temp / "notes.txt"))

    assert result["file_id"] == FILE


@pytest.mark.usefixtures("local_server")
async def test_files_over_the_server_limit_are_refused_before_upload(fake: FakeLangflow, tmp_path: Path) -> None:
    from lfx.mcp.tools.files import upload_file

    big = tmp_path / "big.txt"
    big.write_bytes(b"x" * (1024 * 1024 + 1))
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="upload limit"):
            await upload_file(path=str(big))


@pytest.mark.parametrize(
    "path",
    [
        r"\\fileserver\share\notes.txt",
        "//fileserver/share/notes.txt",
        "/\\fileserver\\share\\notes.txt",
        "\\/fileserver/share/notes.txt",
        "\\??\\UNC\\fileserver\\share\\notes.txt",
    ],
)
@pytest.mark.usefixtures("local_server")
async def test_network_paths_are_refused_before_any_lookup(fake: FakeLangflow, path: str) -> None:
    from lfx.mcp.tools.files import upload_file

    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="network"):
            await upload_file(path=path)


@pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="needs a Linux /proc")
@pytest.mark.usefixtures("local_server")
async def test_system_pseudo_files_are_refused(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import upload_file

    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="system"):
            await upload_file(path="/proc/self/environ")

    assert fake.sent("POST", FILES_API) == []


async def test_paths_are_refused_over_http(fake: FakeLangflow, tmp_path: Path) -> None:
    from lfx.mcp.tools.files import upload_file

    source = tmp_path / "notes.txt"
    source.write_text("hello", encoding="utf-8")
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="only accepted by the local"):
            await upload_file(path=str(source))


async def test_text_content_uploads_over_http_and_keeps_json_text_as_text(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import upload_file

    async with client_scope(fake):
        await upload_file(content='{"a": 1}', file_name="data.json")

    assert fake.sent("POST", FILES_API)[0].files == [("file", ("data.json", b'{"a": 1}', "application/json"))]


async def test_content_needs_a_plain_file_name(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import upload_file

    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="plain name"):
            await upload_file(content="x", file_name="../escape.txt")


async def test_single_file_field_is_replaced(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import upload_file

    fake.on("GET", f"/flows/{FLOW}", _file_flow(is_list=False))
    fake.on("PATCH", f"/flows/{FLOW}", lambda request: request.json)
    async with client_scope(fake):
        await upload_file(content="x", file_name="notes.txt", attach_to_flow_id=FLOW, attach_to_component_id="File-1")

    field = fake.sent("PATCH", f"/flows/{FLOW}")[0].json["data"]["nodes"][0]["data"]["node"]["template"]["path"]
    assert field == {"type": "file", "list": False, "value": "notes", "file_path": "user-1/notes.txt"}


@pytest.mark.usefixtures("local_server")
async def test_attaching_keeps_an_earlier_file_stored_as_a_single_string(fake: FakeLangflow, tmp_path: Path) -> None:
    from lfx.mcp.tools.files import upload_file

    source = tmp_path / "notes.txt"
    source.write_text("hello", encoding="utf-8")
    flow = _file_flow(is_list=True)
    field = flow["data"]["nodes"][0]["data"]["node"]["template"]["path"]
    field["value"], field["file_path"] = "one", "user-1/one.txt"
    fake.on("GET", f"/flows/{FLOW}", flow)
    fake.on("PATCH", f"/flows/{FLOW}", lambda request: request.json)
    async with client_scope(fake):
        await upload_file(path=str(source), attach_to_flow_id=FLOW, attach_to_component_id="File-1")

    sent = fake.sent("PATCH", f"/flows/{FLOW}")[0].json["data"]["nodes"][0]["data"]["node"]["template"]["path"]
    assert sent["value"] == ["one", "notes"]
    assert sent["file_path"] == ["user-1/one.txt", "user-1/notes.txt"]


@pytest.mark.usefixtures("local_server")
async def test_a_path_upload_takes_the_file_name_when_given(fake: FakeLangflow, tmp_path: Path) -> None:
    from lfx.mcp.tools.files import upload_file

    source = tmp_path / "plain.txt"
    source.write_text("hello", encoding="utf-8")
    async with client_scope(fake):
        await upload_file(path=str(source), file_name="renamed.md")

    assert fake.sent("POST", FILES_API)[0].files[0][1][0] == "renamed.md"


async def test_list_files_matches_the_name_with_its_extension_in_any_unicode_form(fake: FakeLangflow) -> None:
    import unicodedata

    from lfx.mcp.tools.files import list_files

    nfd_name = unicodedata.normalize("NFD", "résumé")
    fake.on("GET", FILES_API, [{"id": "a", "name": nfd_name, "path": f"user-1/{nfd_name}.md"}])
    async with client_scope(fake):
        result = await list_files(query=unicodedata.normalize("NFC", "Résumé.md"))

    assert [f["file_id"] for f in result["files"]] == ["a"]


async def test_list_files_filters_and_sorts_newest_first(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import list_files

    fake.on(
        "GET",
        FILES_API,
        [
            {"id": "a", "name": "Report old", "updated_at": "2026-01-01"},
            {"id": "b", "name": "report new", "updated_at": "2026-02-01"},
            {"id": "c", "name": "other", "updated_at": "2026-03-01"},
        ],
    )
    async with client_scope(fake):
        result = await list_files(query="REPORT", limit=1)

    assert result["total"] == 2
    assert [f["file_id"] for f in result["files"]] == ["b"]


async def test_read_file_pages_text_and_points_at_the_next_window(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import read_file

    fake.on("GET", f"{FILES_API}/{FILE}", (("ação " * 10).encode("utf-8"), "text/plain"))
    async with client_scope(fake):
        first = await read_file(FILE, max_chars=8)
        rest = await read_file(FILE, offset=first["next_offset"], max_chars=1000)

    assert first["text"] == "ação açã"
    assert first["next_offset"] == 8
    assert "next_offset" not in rest


async def test_read_file_stops_at_its_read_limit_instead_of_repeating_the_offset(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import read_file

    limit = 8 * 1024 * 1024
    fake.on("GET", f"{FILES_API}/{FILE}", (b"a" * (limit + 10), "text/plain"))
    async with client_scope(fake):
        last = await read_file(FILE, offset=limit - 5, max_chars=40000)
        with pytest.raises(ToolInputError, match="first 8 MB"):
            await read_file(FILE, offset=last["next_offset"], max_chars=40000)

    assert last["text"] == "aaaaa"


async def test_read_file_returns_metadata_only_for_binary(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import read_file

    fake.on("GET", f"{FILES_API}/{FILE}", (b"\x89PNG\x00\x00", "image/png"))
    async with client_scope(fake):
        result = await read_file(FILE)

    assert result["binary"] is True
    assert "text" not in result


async def test_a_tiny_read_window_still_recognizes_a_binary_file(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import read_file

    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 64
    fake.on("GET", f"{FILES_API}/{FILE}", (png, "application/octet-stream"))
    async with client_scope(fake):
        result = await read_file(FILE, max_chars=1)

    assert result["binary"] is True


@pytest.mark.parametrize("encoding", ["utf-16", "utf-8-sig"])
async def test_read_file_decodes_text_with_a_byte_order_mark(fake: FakeLangflow, encoding: str) -> None:
    from lfx.mcp.tools.files import read_file

    fake.on("GET", f"{FILES_API}/{FILE}", ("Café;42\r\n".encode(encoding), "text/plain"))
    async with client_scope(fake):
        result = await read_file(FILE)

    assert result["text"] == "Café;42\r\n"


async def test_create_knowledge_base_ingests_uploaded_files(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    fake.on("GET", FILES_API, [{"id": FILE, "name": "facts", "path": "user-1/facts.txt"}])
    fake.on("GET", f"{FILES_API}/{FILE}", (b"facts", "text/plain"))
    fake.on("POST", "/knowledge_bases/", {"dir_name": "my_kb", "name": "my kb", "status": "empty"})
    fake.on("POST", "/knowledge_bases/my_kb/ingest", {"id": "job-1"})
    async with client_scope(fake):
        result = await create_knowledge_base("my kb", "OpenAI", "text-embedding-3-small", file_ids=[FILE])

    assert result == {
        "kb_name": "my_kb",
        "name": "my kb",
        "status": "ingesting",
        "ingestion_job_id": "job-1",
        "files_queued": 1,
    }
    assert fake.sent("POST", "/knowledge_bases/my_kb/ingest")[0].files == [
        ("files", ("facts.txt", b"facts", "text/plain"))
    ]


async def test_knowledge_base_files_over_the_total_limit_are_refused_before_creation(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    second = "77777777-7777-4777-8777-777777777777"
    listing = [{"id": FILE, "name": "a", "path": "u/a.txt"}, {"id": second, "name": "b", "path": "u/b.txt"}]
    fake.on("GET", FILES_API, listing)
    fake.on("GET", f"{FILES_API}/{FILE}", (b"x" * 600_000, "text/plain"))
    fake.on("GET", f"{FILES_API}/{second}", (b"y" * 600_000, "text/plain"))
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="together"):
            await create_knowledge_base("my kb", "OpenAI", "text-embedding-3-small", file_ids=[FILE, second])

    assert fake.sent("POST", "/knowledge_bases/") == []


async def test_unknown_file_ids_fail_before_the_knowledge_base_is_created(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    fake.on("GET", FILES_API, [])
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="not found"):
            await create_knowledge_base("my kb", "OpenAI", "m", file_ids=[FILE])

    assert fake.sent("POST", "/knowledge_bases/") == []


async def test_ingest_failure_says_the_knowledge_base_exists(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    fake.on("GET", FILES_API, [{"id": FILE, "name": "facts", "path": "user-1/facts.txt"}])
    fake.on("GET", f"{FILES_API}/{FILE}", (b"facts", "text/plain"))
    fake.on("POST", "/knowledge_bases/", {"dir_name": "my_kb", "name": "my kb"})
    fake.on("POST", "/knowledge_bases/my_kb/ingest", api_error(422, "bad chunk size"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="was created, but starting ingestion failed"):
            await create_knowledge_base("my kb", "OpenAI", "m", file_ids=[FILE])


async def test_a_name_the_server_accepts_reaches_ingestion(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    fake.on("GET", FILES_API, [{"id": FILE, "name": "facts", "path": "user-1/facts.txt"}])
    fake.on("GET", f"{FILES_API}/{FILE}", (b"facts", "text/plain"))
    fake.on("POST", "/knowledge_bases/", {"dir_name": "Q&A_(v2)", "name": "Q&A (v2)"})
    fake.on("POST", "/knowledge_bases/Q%26A_%28v2%29/ingest", {"id": "job-1"})
    async with client_scope(fake):
        result = await create_knowledge_base("Q&A (v2)", "OpenAI", "m", file_ids=[FILE])

    assert result["ingestion_job_id"] == "job-1"


async def test_get_knowledge_base_reads_a_name_made_in_the_ui(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import get_knowledge_base

    fake.on("GET", "/knowledge_bases/Q%26A_%28v2%29", {"dir_name": "Q&A_(v2)", "status": "ready"})
    fake.on("GET", "/knowledge_bases/Q%26A_%28v2%29/runs", {"runs": []})
    async with client_scope(fake):
        result = await get_knowledge_base("Q&A_(v2)")

    assert result["kb_name"] == "Q&A_(v2)"


@pytest.mark.parametrize(
    ("chunk_size", "chunk_overlap"),
    [(0, 0), (10_001, 200), (1000, -1), (1000, 5_001), (100, 500)],
)
async def test_chunk_settings_are_checked_before_the_knowledge_base_is_created(
    fake: FakeLangflow, chunk_size: int, chunk_overlap: int
) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="chunk"):
            await create_knowledge_base(
                "my kb", "OpenAI", "m", file_ids=[FILE], chunk_size=chunk_size, chunk_overlap=chunk_overlap
            )

    assert fake.sent("POST", "/knowledge_bases/") == []


@pytest.mark.parametrize("name", ["../x", "a\\b", "..", "ab", "a\x00bc"])
async def test_names_the_server_refuses_fail_before_creation(fake: FakeLangflow, name: str) -> None:
    from lfx.mcp.tools.knowledge import create_knowledge_base

    async with client_scope(fake):
        with pytest.raises(ToolInputError):
            await create_knowledge_base(name, "OpenAI", "m")

    assert fake.sent("POST", "/knowledge_bases/") == []


@pytest.mark.parametrize("kb_name", ["../../etc", "ab", "a/b", "a\\b", ".."])
async def test_knowledge_base_names_cannot_escape_the_route(fake: FakeLangflow, kb_name: str) -> None:
    from lfx.mcp.tools.knowledge import get_knowledge_base

    async with client_scope(fake):
        with pytest.raises(ToolInputError):
            await get_knowledge_base(kb_name)

    assert fake.requests == []


async def test_get_knowledge_base_reports_the_latest_run(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.knowledge import get_knowledge_base

    fake.on("GET", "/knowledge_bases/my_kb", {"dir_name": "my_kb", "name": "my kb", "status": "ready", "chunks": 3})
    fake.on("GET", "/knowledge_bases/my_kb/runs", {"runs": [{"status": "succeeded", "succeeded": 2, "failed": 0}]})
    async with client_scope(fake):
        result = await get_knowledge_base("my_kb")

    assert result["status"] == "ready"
    assert result["latest_run"]["files_succeeded"] == 2
