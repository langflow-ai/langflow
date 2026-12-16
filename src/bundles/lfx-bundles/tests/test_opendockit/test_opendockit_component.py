"""Exercise the OpenDocKit component on documents built in memory, each run converting in a real worker process."""

import asyncio
import json
import logging
import sys
import traceback
import zipfile
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest

opendockit = pytest.importorskip("opendockit", reason="needs the opendockit extra of lfx-bundles")

import lfx_bundles.opendockit.opendockit_document as module  # noqa: E402
from lfx.base.data.storage_utils import StorageServiceUnavailableError  # noqa: E402
from lfx.services.deps import get_settings_service  # noqa: E402
from lfx.utils.file_path_security import LocalFileAccessError  # noqa: E402
from lfx_bundles.opendockit.opendockit_document import (  # noqa: E402
    NO_LIBRARY,
    NO_TEXT,
    NO_WORKER,
    NOT_READ,
    OpenDocKitComponent,
)

ONE_PER_SECTION = "One per page, slide or sheet"


class _ClientError(Exception):
    """Stands in for botocore's ``ClientError``, which Langflow's S3 storage raises as it is."""


_HWPX_NS = (
    'xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" '
    'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
    'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"'
)


@pytest.fixture
def local_files(monkeypatch):
    """Langflow confines local reads to a signed-in user's or a flow's files; these tests run outside a flow."""
    monkeypatch.setattr(get_settings_service().settings, "restrict_local_file_access", False)


def _file(folder: Path, name: str, data: bytes) -> str:
    path = folder / name
    path.write_bytes(data)
    return str(path)


def _rows(paths: list[str], component=OpenDocKitComponent, **inputs) -> list[dict]:
    return component(path=paths, **inputs).load_files().to_dict("records")


def _docx() -> bytes:
    from docx import Document

    document = Document()
    document.add_heading("Quarterly report", level=1)
    document.add_paragraph("Sales rose in the third quarter.")
    table = document.add_table(rows=2, cols=2)
    for row, cells in enumerate([("Region", "Sales"), ("North", "120")]):
        for column, text in enumerate(cells):
            table.cell(row, column).text = text
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _pptx(titles: list[str | None]) -> bytes:
    """A deck of one slide per title; a slide titled None is blank, with neither text nor title."""
    from pptx import Presentation

    presentation = Presentation()
    for title in titles:
        if title is None:
            presentation.slides.add_slide(presentation.slide_layouts[6])
            continue
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text_frame.text = f"Notes on {title.lower()}"
    buffer = BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def _hwpx() -> bytes:
    """A Hangul (HWPX) document with a paragraph and a table, as Hancom Office writes one."""

    def cell(row: int, column: int, text: str) -> str:
        return (
            f"<hp:tc><hp:subList><hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>"
            f'<hp:cellAddr colAddr="{column}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/></hp:tc>'
        )

    body = (
        "<hp:p><hp:run><hp:t>사업 개요입니다.</hp:t></hp:run></hp:p>"
        '<hp:p><hp:run><hp:tbl rowCnt="2" colCnt="2">'
        f"<hp:tr>{cell(0, 0, '구분')}{cell(0, 1, '내용')}</hp:tr>"
        f"<hp:tr>{cell(1, 0, '일정')}{cell(1, 1, '3월')}</hp:tr>"
        "</hp:tbl><hp:t/></hp:run></hp:p>"
    )
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("META-INF/manifest.xml", "<manifest/>")
        archive.writestr(
            "Contents/header.xml",
            f'<?xml version="1.0" encoding="UTF-8"?><hh:head {_HWPX_NS}><hh:refList><hh:styles>'
            '<hh:style id="0" name="Normal"/></hh:styles></hh:refList></hh:head>',
        )
        archive.writestr(
            "Contents/content.hpf",
            '<?xml version="1.0" encoding="UTF-8"?><opf:package xmlns:opf="http://www.idpf.org/2007/opf/">'
            '<opf:manifest><opf:item id="section0" href="Contents/section0.xml"/></opf:manifest>'
            '<opf:spine><opf:itemref idref="section0"/></opf:spine></opf:package>',
        )
        archive.writestr(
            "Contents/section0.xml", f'<?xml version="1.0" encoding="UTF-8"?><hs:sec {_HWPX_NS}>{body}</hs:sec>'
        )
    return buffer.getvalue()


def _scanned_pdf() -> bytes:
    """One page that is a picture from edge to edge, with no text layer."""
    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (600, 800), "white").save(buffer, "PDF")
    return buffer.getvalue()


def test_the_production_bundle_loader_registers_the_component():
    """The loader imports a provider under ``_lfx_ext.official.<bundle>`` and registers its components at @official."""
    from lfx.extension import SLOT_OFFICIAL, LoadResult
    from lfx.extension.loader._orchestrator import _load_bundle_directory

    provider = Path(module.__file__).parent
    result = LoadResult(
        slot=SLOT_OFFICIAL,
        source_path=provider,
        bundle="opendockit",
        extension_id="lfx-bundles",
        extension_version="1.0.0",
        manifestless=True,
    )
    prefix = "_lfx_ext.official.opendockit"
    prior = {name: loaded for name, loaded in sys.modules.items() if name.startswith(prefix)}
    try:
        _load_bundle_directory(
            bundle_root=provider,
            bundle_name="opendockit",
            extension_id="lfx-bundles",
            extension_version="1.0.0",
            slot=SLOT_OFFICIAL,
            distribution=None,
            result=result,
        )
    finally:
        for name in [name for name in sys.modules if name.startswith(prefix)]:
            sys.modules.pop(name, None)
        sys.modules.update(prior)

    assert result.ok, [(error.code, error.message) for error in result.errors]
    assert [(component.class_name, component.namespaced_id) for component in result.components] == [
        ("OpenDocKitComponent", "ext:opendockit:OpenDocKitComponent@official")
    ]


def test_picture_files_are_not_offered():
    """Without a vision model a picture file holds no text."""
    offered = set(OpenDocKitComponent.VALID_EXTENSIONS)

    assert {"pdf", "docx", "pptx", "xlsx", "hwp", "hwpx", "doc", "ppt", "xls", "odt", "rtf", "epub", "eml"} <= offered
    assert not {"png", "jpg", "jpeg", "tiff", "webp"} & offered


def test_langflow_builds_the_palette_entry():
    from lfx.custom.utils import create_component_template

    template, _ = create_component_template(component_extractor=OpenDocKitComponent(), module_name=module.__name__)

    assert template["display_name"] == "OpenDocKit"
    assert {"path", "rows", "silent_errors"} <= set(template["template"])
    assert [output["name"] for output in template["outputs"]] == ["message", "dataframe"]


@pytest.mark.usefixtures("local_files")
def test_a_saved_flow_runs_the_component_from_its_source(tmp_path):
    """A saved flow keeps the component's source and runs it again, where only imports and definitions are run."""
    from lfx.custom.eval import eval_custom_component_code

    source = Path(module.__file__).read_text(encoding="utf-8")
    rebuilt = eval_custom_component_code(source, class_name="OpenDocKitComponent")

    rows = _rows([_file(tmp_path, "notice.hwpx", _hwpx())], component=rebuilt)

    assert "| 일정 | 3월 |" in rows[0]["text"]


@pytest.mark.usefixtures("local_files")
class TestReading:
    def test_one_row_per_file(self, tmp_path):
        paths = [_file(tmp_path, "report.docx", _docx()), _file(tmp_path, "notice.hwpx", _hwpx())]

        rows = _rows(paths)

        assert [row["source"] for row in rows] == ["report.docx", "notice.hwpx"]
        assert [row["format"] for row in rows] == ["docx", "hwpx"]
        assert rows[0]["file_path"] == paths[0]
        assert rows[0]["text"] == opendockit.convert(_docx(), "report.docx").text
        assert rows[0]["text"].startswith("# Quarterly report")
        assert "| 일정 | 3월 |" in rows[1]["text"]

    def test_one_row_per_slide_with_its_number(self, tmp_path):
        """A slide with neither text nor title gives no row."""
        path = _file(tmp_path, "plan.pptx", _pptx(["Goals", None]))

        rows = _rows([path], rows=ONE_PER_SECTION)

        assert [(row["section_kind"], row["section_index"], row["section_title"]) for row in rows] == [
            ("slide", 1, "Goals")
        ]
        assert rows[0]["text"].startswith("## Slide 1: Goals")

    def test_raw_content_joins_the_files(self, tmp_path):
        paths = [_file(tmp_path, "report.docx", _docx()), _file(tmp_path, "notice.hwpx", _hwpx())]

        message = OpenDocKitComponent(path=paths).load_files_message()

        assert message.text == "\n\n".join(row["text"] for row in _rows(paths))

    def test_metadata_values_are_plain_scalars(self, tmp_path):
        """Vector stores reject lists and nested values in metadata."""
        rows = _rows([_file(tmp_path, "plan.pptx", _pptx(["Goals", "Budget"]))], rows=ONE_PER_SECTION)

        for row in rows:
            assert all(isinstance(value, str | int | float | bool) for value in row.values()), row

    def test_rows_of_different_documents_have_the_same_keys(self, tmp_path):
        """A key one row lacked was NaN in the Files table, and an integer beside it a float."""
        paths = [
            _file(tmp_path, "report.docx", _docx()),
            _file(tmp_path, "plan.pptx", _pptx(["Goals", "Budget", "Dates"])),
            _file(tmp_path, "notice.hwpx", _hwpx()),
        ]

        rows = OpenDocKitComponent(path=paths, rows=ONE_PER_SECTION).load_files().to_data_list()

        assert len({frozenset(row.data) for row in rows}) == 1
        json.dumps([row.data for row in rows], allow_nan=False)
        by_source: dict[str, list[dict]] = {}
        for row in rows:
            by_source.setdefault(row.data["source"], []).append(row.data)
        assert [row["section_index"] for row in by_source["plan.pptx"]] == [1, 2, 3]
        assert all(type(row.data["section_index"]) is int for row in rows)
        assert by_source["report.docx"][0]["section_index"] == 0
        assert by_source["report.docx"][0]["section_kind"] == ""

    def test_changing_rows_reads_the_files_again(self, tmp_path):
        """A component run again keeps what it read for the same files; what it read depends on Rows too."""
        instance = OpenDocKitComponent(path=[_file(tmp_path, "plan.pptx", _pptx(["Goals", "Budget", "Dates"]))])
        assert len(instance.load_files()) == 1

        instance.rows = ONE_PER_SECTION

        assert len(instance.load_files()) == 3


@pytest.mark.usefixtures("local_files")
class TestFailures:
    def test_a_file_without_text_fails_with_a_fixed_sentence(self, tmp_path):
        """No row would make the file vanish from a knowledge base without a word; an empty one breaks embeddings."""
        with pytest.raises(ValueError, match=r"^scan\.pdf: ") as raised:
            _rows([_file(tmp_path, "scan.pdf", _scanned_pdf())])

        assert str(raised.value) == f"scan.pdf: {NO_TEXT}"

    def test_a_damaged_file_fails_with_the_converter_s_message(self, tmp_path):
        damaged = _docx()[:400]

        with pytest.raises(ValueError, match=r"^broken\.docx: ") as raised:
            _rows([_file(tmp_path, "broken.docx", damaged)])

        with pytest.raises(opendockit.ConversionError) as converter:
            opendockit.convert(damaged, "broken.docx")
        assert str(raised.value) == f"broken.docx: {converter.value}"

    def test_a_file_that_cannot_be_read_fails_without_naming_its_path(self, tmp_path, monkeypatch):
        """What the system says of a file it cannot read names its path on the server."""

        def denied(path, _limit):
            raise PermissionError(13, "Permission denied", str(path))

        monkeypatch.setattr(module, "_read_local", denied)

        with pytest.raises(ValueError, match=r"^notice\.hwpx: ") as raised:
            asyncio.run(OpenDocKitComponent(path=[_file(tmp_path, "notice.hwpx", _hwpx())]).aload_files())

        assert str(raised.value) == f"notice.hwpx: {NOT_READ}"
        # Langflow shows the trace of a failed component and logs it: what the error came from names the path.
        assert str(tmp_path) not in "".join(traceback.format_exception(raised.value))

    def test_with_silent_errors_a_file_that_cannot_be_read_is_left_out(self, tmp_path, monkeypatch):
        read = module._read_local

        def denied_for_one(path, limit):
            if path.name == "locked.hwpx":
                raise PermissionError(13, "Permission denied", str(path))
            return read(path, limit)

        monkeypatch.setattr(module, "_read_local", denied_for_one)
        paths = [_file(tmp_path, "locked.hwpx", _hwpx()), _file(tmp_path, "notice.hwpx", _hwpx())]

        rows = _rows(paths, silent_errors=True)

        assert [row["source"] for row in rows] == ["notice.hwpx"]

    def test_a_damaged_file_is_left_out_with_silent_errors(self, tmp_path):
        paths = [_file(tmp_path, "broken.docx", _docx()[:400]), _file(tmp_path, "notice.hwpx", _hwpx())]

        rows = _rows(paths, silent_errors=True)

        assert [row["source"] for row in rows] == ["notice.hwpx"]

    def test_a_missing_reader_library_fails_with_a_fixed_sentence(self, tmp_path, monkeypatch):
        class NoLibrary(module.IsolatedConverter):
            async def convert(self, *_, **__):
                msg = "No module named 'lxml'"
                raise ImportError(msg)

        monkeypatch.setattr(module, "IsolatedConverter", NoLibrary)

        with pytest.raises(ValueError, match=r"^notice\.hwpx: ") as raised:
            _rows([_file(tmp_path, "notice.hwpx", _hwpx())])

        assert str(raised.value) == f"notice.hwpx: {NO_LIBRARY}"

    def test_a_worker_that_cannot_start_fails_its_file_with_a_fixed_sentence(self, tmp_path, monkeypatch):
        """A machine short of memory or processes: the file fails, and is not converted in Langflow without limits."""

        class ShortOfMemory(module.IsolatedConverter):
            async def convert(self, *_, **__):
                raise OSError(12, "Cannot allocate memory")

        monkeypatch.setattr(module, "IsolatedConverter", ShortOfMemory)

        with pytest.raises(ValueError, match=r"^notice\.hwpx: ") as raised:
            _rows([_file(tmp_path, "notice.hwpx", _hwpx())])

        assert str(raised.value) == f"notice.hwpx: {NO_WORKER}"

    def test_a_bug_is_raised_as_it_is_even_with_silent_errors(self, tmp_path, monkeypatch):
        """Silent Errors leaves out a file that cannot be converted, not a fault of the component."""

        class Broken(module.IsolatedConverter):
            async def convert(self, *_, **__):
                msg = "a bug"
                raise TypeError(msg)

        monkeypatch.setattr(module, "IsolatedConverter", Broken)

        with pytest.raises(TypeError, match="a bug"):
            _rows([_file(tmp_path, "notice.hwpx", _hwpx())], silent_errors=True)

    def test_silent_errors_skip_the_file_and_keep_the_others(self, tmp_path):
        paths = [_file(tmp_path, "scan.pdf", _scanned_pdf()), _file(tmp_path, "notice.hwpx", _hwpx())]

        rows = _rows(paths, silent_errors=True)

        assert [row["source"] for row in rows] == ["notice.hwpx"]

    def test_a_file_over_the_size_limit_is_refused_without_being_read_whole(self, tmp_path, monkeypatch):
        limit = 4096
        real = module.text_options
        monkeypatch.setattr(module, "text_options", lambda name: replace(real(name), max_file_bytes=limit))
        sizes: list[int] = []
        read_limited = module.read_limited

        def counted(stream, cap, **kwargs):
            data = read_limited(stream, cap, **kwargs)
            sizes.append(len(data))
            return data

        monkeypatch.setattr(module, "read_limited", counted)

        with pytest.raises(ValueError, match=r"^big\.txt: "):
            _rows([_file(tmp_path, "big.txt", b"word " * 100_000)])

        assert sizes == [limit + 1]

    def test_a_document_cut_at_the_limit_is_logged(self, tmp_path, monkeypatch):
        real = module.text_options
        monkeypatch.setattr(module, "text_options", lambda name: replace(real(name), max_chars=1000))
        logged: list[str] = []
        monkeypatch.setattr(OpenDocKitComponent, "log", lambda _self, message, *_, **__: logged.append(message))

        rows = _rows([_file(tmp_path, "long.txt", ("word " * 2000).encode())])

        assert rows[0]["exceeded"] is True
        assert logged == ["long.txt: only the first 1,000 characters were read."]


@pytest.mark.usefixtures("local_files")
class TestWorkers:
    def test_each_run_converts_in_a_worker_and_closes_it(self, tmp_path, monkeypatch):
        """A file built to expand to gigabytes, or to run for minutes, ends only its worker, not Langflow."""
        made = []

        class Recording(module.IsolatedConverter):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self.files: list[str] = []
                self.closed = False
                made.append(self)

            async def convert(self, data, filename=None, options=None, **kwargs):
                self.files.append(filename)
                return await super().convert(data, filename, options, **kwargs)

            async def aclose(self):
                self.closed = True
                await super().aclose()

        def here(*_):
            msg = "converted in the Langflow process"
            raise AssertionError(msg)

        monkeypatch.setattr(module, "IsolatedConverter", Recording)
        monkeypatch.setattr(module, "convert", here)

        _rows([_file(tmp_path, "report.docx", _docx()), _file(tmp_path, "notice.hwpx", _hwpx())])

        assert [(converter.files, converter.closed) for converter in made] == [(["report.docx", "notice.hwpx"], True)]

    def test_the_worker_is_closed_when_a_file_fails(self, tmp_path, monkeypatch):
        closed = []

        class Recording(module.IsolatedConverter):
            async def aclose(self):
                closed.append(True)
                await super().aclose()

        monkeypatch.setattr(module, "IsolatedConverter", Recording)

        with pytest.raises(ValueError, match=r"^scan\.pdf: "):
            _rows([_file(tmp_path, "scan.pdf", _scanned_pdf())])

        assert closed == [True]

    def test_a_runtime_that_cannot_make_a_worker_pool_still_converts(self, tmp_path, monkeypatch, caplog):
        class NoPools:
            def __init__(self, **_):
                raise OSError(38, "Function not implemented")

        monkeypatch.setattr(module, "IsolatedConverter", NoPools)

        with caplog.at_level(logging.WARNING):
            rows = _rows([_file(tmp_path, "notice.hwpx", _hwpx())])

        assert "| 일정 | 3월 |" in rows[0]["text"]
        assert "without limits" in caplog.text

    def test_langflow_awaits_the_conversion_on_its_event_loop(self, tmp_path):
        """Langflow awaits the coroutine instead of running the wrapper in a thread with an event loop of its own."""
        from lfx.utils.async_helpers import async_delegate_target

        instance = OpenDocKitComponent(path=[_file(tmp_path, "notice.hwpx", _hwpx())])

        assert async_delegate_target(instance, "process_files") == instance.aprocess_files
        frame = asyncio.run(instance.aload_files())
        assert "| 일정 | 3월 |" in frame.to_dict("records")[0]["text"]


class TestLangflowStillDecides:
    def test_a_restricted_server_refuses_a_local_path_outside_a_flow(self, tmp_path, monkeypatch):
        """Which files may be read is Langflow's to check (`_validate_and_resolve_paths`), before the component."""
        monkeypatch.setattr(get_settings_service().settings, "restrict_local_file_access", True)

        with pytest.raises(LocalFileAccessError):
            _rows([_file(tmp_path, "notice.hwpx", _hwpx())])

    @pytest.fixture
    def s3(self, monkeypatch):
        """S3 storage, with the paths Langflow resolved taken as they are given."""
        monkeypatch.setattr(get_settings_service().settings, "storage_type", "s3")
        monkeypatch.setattr(
            OpenDocKitComponent,
            "_validate_and_resolve_paths",
            lambda self: [self.BaseFile(module.Data(data={"file_path": key}), Path(key)) for key in self.path],
        )

    @pytest.mark.usefixtures("s3")
    def test_under_s3_the_file_is_read_through_langflow_s_storage(self, monkeypatch):
        asked: list[str] = []

        async def from_storage(key: str) -> bytes:
            asked.append(key)
            return _hwpx()

        monkeypatch.setattr(module, "read_file_bytes", from_storage)

        rows = _rows(["flow-1/notice.hwpx"])

        assert asked == ["flow-1/notice.hwpx"]
        assert rows[0]["source"] == "notice.hwpx"

    @pytest.mark.usefixtures("s3")
    @pytest.mark.parametrize(
        "failure",
        [
            ValueError("Invalid S3 path format: /srv/langflow/flow-1/locked.hwpx. Expected 'flow_id/filename'"),
            StorageServiceUnavailableError("Storage service is not available at s3://acme-private/"),
            FileNotFoundError(2, "No such file", "acme-private/flow-1/locked.hwpx"),
            _ClientError("An error occurred (AccessDenied) when calling GetObject: acme-private/flow-1/locked.hwpx"),
        ],
        ids=["key-not-parsed", "no-storage-service", "not-found", "s3-client-error"],
    )
    def test_a_storage_failure_is_a_fixed_sentence_and_silent_errors_skip_it(self, monkeypatch, caplog, failure):
        """Langflow's storage raises its errors, and the S3 client's, as they are: they name the bucket and the key."""

        async def from_storage(key: str) -> bytes:
            if key.endswith("locked.hwpx"):
                raise failure
            return _hwpx()

        monkeypatch.setattr(module, "read_file_bytes", from_storage)

        with caplog.at_level(logging.WARNING), pytest.raises(ValueError, match=r"^locked\.hwpx: ") as raised:
            asyncio.run(OpenDocKitComponent(path=["flow-1/locked.hwpx"]).aload_files())

        assert str(raised.value) == f"locked.hwpx: {NOT_READ}"
        trace = "".join(traceback.format_exception(raised.value))
        assert [word for word in ("acme-private", "/srv/") if word in trace + caplog.text] == []

        rows = _rows(["flow-1/locked.hwpx", "flow-1/notice.hwpx"], silent_errors=True)
        assert [row["source"] for row in rows] == ["notice.hwpx"]

    @pytest.mark.usefixtures("s3")
    def test_a_fault_of_the_code_reading_the_storage_is_raised(self, monkeypatch):
        """A ``read_file_bytes`` called wrongly would otherwise leave out every file under Silent Errors."""

        async def changed(_key: str, _encoding: str) -> bytes:
            return b""

        monkeypatch.setattr(module, "read_file_bytes", changed)

        with pytest.raises(TypeError):
            _rows(["flow-1/notice.hwpx"], silent_errors=True)

    @pytest.mark.usefixtures("s3")
    def test_a_storage_key_langflow_refuses_is_not_skipped(self, monkeypatch):
        """A path outside the caller's namespace is Langflow's refusal, raised even with Silent Errors."""

        async def refused(_key: str) -> bytes:
            msg = "outside the namespace"
            raise module.LocalFileAccessError(msg)

        monkeypatch.setattr(module, "read_file_bytes", refused)

        with pytest.raises(module.LocalFileAccessError):
            _rows(["flow-2/notice.hwpx"], silent_errors=True)
