import asyncio
import contextlib
import json
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langflow.io import Output
from lfx.components.files_and_knowledge import file as file_component_module
from lfx.components.files_and_knowledge.file import FileComponent

from tests.base import ComponentTestBaseWithoutClient


@pytest.fixture(autouse=True)
def _unrestricted_file_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests exercise file-loading mechanics against tmp_path, not containment; opt out of restriction."""
    monkeypatch.setattr(
        "lfx.utils.file_path_security.get_settings_service",
        lambda: SimpleNamespace(settings=SimpleNamespace(restrict_local_file_access=False)),
    )


@contextlib.contextmanager
def _record_loop_exception_reports():
    """Collect every context the running loop passes to its exception handler."""
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    reports: list[dict] = []
    loop.set_exception_handler(lambda _loop, context: reports.append(context))
    try:
        yield reports
    finally:
        loop.set_exception_handler(previous_handler)


def _shielded_future_reports(reports: list[dict]) -> list[str]:
    """Return the Python 3.14+ reports for an exception left in an orphaned asyncio.shield."""
    messages = [context.get("message", "") for context in reports]
    return [message for message in messages if "exception in shielded future" in message]


class TestFileComponentFrontendMetadata:
    def test_file_types_are_serialized_for_frontend(self):
        component = FileComponent()

        frontend_node = component.to_frontend_node()
        path_template = frontend_node["data"]["node"]["template"]["path"]

        assert path_template["fileTypes"][:3] == ["csv", "json", "pdf"]
        assert "zip" in path_template["fileTypes"]


class TestFileComponentDynamicOutputs:
    def test_update_outputs_single_csv_file(self):
        """Test single CSV file shows structured + raw outputs."""
        component = FileComponent()
        frontend_node = {"outputs": [], "template": {"path": {"file_path": ["test.csv"]}}}

        result = component.update_outputs(frontend_node, "path", ["test.csv"])

        assert len(result["outputs"]) == 3
        output_names = [output.name for output in result["outputs"]]
        assert "dataframe" in output_names  # Structured content
        assert "message" in output_names  # Raw content
        assert "path" in output_names  # File path

    def test_update_outputs_single_json_file(self):
        """Test single JSON file shows JSON + raw outputs."""
        component = FileComponent()
        frontend_node = {"outputs": [], "template": {"path": {"file_path": ["data.json"]}}}

        result = component.update_outputs(frontend_node, "path", ["data.json"])

        assert len(result["outputs"]) == 3
        output_names = [output.name for output in result["outputs"]]
        assert "json" in output_names  # JSON content
        assert "message" in output_names  # Raw content
        assert "path" in output_names  # File path

    async def test_update_outputs_multiple_files_preserves_raw_content(self):
        """Test multiple files keep the Message output alongside Files."""
        component = FileComponent()
        frontend_node = {"outputs": [], "template": {"path": {"file_path": ["file1.txt", "file2.txt"]}}}

        result = await component.run_and_validate_update_outputs(frontend_node, "path", ["file1.txt", "file2.txt"])

        assert [
            (output["name"], output["display_name"], output["method"], output["types"]) for output in result["outputs"]
        ] == [
            ("dataframe", "Files", "load_files", ["Table"]),
            ("message", "Raw Content", "load_files_message", ["Message"]),
        ]

    @pytest.mark.parametrize(
        ("paths", "advanced_mode", "expected_outputs"),
        [
            (
                ["test.csv"],
                False,
                [
                    ("dataframe", ["Table"], "Table"),
                    ("message", ["Message"], "Message"),
                    ("path", ["Message"], "Message"),
                ],
            ),
            (
                ["rows.jsonl"],
                False,
                [
                    ("dataframe", ["Table"], "Table"),
                    ("message", ["Message"], "Message"),
                    ("path", ["Message"], "Message"),
                ],
            ),
            (
                ["rows.ndjson"],
                False,
                [
                    ("dataframe", ["Table"], "Table"),
                    ("message", ["Message"], "Message"),
                    ("path", ["Message"], "Message"),
                ],
            ),
            (
                ["data.json"],
                False,
                [
                    ("json", ["JSON"], "JSON"),
                    ("message", ["Message"], "Message"),
                    ("path", ["Message"], "Message"),
                ],
            ),
            (
                ["document.txt"],
                False,
                [("message", ["Message"], "Message"), ("path", ["Message"], "Message")],
            ),
            (
                ["document.pdf"],
                True,
                [
                    ("advanced_dataframe", ["Table"], "Table"),
                    ("advanced_markdown", ["Message"], "Message"),
                    ("path", ["Message"], "Message"),
                ],
            ),
            (
                ["file1.txt", "file2.txt"],
                False,
                [("dataframe", ["Table"], "Table"), ("message", ["Message"], "Message")],
            ),
        ],
    )
    def test_update_outputs_are_immediately_connectable(self, paths, advanced_mode, expected_outputs):
        """Dynamic outputs must include their types before frontend validation runs."""
        component = FileComponent()
        frontend_node = {
            "outputs": [],
            "template": {"path": {"file_path": paths}, "advanced_mode": {"value": advanced_mode}},
        }

        result = component.update_outputs(frontend_node, "path", paths)

        assert [(output.name, output.types, output.selected) for output in result["outputs"]] == expected_outputs

    def test_update_outputs_empty_path(self):
        """Test empty path results in no outputs."""
        component = FileComponent()
        frontend_node = {"outputs": [], "template": {"path": {"file_path": []}}}

        result = component.update_outputs(frontend_node, "path", [])

        assert len(result["outputs"]) == 0

    def test_update_outputs_non_path_field(self):
        """Test non-path fields don't affect outputs."""
        component = FileComponent()
        original_outputs = [Output(display_name="Test", name="test", method="test_method")]
        frontend_node = {"outputs": original_outputs, "template": {"path": {"file_path": ["value"]}}}

        result = component.update_outputs(frontend_node, "other_field", "value")

        assert result["outputs"] == original_outputs

    def test_update_outputs_advanced_mode_enabled_single_pdf(self):
        """Test advanced mode enabled for single PDF shows advanced outputs."""
        component = FileComponent()
        frontend_node = {
            "outputs": [],
            "template": {
                "path": {"file_path": ["document.pdf"]},
                "advanced_mode": {"value": True},
            },
        }

        result = component.update_outputs(frontend_node, "advanced_mode", field_value=True)

        assert len(result["outputs"]) == 3
        output_names = [output.name for output in result["outputs"]]
        assert "advanced_dataframe" in output_names
        assert "advanced_markdown" in output_names
        assert "path" in output_names

    def test_update_outputs_advanced_mode_disabled(self):
        """Test advanced mode disabled shows standard outputs."""
        component = FileComponent()
        frontend_node = {
            "outputs": [],
            "template": {
                "path": {"file_path": ["document.pdf"]},
                "advanced_mode": {"value": False},
            },
        }

        result = component.update_outputs(frontend_node, "advanced_mode", field_value=False)

        assert len(result["outputs"]) == 2
        output_names = [output.name for output in result["outputs"]]
        assert "message" in output_names
        assert "path" in output_names

    def test_advanced_mode_not_available_for_csv(self):
        """Test advanced mode is hidden for CSV files."""
        component = FileComponent()
        build_config = {
            "advanced_mode": {"show": True, "value": False},
            "pipeline": {"show": False},
            "ocr_engine": {"show": False},
            "path": {"file_path": ["test.csv"]},
        }

        result = component.update_build_config(build_config, ["test.csv"], "path")

        assert result["advanced_mode"]["show"] is False
        assert result["advanced_mode"]["value"] is False

    @pytest.mark.parametrize("file_path", ["rows.jsonl", "rows.ndjson"])
    def test_advanced_mode_not_available_for_json_lines(self, file_path):
        """Test advanced mode is hidden for JSON Lines files."""
        component = FileComponent()
        build_config = {
            "advanced_mode": {"show": True, "value": False},
            "pipeline": {"show": False},
            "ocr_engine": {"show": False},
            "path": {"file_path": [file_path]},
        }

        result = component.update_build_config(build_config, [file_path], "path")

        assert result["advanced_mode"]["show"] is False

    @pytest.mark.parametrize("file_path", ["report.XLSX", "data.CSV", "data.Parquet"])
    def test_uppercase_legacy_table_extensions_keep_the_advanced_parser(self, file_path):
        """Upper-case spellings were never treated as tables here; keep the Advanced Parser reachable."""
        component = FileComponent()
        build_config = {
            "advanced_mode": {"show": False, "value": False},
            "pipeline": {"show": False},
            "ocr_engine": {"show": False},
            "path": {"file_path": [file_path]},
        }

        result = component.update_build_config(build_config, [file_path], "path")

        assert result["advanced_mode"]["show"] is True

    def test_uppercase_json_lines_is_treated_as_a_table(self):
        component = FileComponent()
        build_config = {
            "advanced_mode": {"show": True, "value": False},
            "pipeline": {"show": False},
            "ocr_engine": {"show": False},
            "path": {"file_path": ["ROWS.JSONL"]},
        }

        result = component.update_build_config(build_config, ["ROWS.JSONL"], "path")

        assert result["advanced_mode"]["show"] is False

    @pytest.mark.asyncio
    async def test_json_lines_structured_output_table_has_no_nan(self, tmp_path):
        jsonl = tmp_path / "rows.jsonl"
        jsonl.write_text('{"a": 1}\n{"b": 2}\n', encoding="utf-8")
        component = FileComponent()
        component.path = [str(jsonl)]
        component.advanced_mode = False

        table = await component.aload_files_structured()

        assert [row.data for row in table.to_data_list()] == [{"a": 1, "b": None}, {"a": None, "b": 2}]
        assert table.to_json(orient="records") == '[{"a":1,"b":null},{"a":null,"b":2}]'

    def test_json_lines_extensions_are_accepted_by_the_component(self):
        component = FileComponent()

        assert {"jsonl", "ndjson"} <= set(component.valid_extensions)
        assert not {"jsonl", "ndjson"} & set(component.DOCLING_ONLY_EXTENSIONS)

    @patch("subprocess.Popen")
    def test_process_docling_subprocess_success(self, mock_popen):
        """Test successful Docling execution for a valid path containing shell punctuation."""
        component = FileComponent()
        component.markdown = False
        file_path = "invoice;final.pdf"

        # Mock successful subprocess response
        mock_result = {
            "ok": True,
            "mode": "structured",
            "doc": [
                {"page_no": 1, "label": "title", "text": "Test Document", "level": 1},
                {"page_no": 1, "label": "paragraph", "text": "Content here", "level": 0},
            ],
            "meta": {"file_path": file_path},
        }
        stdout_bytes = json.dumps(mock_result).encode("utf-8")

        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (stdout_bytes, b"")
        mock_popen.return_value = mock_proc

        result = component._process_docling_in_subprocess(file_path)

        assert result is not None
        assert result.data["doc"] == mock_result["doc"]
        assert result.data["file_path"] == file_path
        mock_proc.communicate.assert_called_once()

    @patch("subprocess.Popen")
    def test_process_docling_subprocess_drains_output_between_heartbeats(self, mock_popen):
        component = FileComponent()
        component.markdown = False
        mock_result = {"ok": True, "mode": "structured", "doc": [], "meta": {"file_path": "test.pdf"}}
        mock_proc = MagicMock()
        mock_proc.communicate.side_effect = [
            subprocess.TimeoutExpired(cmd="docling", timeout=5),
            (json.dumps(mock_result).encode("utf-8"), b""),
        ]
        mock_popen.return_value = mock_proc

        result = component._process_docling_in_subprocess("test.pdf")

        assert result is not None
        assert result.data["doc"] == []
        assert mock_proc.communicate.call_count == 2
        assert mock_proc.communicate.call_args_list[0].kwargs["input"] is not None
        assert mock_proc.communicate.call_args_list[1].kwargs["input"] is None

    @patch("lfx.components.files_and_knowledge.file.get_storage_service")
    @patch("lfx.components.files_and_knowledge.file.get_settings_service")
    def test_process_files_preserves_local_temp_marker_for_docling_in_s3(self, mock_settings, mock_storage, tmp_path):
        """Cloud downloads already on disk must not be reinterpreted as S3 keys."""
        from lfx.base.data.base_file import BaseFileComponent
        from lfx.schema.data import Data

        mock_settings.return_value.settings.storage_type = "s3"
        local_temp_file = tmp_path / "report.pdf"
        local_temp_file.write_bytes(b"pdf")
        component = FileComponent()
        component.advanced_mode = True
        component.markdown = False
        component.silent_errors = False
        base_file = BaseFileComponent.BaseFile(
            data=Data(data={"file_path": str(local_temp_file)}),
            path=local_temp_file,
            delete_after_processing=True,
            cleanup_local_file=True,
        )
        docling_result = Data(data={"doc": [{"text": "processed"}], "file_path": str(local_temp_file)})

        with patch.object(component, "_process_docling_subprocess_impl", return_value=docling_result) as mock_process:
            result = component.process_files([base_file])

        assert result
        mock_storage.assert_not_called()
        mock_process.assert_called_once_with(str(local_temp_file), str(local_temp_file))

    @patch("lfx.components.files_and_knowledge.file.get_storage_service")
    @patch("lfx.components.files_and_knowledge.file.get_settings_service")
    def test_docling_unmarked_absolute_path_still_requires_s3_key(self, mock_settings, mock_storage, tmp_path):
        """The local-temp bypass must not weaken validation for ordinary S3 inputs."""
        mock_settings.return_value.settings.storage_type = "s3"
        unmarked_file = tmp_path / "report.pdf"
        unmarked_file.write_bytes(b"pdf")
        component = FileComponent()

        with pytest.raises(ValueError, match="Invalid S3 path format"):
            component._process_docling_in_subprocess(str(unmarked_file))

        mock_storage.assert_not_called()

    def test_dynamic_outputs_have_tool_mode_enabled(self):
        """Test that all dynamically created outputs have tool_mode=True."""
        component = FileComponent()

        # Test single CSV file
        frontend_node = {"outputs": [], "template": {"path": {"file_path": ["test.csv"]}}}
        result = component.update_outputs(frontend_node, "path", ["test.csv"])
        for output in result["outputs"]:
            assert output.tool_mode is True, f"Output {output.name} should have tool_mode=True"

        # Test single JSON file
        frontend_node = {"outputs": [], "template": {"path": {"file_path": ["data.json"]}}}
        result = component.update_outputs(frontend_node, "path", ["data.json"])
        for output in result["outputs"]:
            assert output.tool_mode is True, f"Output {output.name} should have tool_mode=True"

        # Test multiple files
        frontend_node = {"outputs": [], "template": {"path": {"file_path": ["file1.txt", "file2.txt"]}}}
        result = component.update_outputs(frontend_node, "path", ["file1.txt", "file2.txt"])
        for output in result["outputs"]:
            assert output.tool_mode is True, f"Output {output.name} should have tool_mode=True"

        # Test advanced mode enabled
        frontend_node = {
            "outputs": [],
            "template": {
                "path": {"file_path": ["document.pdf"]},
                "advanced_mode": {"value": True},
            },
        }
        result = component.update_outputs(frontend_node, "advanced_mode", field_value=True)
        for output in result["outputs"]:
            assert output.tool_mode is True, f"Output {output.name} should have tool_mode=True"

        # Test advanced mode disabled
        frontend_node = {
            "outputs": [],
            "template": {
                "path": {"file_path": ["document.pdf"]},
                "advanced_mode": {"value": False},
            },
        }
        result = component.update_outputs(frontend_node, "advanced_mode", field_value=False)
        for output in result["outputs"]:
            assert output.tool_mode is True, f"Output {output.name} should have tool_mode=True"

    def test_file_path_str_input_exists_for_tool_mode(self):
        """Test that file_path_str input exists for tool mode."""
        component = FileComponent()

        # Find the file_path_str input
        file_path_str_input = None
        for input_field in component.inputs:
            if input_field.name == "file_path_str":
                file_path_str_input = input_field
                break

        assert file_path_str_input is not None, "file_path_str input should exist"
        assert file_path_str_input.tool_mode is True, "file_path_str should have tool_mode=True"

        # Check that the path FileInput has tool_mode=False
        path_input = None
        for input_field in component.inputs:
            if input_field.name == "path":
                path_input = input_field
                break

        assert path_input is not None, "path input should exist"
        assert path_input.tool_mode is False, "path FileInput should have tool_mode=False"

    def test_read_file_using_file_path_str(self, tmp_path):
        """Test reading a file using file_path_str parameter (tool mode)."""
        # Create a test file
        test_file = tmp_path / "test.txt"
        test_content = "Hello from tool mode!"
        test_file.write_text(test_content)

        # Create component and set file_path_str
        component = FileComponent()
        component.file_path_str = str(test_file)

        # Load the file
        result = component.load_files_message()

        assert result.text == test_content, f"Expected '{test_content}', got '{result.text}'"

    def test_read_file_using_path_when_file_path_str_not_provided(self, tmp_path):
        """Test that component falls back to uploaded file when file_path_str is not provided.

        This simulates the scenario where a file is uploaded via UI and then the Agent
        calls the component as a tool without providing file_path_str.
        When a file is uploaded via UI, the FileInput populates the file_path attribute.
        """
        # Create a test file
        test_file = tmp_path / "test_from_ui.txt"
        test_content = "Hello from uploaded file!"
        test_file.write_text(test_content)

        # Create component and simulate uploaded file
        component = FileComponent()
        # When user uploads file via UI, the FileInput sets the path attribute
        # which populates the file_path list (from FileMixin)
        component.path = str(test_file)  # Simulate FileInput value

        # DO NOT set file_path_str (simulating Agent calling tool without this parameter)
        # component.file_path_str should be None or empty

        # Load the file - should use path since file_path_str is not provided
        result = component.load_files_message()

        assert result.text == test_content, f"Expected '{test_content}', got '{result.text}'"

    def test_file_path_str_takes_priority_over_path(self, tmp_path):
        """Test that file_path_str takes priority when both are provided."""
        # Create two test files
        file1 = tmp_path / "file1.txt"
        file1.write_text("Content from path")

        file2 = tmp_path / "file2.txt"
        file2.write_text("Content from file_path_str")

        # Create component with both inputs set
        component = FileComponent()
        component.path = str(file1)  # Uploaded file via UI
        component.file_path_str = str(file2)  # Provided by Agent tool call

        # Load the file - should use file_path_str (priority)
        result = component.load_files_message()

        assert result.text == "Content from file_path_str", "file_path_str should take priority over path"


class TestFileComponentToolMode(ComponentTestBaseWithoutClient):
    """Tests for the tool mode functionality of FileComponent."""

    @pytest.fixture
    def component_class(self):
        return FileComponent

    @pytest.fixture
    def default_kwargs(self, tmp_path):
        notes = tmp_path / "notes.txt"
        notes.write_text("Meeting notes")
        return {"path": [str(notes)]}

    @pytest.fixture
    def file_names_mapping(self):
        return []

    def test_get_tool_description_without_files(self):
        """Test tool description when no files are uploaded."""
        component = FileComponent()
        component._attributes["path"] = None

        description = component.get_tool_description()

        assert description == "Loads and returns the content from uploaded files."

    def test_get_tool_description_with_single_file(self):
        """Test tool description includes single file name."""
        component = FileComponent()
        component._attributes["path"] = ["flow123/document.pdf"]

        description = component.get_tool_description()

        assert "document.pdf" in description
        assert "Available files:" in description

    def test_get_tool_description_with_multiple_files(self):
        """Test tool description includes all file names."""
        component = FileComponent()
        component._attributes["path"] = [
            "flow123/report.pdf",
            "flow123/data.csv",
            "flow123/notes.txt",
        ]

        description = component.get_tool_description()

        assert "report.pdf" in description
        assert "data.csv" in description
        assert "notes.txt" in description
        assert "Available files:" in description

    def test_get_tool_description_with_empty_list(self):
        """Test tool description with empty file list."""
        component = FileComponent()
        component._attributes["path"] = []

        description = component.get_tool_description()

        assert description == "Loads and returns the content from uploaded files."

    def test_description_property_returns_dynamic_description(self):
        """Test that description property returns dynamic description."""
        component = FileComponent()
        component._attributes["path"] = ["flow123/test.pdf"]

        # Access via property
        description = component.description

        assert "test.pdf" in description

    # ==================== Edge Cases: File Names ====================

    def test_get_tool_description_filename_with_spaces(self):
        """Test handling of filenames with spaces."""
        component = FileComponent()
        component._attributes["path"] = ["flow123/my document with spaces.pdf"]

        description = component.get_tool_description()

        assert "my document with spaces.pdf" in description

    def test_get_tool_description_filename_with_comma(self):
        """Test handling of filenames with commas."""
        component = FileComponent()
        component._attributes["path"] = ["flow123/file,with,commas.txt"]

        description = component.get_tool_description()

        assert "file,with,commas.txt" in description

    def test_get_tool_description_filename_with_multiple_dots(self):
        """Test handling of filenames with multiple dots."""
        component = FileComponent()
        component._attributes["path"] = ["flow123/file.name.with.dots.pdf"]

        description = component.get_tool_description()

        assert "file.name.with.dots.pdf" in description

    def test_get_tool_description_filename_with_special_characters(self):
        """Test handling of filenames with special characters."""
        component = FileComponent()
        component._attributes["path"] = [
            "flow123/file-with-dashes.pdf",
            "flow123/file_with_underscores.txt",
            "flow123/file (with) parentheses.doc",
        ]

        description = component.get_tool_description()

        assert "file-with-dashes.pdf" in description
        assert "file_with_underscores.txt" in description
        assert "file (with) parentheses.doc" in description

    def test_get_tool_description_filename_with_unicode(self):
        """Test handling of filenames with unicode characters."""
        component = FileComponent()
        component._attributes["path"] = [
            "flow123/文档.pdf",
            "flow123/документ.txt",
            "flow123/arquivo_português.pdf",
        ]

        description = component.get_tool_description()

        assert "文档.pdf" in description
        assert "документ.txt" in description
        assert "arquivo_português.pdf" in description

    def test_get_tool_description_filename_with_numbers(self):
        """Test handling of filenames with numbers."""
        component = FileComponent()
        component._attributes["path"] = [
            "flow123/report_2024_01_15.pdf",
            "flow123/v1.2.3_release_notes.txt",
        ]

        description = component.get_tool_description()

        assert "report_2024_01_15.pdf" in description
        assert "v1.2.3_release_notes.txt" in description

    def test_get_tool_description_very_long_filename(self):
        """Test handling of very long filenames."""
        component = FileComponent()
        long_name = "a" * 200 + ".pdf"
        component._attributes["path"] = [f"flow123/{long_name}"]

        description = component.get_tool_description()

        assert long_name in description

    def test_get_tool_description_filters_empty_paths(self):
        """Test that empty paths are filtered out."""
        component = FileComponent()
        component._attributes["path"] = ["flow123/valid.pdf", "", None, "flow123/another.txt"]

        description = component.get_tool_description()

        assert "valid.pdf" in description
        assert "another.txt" in description
        # Should not crash or include empty entries

    # ==================== _get_tools() Tests ====================

    @pytest.mark.asyncio
    async def test_get_tools_returns_tool_without_parameters(self):
        """Test that _get_tools() creates a tool without file_path_str parameter."""
        component = FileComponent()
        component._attributes["path"] = ["flow123/test.pdf"]

        tools = await component._get_tools()

        assert len(tools) == 1
        tool = tools[0]
        assert tool.name == "load_files_message"

        # Check that args_schema has no required fields (empty schema)
        schema = tool.args_schema.model_json_schema()
        properties = schema.get("properties", {})
        assert len(properties) == 0, f"Tool should have no parameters, but has: {properties}"

    @pytest.mark.asyncio
    async def test_get_tools_description_includes_filenames(self):
        """Test that tool description includes uploaded filenames."""
        component = FileComponent()
        component._attributes["path"] = ["flow123/important_document.pdf"]

        tools = await component._get_tools()

        assert len(tools) == 1
        tool = tools[0]
        assert "important_document.pdf" in tool.description

    @pytest.mark.asyncio
    async def test_get_tools_works_with_no_files(self):
        """Test that _get_tools() works even when no files are uploaded."""
        component = FileComponent()
        component._attributes["path"] = None

        tools = await component._get_tools()

        assert len(tools) == 1
        tool = tools[0]
        assert tool.name == "load_files_message"
        assert "Loads and returns the content from uploaded files" in tool.description

    @pytest.mark.asyncio
    async def test_get_tools_metadata(self):
        """Test that tool has correct metadata."""
        component = FileComponent()
        component._attributes["path"] = ["flow123/test.pdf"]

        tools = await component._get_tools()

        tool = tools[0]
        assert tool.metadata["display_name"] == "Read File"
        assert "test.pdf" in tool.metadata["display_description"]

    @pytest.mark.asyncio
    async def test_tool_execution_reads_uploaded_file(self, tmp_path):
        """Test that the tool correctly reads the uploaded file when executed."""
        # Create a test file
        test_file = tmp_path / "test_content.txt"
        test_content = "This is the file content for tool test."
        test_file.write_text(test_content)

        component = FileComponent()
        component._attributes["path"] = [str(test_file)]
        component.path = [str(test_file)]

        tools = await component._get_tools()
        tool = tools[0]

        # Execute the tool (it should read the file without any arguments)
        result = await tool.coroutine()

        assert test_content in result

    @pytest.mark.parametrize(
        ("advanced_mode", "loader_name"),
        [(False, "load_files_message"), (True, "load_files_markdown")],
    )
    @pytest.mark.asyncio
    async def test_tool_execution_offloads_sync_loader(
        self, monkeypatch, component_class, default_kwargs, advanced_mode, loader_name
    ):
        """Both synchronous loaders must run outside the event-loop thread (issue #14380)."""
        component = component_class(**default_kwargs)
        component.advanced_mode = advanced_mode
        event_loop_thread = threading.current_thread()
        loader_thread = None

        def fake_loader(_component):
            nonlocal loader_thread
            loader_thread = threading.current_thread()
            return "file contents"

        monkeypatch.setattr(component_class, loader_name, fake_loader)

        tool = (await component._get_tools())[0]
        result = await tool.coroutine()

        assert result == "file contents"
        assert loader_thread is not None
        assert loader_thread is not event_loop_thread

    @pytest.mark.asyncio
    async def test_cancelled_standard_loader_holds_bounded_admission_slot(self, monkeypatch, component_class):
        """A cancelled sync loader keeps its slot until its worker really exits."""
        load_limiter = asyncio.Semaphore(1)
        monkeypatch.setattr(file_component_module, "_get_file_tool_limiter", lambda: load_limiter)

        first_started = threading.Event()
        release_first = threading.Event()
        first_finished = threading.Event()
        second_started = threading.Event()
        call_lock = threading.Lock()
        call_count = 0

        def fake_loader(_component):
            nonlocal call_count
            with call_lock:
                call_count += 1
                current_call = call_count
            if current_call == 1:
                first_started.set()
                assert release_first.wait(timeout=2), "Cancelled standard loader was not released by the test"
                first_finished.set()
                return "first file"
            second_started.set()
            return "second file"

        monkeypatch.setattr(component_class, "load_files_message", fake_loader)
        first_tool = (await component_class()._get_tools())[0]
        second_tool = (await component_class()._get_tools())[0]
        first_task = asyncio.create_task(first_tool.coroutine())
        assert await asyncio.to_thread(first_started.wait, 1), "Standard loader did not start"

        first_task.cancel()
        second_task = asyncio.create_task(second_tool.coroutine())
        try:
            assert not await asyncio.to_thread(second_started.wait, 0.1), (
                "A second loader started before the cancelled worker released its admission slot"
            )
        finally:
            release_first.set()

        with pytest.raises(asyncio.CancelledError):
            await first_task
        assert first_finished.is_set()
        assert await asyncio.wait_for(second_task, timeout=2) == "second file"
        assert second_started.is_set()

    @pytest.mark.asyncio
    @patch("subprocess.Popen")
    async def test_tool_cancellation_kills_and_reaps_docling_subprocess(self, mock_popen, monkeypatch, component_class):
        component = component_class()
        component.advanced_mode = True
        component.md_image_placeholder = "<!-- image -->"
        component.md_page_break_placeholder = ""
        component.pipeline = "standard"
        component.ocr_engine = "None"

        started = threading.Event()
        allow_poll = threading.Event()
        stopped = threading.Event()
        released = threading.Event()
        reaped = threading.Event()
        finished = threading.Event()
        communicate_calls = 0
        mock_proc = MagicMock()

        def communicate(*args, **kwargs):  # noqa: ARG001
            nonlocal communicate_calls
            communicate_calls += 1
            if communicate_calls == 1:
                started.set()
                assert allow_poll.wait(timeout=2), "Docling cancellation checkpoint was not released"
                raise subprocess.TimeoutExpired(cmd="docling", timeout=5)
            if stopped.is_set():
                reaped.set()
                return b"", b""
            assert released.wait(timeout=2), "Abandoned Docling subprocess was not released by the test"
            return b"", b""

        mock_proc.communicate.side_effect = communicate
        mock_proc.kill.side_effect = stopped.set
        mock_proc.terminate.side_effect = stopped.set
        mock_popen.return_value = mock_proc

        def fake_loader(file_component):
            try:
                return file_component._process_docling_subprocess_impl("test.pdf", "test.pdf")
            finally:
                finished.set()

        monkeypatch.setattr(component_class, "load_files_markdown", fake_loader)

        tool = (await component._get_tools())[0]
        task = asyncio.create_task(tool.coroutine())
        assert await asyncio.to_thread(started.wait, 1), "Docling subprocess did not start"

        task.cancel()
        await asyncio.sleep(0.01)
        allow_poll.set()
        try:
            with pytest.raises(asyncio.CancelledError):
                await task
            assert stopped.is_set(), "Docling subprocess was not stopped after tool cancellation"
            assert reaped.is_set(), "Docling subprocess was not reaped after tool cancellation"
            assert finished.is_set(), "Loader worker did not finish cancellation cleanup"
        finally:
            released.set()
            await asyncio.to_thread(finished.wait, 2)

    @pytest.mark.parametrize(
        ("loader_error", "expected_log"),
        [
            (file_component_module._FileToolCancelledError(), None),
            (ValueError("cleanup failed"), "File loader failed while cleaning up a cancelled tool call"),
        ],
        ids=["cooperative-cancel", "cleanup-failure"],
    )
    @pytest.mark.asyncio
    async def test_cancelled_tool_call_reports_no_shielded_future_error(
        self, monkeypatch, component_class, loader_error, expected_log
    ):
        """A loader error inside the cleanup window must not reach the loop exception handler.

        On Python 3.14, an ``asyncio.shield`` whose outer future is cancelled reports the
        inner task's eventual exception to the loop. Awaiting the loader through a shield
        therefore logged "_FileToolCancelledError exception in shielded future" as an ERROR
        on every cancelled call, although the tool handles that error.
        """
        mock_logger = MagicMock()
        monkeypatch.setattr(file_component_module, "logger", mock_logger)
        started = threading.Event()
        finished = threading.Event()

        def fake_loader(_component):
            started.set()
            try:
                cancel_event = file_component_module._FILE_TOOL_CANCEL_EVENT.get()
                assert cancel_event is not None
                assert cancel_event.wait(timeout=2), "Tool cancellation did not signal the loader"
                raise loader_error
            finally:
                finished.set()

        monkeypatch.setattr(component_class, "load_files_message", fake_loader)

        with _record_loop_exception_reports() as reports:
            tool = (await component_class()._get_tools())[0]
            task = asyncio.create_task(tool.coroutine())
            assert await asyncio.to_thread(started.wait, 1), "Loader did not start"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert finished.is_set(), "Tool call returned before the loader's cooperative cleanup"
            await asyncio.sleep(0)

        assert _shielded_future_reports(reports) == []
        assert [context for context in reports if context.get("exception") is loader_error] == []
        if expected_log is None:
            mock_logger.error.assert_not_called()
        else:
            mock_logger.error.assert_called_once_with(expected_log, exc_info=loader_error)
        mock_logger.exception.assert_not_called()

    @pytest.mark.asyncio
    async def test_loader_failure_after_abandonment_is_logged(self, monkeypatch, component_class):
        """A loader that outlives the cleanup window keeps its slot and has its failure logged."""
        monkeypatch.setattr(file_component_module, "_FILE_TOOL_CANCEL_WAIT_SECONDS", 0.01)
        load_limiter = asyncio.Semaphore(1)
        monkeypatch.setattr(file_component_module, "_get_file_tool_limiter", lambda: load_limiter)
        mock_logger = MagicMock()
        monkeypatch.setattr(file_component_module, "logger", mock_logger)
        started = threading.Event()
        release = threading.Event()
        failure = ValueError("loader failed after abandonment")

        def fake_loader(_component):
            started.set()
            assert release.wait(timeout=2), "Abandoned loader was not released by the test"
            raise failure

        monkeypatch.setattr(component_class, "load_files_message", fake_loader)

        with _record_loop_exception_reports() as reports:
            tool = (await component_class()._get_tools())[0]
            task = asyncio.create_task(tool.coroutine())
            assert await asyncio.to_thread(started.wait, 1), "Loader did not start"
            task.cancel()
            try:
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert load_limiter.locked(), "Abandoned loader released its admission slot early"
                mock_logger.error.assert_not_called()
            finally:
                release.set()
            # The slot is released by a done-callback on the loader task, so reacquiring
            # it means the loader has finished and its other done-callbacks have run.
            await asyncio.wait_for(load_limiter.acquire(), timeout=2)
            load_limiter.release()

        assert _shielded_future_reports(reports) == []
        mock_logger.error.assert_called_once_with(
            "Abandoned file loader failed after its caller was cancelled", exc_info=failure
        )

    @pytest.mark.asyncio
    async def test_cancelled_loader_task_still_signals_worker(self, monkeypatch, component_class):
        """Cancelling the loader task leaves its worker thread running, so the tool must still signal it."""
        started = threading.Event()
        signalled = threading.Event()

        def fake_loader(_component):
            started.set()
            cancel_event = file_component_module._FILE_TOOL_CANCEL_EVENT.get()
            if cancel_event is not None and cancel_event.wait(timeout=2):
                signalled.set()
            return "file contents"

        monkeypatch.setattr(component_class, "load_files_message", fake_loader)

        tool = (await component_class()._get_tools())[0]
        task = asyncio.create_task(tool.coroutine())
        assert await asyncio.to_thread(started.wait, 1), "Loader did not start"
        loader_tasks = [
            pending
            for pending in asyncio.all_tasks()
            if getattr(pending.get_coro(), "__name__", "") == "_adispatch" and pending is not task
        ]
        assert len(loader_tasks) == 1, "Expected exactly one running loader task"
        loader_tasks[0].cancel()

        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(signalled.wait, 2), "Worker thread was not signalled to stop"

    # ==================== Error Handling Tests ====================

    @pytest.mark.asyncio
    async def test_tool_execution_handles_missing_file(self):
        """Test that tool handles missing file gracefully."""
        component = FileComponent()
        component._attributes["path"] = ["/nonexistent/path/file.txt"]
        component.path = ["/nonexistent/path/file.txt"]

        tools = await component._get_tools()
        tool = tools[0]

        # Execute the tool - should return error message, not crash
        result = await tool.coroutine()

        assert "Error" in result or "not found" in result.lower()

    @pytest.mark.asyncio
    async def test_tool_execution_handles_empty_file_list(self):
        """Test that tool handles empty file list."""
        component = FileComponent()
        component._attributes["path"] = []
        component.path = []

        tools = await component._get_tools()
        tool = tools[0]

        # Execute the tool - should handle gracefully
        result = await tool.coroutine()

        # Should return an error or empty result, not crash
        assert result is not None

    def test_add_tool_output_is_enabled(self):
        """Test that add_tool_output is True for FileComponent."""
        component = FileComponent()

        assert hasattr(component, "add_tool_output")
        # Note: add_tool_output is a class attribute
        assert FileComponent.add_tool_output is True

    # ==================== Integration Tests ====================

    def test_file_path_str_input_has_tool_mode_true(self):
        """Verify file_path_str input has tool_mode=True for Toolset toggle."""
        component = FileComponent()

        file_path_str_input = None
        for input_field in component.inputs:
            if input_field.name == "file_path_str":
                file_path_str_input = input_field
                break

        assert file_path_str_input is not None
        assert file_path_str_input.tool_mode is True

    def test_output_has_tool_mode_true(self):
        """Verify the main output has tool_mode=True."""
        component = FileComponent()

        # Check static outputs
        for output in component.outputs:
            if output.name == "message":
                assert output.tool_mode is True
                break
        else:
            pytest.fail("Output 'message' not found in component outputs")

    # ==================== Cloud Storage Temp File Cleanup Tests ====================

    @patch("lfx.base.data.cloud_storage_utils.create_s3_client")
    @patch("lfx.base.data.cloud_storage_utils.validate_aws_credentials")
    def test_s3_temp_file_cleanup_on_download_failure(
        self,
        mock_validate,  # noqa: ARG002
        mock_create_client,
        monkeypatch,
        tmp_path,
    ):
        """Test that temp file is cleaned up when S3 download fails."""
        component = FileComponent()
        component.set_attributes(
            {
                "storage_location": [{"name": "AWS"}],
                "aws_access_key_id": "test_key",
                "aws_secret_access_key": "test_secret",
                "bucket_name": "test-bucket",
                "s3_file_key": "test-file.txt",
            }
        )

        # Mock S3 client to raise an exception during download
        mock_s3_client = MagicMock()
        mock_s3_client.download_fileobj.side_effect = Exception("S3 download failed")
        mock_create_client.return_value = mock_s3_client

        # Route the component's temp file into the directory we actually assert on.
        temp_dir = tmp_path / "component-tmp"
        temp_dir.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temp_dir))

        # Attempt to read from S3 - should fail and clean up temp file
        with pytest.raises(RuntimeError, match="Failed to download file from S3"):
            component._read_from_aws_s3()

        # Verify no temp files are left behind
        leftovers = list(temp_dir.iterdir())
        assert leftovers == [], f"Temp files not cleaned up: {leftovers}"

    @patch("lfx.base.data.cloud_storage_utils.create_s3_client")
    @patch("lfx.base.data.cloud_storage_utils.validate_aws_credentials")
    def test_s3_download_uses_explicit_local_cleanup(self, mock_validate, mock_create_client):  # noqa: ARG002
        """Successful AWS downloads must remain eligible for local temp cleanup."""
        component = FileComponent()
        component.set_attributes(
            {
                "storage_location": [{"name": "AWS"}],
                "aws_access_key_id": "test_key",
                "aws_secret_access_key": "test_secret",
                "bucket_name": "test-bucket",
                "s3_file_key": "test-file.txt",
            }
        )
        mock_s3_client = MagicMock()
        mock_s3_client.download_fileobj.side_effect = lambda _bucket, _key, target: target.write(b"SAFE_CANARY")
        mock_create_client.return_value = mock_s3_client

        base_file = component._read_from_aws_s3()[0]

        assert base_file.cleanup_local_file is True
        assert base_file.path.read_bytes() == b"SAFE_CANARY"
        component._delete_after_processing(base_file)
        assert not base_file.path.exists()

    @patch("lfx.base.data.cloud_storage_utils.create_google_drive_service")
    @pytest.mark.usefixtures("fake_googleapiclient")
    def test_google_drive_temp_file_cleanup_on_download_failure(self, mock_create_service, monkeypatch, tmp_path):
        """Test that temp file is cleaned up when Google Drive download fails."""
        component = FileComponent()
        component.set_attributes(
            {
                "storage_location": [{"name": "Google Drive"}],
                "service_account_key": '{"type": "service_account", "project_id": "test"}',
                "file_id": "test-file-id",
            }
        )

        # Mock Google Drive service
        mock_drive_service = MagicMock()
        # Metadata call succeeds
        mock_drive_service.files().get().execute.return_value = {"name": "test-file.txt"}
        # Media download fails
        mock_drive_service.files().get_media.side_effect = Exception("Drive download failed")
        mock_create_service.return_value = mock_drive_service

        # Route the component's temp file into the directory we actually assert on, so the
        # check cannot race other tests writing into the shared system temp directory.
        temp_dir = tmp_path / "component-tmp"
        temp_dir.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temp_dir))

        # Attempt to read from Google Drive - should fail and clean up temp file
        with pytest.raises(RuntimeError, match="Failed to download file from Google Drive"):
            component._read_from_google_drive()

        # Verify no temp files are left behind
        leftovers = list(temp_dir.iterdir())
        assert leftovers == [], f"Temp files not cleaned up: {leftovers}"

    @staticmethod
    def _apply_windows_unlink_semantics(monkeypatch):
        """Emulate Windows deletion semantics for `Path.unlink`.

        On Windows, deleting a file whose handle is still open raises PermissionError.

        POSIX allows that deletion, so without this the cleanup assertions pass on Linux/macOS
        CI regardless of whether cleanup happens before or after the file handle is closed.

        Only `Path.unlink` is patched: if the component ever switches to `os.unlink` or
        `os.remove`, these tests go vacuous and must be updated to patch that instead.
        `monkeypatch` undoes both patches at teardown, so there is nothing to unwind here.
        """
        from pathlib import Path

        handles = []
        real_ntf = tempfile.NamedTemporaryFile
        real_unlink = Path.unlink

        def tracking_ntf(*args, **kwargs):
            handle = real_ntf(*args, **kwargs)
            handles.append(handle)
            return handle

        def windows_unlink(self, *args, **kwargs):
            if any(handle.name == str(self) and not handle.closed for handle in handles):
                msg = "The process cannot access the file because it is being used by another process"
                raise PermissionError(32, msg)
            return real_unlink(self, *args, **kwargs)

        monkeypatch.setattr(tempfile, "NamedTemporaryFile", tracking_ntf)
        monkeypatch.setattr(Path, "unlink", windows_unlink)

    @patch("lfx.base.data.cloud_storage_utils.create_s3_client")
    @patch("lfx.base.data.cloud_storage_utils.validate_aws_credentials")
    def test_s3_failed_download_closes_handle_before_cleanup(
        self,
        mock_validate,  # noqa: ARG002
        mock_create_client,
        monkeypatch,
        tmp_path,
    ):
        """A failed S3 download must close its temp file before deleting it.

        Fails if the cleanup moves back inside the `NamedTemporaryFile` context.
        """
        component = FileComponent()
        component.set_attributes(
            {
                "storage_location": [{"name": "AWS"}],
                "aws_access_key_id": "test_key",
                "aws_secret_access_key": "test_secret",
                "bucket_name": "test-bucket",
                "s3_file_key": "test-file.txt",
            }
        )
        mock_s3_client = MagicMock()
        mock_s3_client.download_fileobj.side_effect = Exception("S3 download failed")
        mock_create_client.return_value = mock_s3_client
        temp_dir = tmp_path / "component-tmp"
        temp_dir.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temp_dir))

        self._apply_windows_unlink_semantics(monkeypatch)

        with pytest.raises(RuntimeError, match="Failed to download file from S3"):
            component._read_from_aws_s3()

        leftovers = list(temp_dir.iterdir())
        assert leftovers == [], f"Partial download left behind under Windows delete semantics: {leftovers}"

    @patch("googleapiclient.http.MediaIoBaseDownload")
    @patch("lfx.base.data.cloud_storage_utils.create_google_drive_service")
    def test_google_drive_failed_download_closes_handle_before_cleanup(
        self, mock_create_service, mock_downloader_class, monkeypatch, tmp_path
    ):
        """A failed Google Drive download must close its temp file before deleting it.

        The download fails mid-stream, after a chunk has been written, so the temp file holds
        partial content. Fails if the cleanup moves back inside the `NamedTemporaryFile` context.
        """
        component = FileComponent()
        component.set_attributes(
            {
                "storage_location": [{"name": "Google Drive"}],
                "service_account_key": '{"type": "service_account", "project_id": "test"}',
                "file_id": "test-file-id",
            }
        )
        mock_drive_service = MagicMock()
        mock_drive_service.files().get().execute.return_value = {"name": "test-file.txt"}
        mock_create_service.return_value = mock_drive_service

        def make_downloader(fd, _request):
            downloader = MagicMock()

            def next_chunk():
                fd.write(b"partial chunk")
                msg = "Drive download failed"
                raise OSError(msg)

            downloader.next_chunk.side_effect = next_chunk
            return downloader

        mock_downloader_class.side_effect = make_downloader
        temp_dir = tmp_path / "component-tmp"
        temp_dir.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temp_dir))

        self._apply_windows_unlink_semantics(monkeypatch)

        with pytest.raises(RuntimeError, match="Failed to download file from Google Drive"):
            component._read_from_google_drive()

        leftovers = list(temp_dir.iterdir())
        assert leftovers == [], f"Partial download left behind under Windows delete semantics: {leftovers}"

    @pytest.fixture
    def temp_file_close_failure(self, monkeypatch, tmp_path):
        """Record real temp files and emulate a closing flush failure after releasing the handle."""
        # Keep downloads separate from the notes.txt created by default_kwargs.
        temp_dir = tmp_path / "component-tmp"
        temp_dir.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temp_dir))
        self._apply_windows_unlink_semantics(monkeypatch)
        real_ntf = tempfile.NamedTemporaryFile
        handles = []
        close_error = OSError("Temporary file flush failed during close")

        def failing_close_ntf(*args, **kwargs):
            """Make the real context manager encounter an error when it closes its file."""
            handle = real_ntf(*args, **kwargs)
            handles.append(handle)
            real_close = handle.file.close

            def close_with_error():
                """Release the handle before raising, as a buffered-file flush failure does."""
                if not handle.file.closed:
                    real_close()
                    raise close_error

            monkeypatch.setattr(handle.file, "close", close_with_error)
            return handle

        monkeypatch.setattr(tempfile, "NamedTemporaryFile", failing_close_ntf)
        return handles, close_error, temp_dir

    @patch("lfx.base.data.cloud_storage_utils.create_s3_client")
    @patch("lfx.base.data.cloud_storage_utils.validate_aws_credentials")
    def test_s3_temp_file_cleanup_on_close_failure(
        self,
        mock_validate,  # noqa: ARG002
        mock_create_client,
        temp_file_close_failure,
    ):
        """A closing flush failure must remove the S3 download and preserve its cause."""
        from pathlib import Path

        component = FileComponent()
        component.set_attributes({"bucket_name": "test-bucket", "s3_file_key": "test-file.txt"})
        mock_create_client.return_value.download_fileobj.side_effect = lambda _bucket, _key, fd: fd.write(b"download")
        handles, close_error, temp_dir = temp_file_close_failure

        with pytest.raises(RuntimeError, match="Failed to download file from S3") as exc_info:
            component._read_from_aws_s3()

        assert exc_info.value.__cause__ is close_error
        assert len(handles) == 1
        assert handles[0].closed
        assert not Path(handles[0].name).exists()
        assert list(temp_dir.iterdir()) == []
        mock_create_client.return_value.download_fileobj.assert_called_once()

    @patch("googleapiclient.http.MediaIoBaseDownload")
    @patch("lfx.base.data.cloud_storage_utils.create_google_drive_service")
    def test_google_drive_temp_file_cleanup_on_close_failure(
        self, mock_create_service, mock_downloader_class, temp_file_close_failure
    ):
        """A closing flush failure must remove the Drive download and preserve its cause."""
        from pathlib import Path

        component = FileComponent()
        component.set_attributes(
            {
                "service_account_key": '{"type": "service_account", "project_id": "test"}',
                "file_id": "test-file-id",
            }
        )
        mock_create_service.return_value.files().get().execute.return_value = {"name": "test-file.txt"}

        def make_downloader(fd, _request):
            """Write a successful download so only the closing flush fails."""
            downloader = MagicMock()

            def next_chunk():
                """Write content and report the download as complete."""
                fd.write(b"download")
                return None, True

            downloader.next_chunk.side_effect = next_chunk
            return downloader

        mock_downloader_class.side_effect = make_downloader
        handles, close_error, temp_dir = temp_file_close_failure

        with pytest.raises(RuntimeError, match="Failed to download file from Google Drive") as exc_info:
            component._read_from_google_drive()

        assert exc_info.value.__cause__ is close_error
        assert len(handles) == 1
        assert handles[0].closed
        assert not Path(handles[0].name).exists()
        assert list(temp_dir.iterdir()) == []
        mock_downloader_class.assert_called_once()

    @patch("googleapiclient.http.MediaIoBaseDownload")
    @patch("lfx.base.data.cloud_storage_utils.create_google_drive_service")
    def test_google_drive_download_uses_explicit_local_cleanup(self, mock_create_service, mock_downloader_class):
        """Successful Drive downloads must remain eligible for local temp cleanup."""
        component = FileComponent()
        component.set_attributes(
            {
                "storage_location": [{"name": "Google Drive"}],
                "service_account_key": '{"type": "service_account", "project_id": "test"}',
                "file_id": "test-file-id",
            }
        )
        mock_drive_service = MagicMock()
        mock_drive_service.files().get().execute.return_value = {"name": "test-file.txt"}
        mock_create_service.return_value = mock_drive_service
        mock_downloader_class.return_value.next_chunk.return_value = (None, True)

        base_file = component._read_from_google_drive()[0]

        assert base_file.cleanup_local_file is True
        assert base_file.path.exists()
        component._delete_after_processing(base_file)
        assert not base_file.path.exists()


class TestFileComponentCloudEnvironment:
    """Test FileComponent behavior in cloud environments."""

    def test_advanced_mode_disabled_in_cloud(self, monkeypatch):
        """Test that advanced_mode and all Docling fields are disabled when ASTRA_CLOUD_DISABLE_COMPONENT is set."""
        # Set the environment variable to simulate cloud environment
        monkeypatch.setenv("ASTRA_CLOUD_DISABLE_COMPONENT", "true")

        component = FileComponent()
        build_config = {
            "advanced_mode": {"show": True, "value": False},
            "pipeline": {"show": False},
            "ocr_engine": {"show": False},
            "doc_key": {"show": False},
            "md_image_placeholder": {"show": False},
            "md_page_break_placeholder": {"show": False},
            "path": {"file_path": ["document.pdf"]},
        }

        result = component.update_build_config(build_config, ["document.pdf"], "path")

        # In cloud, advanced_mode should be hidden regardless of file type
        assert result["advanced_mode"]["show"] is False, "advanced_mode should be hidden in cloud"
        assert result["advanced_mode"]["value"] is False, "advanced_mode value should be False in cloud"
        # All related fields should be hidden
        assert result["pipeline"]["show"] is False
        assert result["ocr_engine"]["show"] is False
        assert result["ocr_engine"]["value"] == "None"
        assert result["doc_key"]["show"] is False
        assert result["md_image_placeholder"]["show"] is False
        assert result["md_page_break_placeholder"]["show"] is False

    def test_advanced_mode_toggle_disabled_in_cloud(self, monkeypatch):
        """Test that toggling advanced_mode in cloud doesn't show Docling fields."""
        monkeypatch.setenv("ASTRA_CLOUD_DISABLE_COMPONENT", "true")

        component = FileComponent()
        build_config = {
            "advanced_mode": {"show": True, "value": True},
            "pipeline": {"show": False},
            "ocr_engine": {"show": False},
            "doc_key": {"show": False},
            "md_image_placeholder": {"show": False},
            "md_page_break_placeholder": {"show": False},
        }

        result = component.update_build_config(build_config, field_value=True, field_name="advanced_mode")

        # Even if advanced_mode is toggled to True, it should be disabled in cloud
        assert result["advanced_mode"]["show"] is False
        assert result["advanced_mode"]["value"] is False
        # All Docling fields should remain hidden
        assert result["pipeline"]["show"] is False
        assert result["ocr_engine"]["show"] is False
        assert result["ocr_engine"]["value"] == "None"

    def test_pipeline_change_disabled_in_cloud(self, monkeypatch):
        """Test that changing pipeline in cloud doesn't show OCR engine."""
        monkeypatch.setenv("ASTRA_CLOUD_DISABLE_COMPONENT", "true")

        component = FileComponent()
        build_config = {
            "advanced_mode": {"show": False, "value": False},
            "pipeline": {"show": False},
            "ocr_engine": {"show": False, "value": "easyocr"},
        }

        result = component.update_build_config(build_config, "standard", "pipeline")

        # Even if pipeline is set to "standard", OCR engine should be disabled in cloud
        assert result["ocr_engine"]["show"] is False
        assert result["ocr_engine"]["value"] == "None"


class TestFileComponentStorageLocation:
    """Tests for default Local storage and Storage Location in advanced controls."""

    def test_storage_location_defaults_to_local(self):
        """Test that storage_location input defaults to Local when component is dropped."""
        storage_input = next(i for i in FileComponent.inputs if i.name == "storage_location")
        assert storage_input.value == [{"name": "Local", "icon": "hard-drive"}]

    def test_storage_location_is_advanced(self):
        """Test that storage_location is in advanced controls."""
        storage_input = next(i for i in FileComponent.inputs if i.name == "storage_location")
        assert storage_input.advanced is True


_LOADER_MODULES = (
    "lfx.components.files_and_knowledge.file",
    "lfx.base.data.base_file",
    "lfx.base.data.utils",
    "lfx.base.data.storage_utils",
)


def _forbid_run_until_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if the loader chain falls back to a thread-plus-new-loop hop."""

    def _hop(coro):
        coro.close()
        msg = "Read File loader chain fell back to run_until_complete"
        raise AssertionError(msg)

    for module in _LOADER_MODULES:
        monkeypatch.setattr(f"{module}.run_until_complete", _hop)


class TestFileComponentAsyncLoaderChain:
    """The Read File loaders are awaited end to end instead of hopping threads per read."""

    @pytest.fixture
    def s3_storage(self, monkeypatch, tmp_path):
        settings_service = SimpleNamespace(
            settings=SimpleNamespace(
                storage_type="s3",
                restrict_local_file_access=False,
                config_dir=str(tmp_path / "config"),
                database_url="",
            )
        )
        objects: dict[tuple[str, str], bytes] = {}
        storage_service = SimpleNamespace(
            objects=objects,
            get_file=AsyncMock(side_effect=lambda namespace, name: objects[(namespace, name)]),
            get_file_size=AsyncMock(side_effect=lambda namespace, name: len(objects[(namespace, name)])),
            delete_file=AsyncMock(),
        )
        for module in (*_LOADER_MODULES, "lfx.utils.file_path_security"):
            monkeypatch.setattr(f"{module}.get_settings_service", lambda: settings_service, raising=False)
        for module in _LOADER_MODULES:
            monkeypatch.setattr(f"{module}.get_storage_service", lambda: storage_service, raising=False)
        return storage_service

    @pytest.mark.asyncio
    async def test_tool_awaits_loader_chain_without_thread_hop(self, monkeypatch, tmp_path):
        text_file = tmp_path / "notes.txt"
        text_file.write_text("read by the tool", encoding="utf-8")
        component = FileComponent()
        component._attributes["path"] = [str(text_file)]
        component.path = [str(text_file)]
        _forbid_run_until_complete(monkeypatch)

        tool = (await component._get_tools())[0]

        assert await tool.coroutine() == "read by the tool"

    @pytest.mark.asyncio
    async def test_graph_output_awaits_loader_chain_without_thread_hop(self, monkeypatch, tmp_path):
        text_file = tmp_path / "notes.txt"
        text_file.write_text("read by the graph", encoding="utf-8")
        component = FileComponent()
        component.path = [str(text_file)]
        _forbid_run_until_complete(monkeypatch)

        message = await component._get_output_result(component._outputs_map["message"])

        assert message.text == "read by the graph"

    @pytest.mark.asyncio
    async def test_s3_tool_reads_through_storage_service_on_the_loop(self, monkeypatch, s3_storage):
        s3_storage.objects[("user-id", "notes.txt")] = b"stored notes"
        component = FileComponent()
        component._user_id = "user-id"
        component._attributes["path"] = ["user-id/notes.txt"]
        component.path = ["user-id/notes.txt"]
        _forbid_run_until_complete(monkeypatch)

        tool = (await component._get_tools())[0]

        assert await tool.coroutine() == "stored notes"
        s3_storage.get_file.assert_awaited_once_with("user-id", "notes.txt")
        s3_storage.get_file_size.assert_awaited_once_with("user-id", "notes.txt")
        s3_storage.delete_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_s3_text_encoding_override_preserves_accents_and_metadata(self, s3_storage):
        content = "Café résumé naïve"
        s3_storage.objects[("user-id", "cafe.txt")] = content.encode("cp1252")
        component = FileComponent()
        component._user_id = "user-id"
        component.path = ["user-id/cafe.txt"]
        component.text_encoding = "cp1252"

        message = await component.aload_files_message()

        assert message.text == content
        assert message.data["encoding"] == "cp1252"
        s3_storage.get_file.assert_awaited_once_with("user-id", "cafe.txt")

    @pytest.mark.asyncio
    async def test_s3_image_validation_awaits_storage_read(self, monkeypatch, s3_storage):
        from lfx.base.data.base_file import BaseFileComponent
        from lfx.schema.data import Data

        # JPEG magic bytes behind a .png name: validation must read the object and reject it.
        s3_storage.objects[("user-id", "photo.png")] = b"\xff\xd8\xff\xe0" + b"\x00" * 16
        component = FileComponent()
        component.silent_errors = False
        _forbid_run_until_complete(monkeypatch)
        image = BaseFileComponent.BaseFile(Data(data={"file_path": "user-id/photo.png"}), Path("user-id/photo.png"))

        with pytest.raises(ValueError, match=r"photo\.png"):
            await component.aprocess_files([image])

        s3_storage.get_file.assert_awaited_once_with("user-id", "photo.png")

    @pytest.mark.asyncio
    @patch("subprocess.Popen")
    async def test_s3_docling_download_is_awaited_and_temp_file_removed(self, mock_popen, monkeypatch, s3_storage):
        s3_storage.objects[("user-id", "report.pdf")] = b"%PDF-1.4 fake"
        component = FileComponent()
        component.markdown = False
        component.md_image_placeholder = "<!-- image -->"
        component.md_page_break_placeholder = ""
        component.pipeline = "standard"
        component.ocr_engine = "None"
        docling_threads: list[threading.Thread] = []
        mock_proc = MagicMock()

        def communicate(*args, **kwargs):  # noqa: ARG001
            docling_threads.append(threading.current_thread())
            local_path = json.loads(kwargs["input"])["file_path"]
            assert Path(local_path).read_bytes() == b"%PDF-1.4 fake"
            result = {"ok": True, "mode": "structured", "doc": [], "meta": {"file_path": local_path}}
            return json.dumps(result).encode("utf-8"), b""

        mock_proc.communicate.side_effect = communicate
        mock_popen.return_value = mock_proc
        _forbid_run_until_complete(monkeypatch)

        result = await component._aprocess_docling_in_subprocess("user-id/report.pdf")

        assert result.data["file_path"] == "user-id/report.pdf"
        s3_storage.get_file.assert_awaited_once_with("user-id", "report.pdf")
        local_path = json.loads(mock_proc.communicate.call_args.kwargs["input"])["file_path"]
        assert not Path(local_path).exists(), "downloaded Docling temp file was not removed"
        assert docling_threads
        assert threading.current_thread() not in docling_threads

    def test_cancelled_queued_docling_worker_removes_download(self, s3_storage, tmp_path):
        """A cancelled graph call must leave a queued worker responsible for its temp file."""
        from lfx.schema.data import Data

        local_file = tmp_path / "download.pdf"
        local_file.write_bytes(b"%PDF-1.4 fake")
        component = FileComponent()
        blocker_started = threading.Event()
        release_blocker = threading.Event()
        parser_ran = threading.Event()

        def parse_file(*_args):
            parser_ran.set()
            return Data(data={"text": "parsed"})

        async def run_case():
            loop = asyncio.get_running_loop()
            with ThreadPoolExecutor(max_workers=1) as executor:
                loop.set_default_executor(executor)
                blocker = loop.run_in_executor(None, lambda: (blocker_started.set(), release_blocker.wait(5)))
                assert blocker_started.wait(2)
                try:
                    with (
                        patch.object(
                            FileComponent,
                            "_get_local_file_for_docling",
                            new=AsyncMock(return_value=(str(local_file), True)),
                        ),
                        patch.object(FileComponent, "_process_docling_subprocess_impl", side_effect=parse_file),
                    ):
                        load = asyncio.create_task(component._aprocess_docling_in_subprocess("user-id/report.pdf"))
                        await asyncio.sleep(0.05)
                        assert not parser_ran.is_set()
                        load.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await load
                        assert local_file.exists()

                        release_blocker.set()
                        await blocker
                        for _ in range(200):
                            if parser_ran.is_set() and not local_file.exists():
                                break
                            await asyncio.sleep(0.01)
                        assert parser_ran.is_set()
                        assert not local_file.exists()
                finally:
                    release_blocker.set()

        asyncio.run(run_case())
        s3_storage.get_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cancelled_native_loader_holds_admission_until_worker_exits(self, monkeypatch, tmp_path):
        """Cancelling the tool must not free its slot while the parser thread is still running."""
        from lfx.schema.data import Data

        load_limiter = asyncio.Semaphore(1)
        monkeypatch.setattr(file_component_module, "_get_file_tool_limiter", lambda: load_limiter)
        first_started = threading.Event()
        release_first = threading.Event()
        first_finished = threading.Event()
        second_started = threading.Event()

        def blocking_parse(file_path: str) -> Data:
            if file_path.endswith("first.txt"):
                first_started.set()
                assert release_first.wait(timeout=5), "cancelled parser was not released by the test"
                first_finished.set()
            else:
                second_started.set()
            return Data(data={"file_path": file_path, "text": Path(file_path).name})

        async def fake_parse(file_path: str, *, silent_errors: bool, encoding: str | None = None) -> Data:  # noqa: ARG001
            return await asyncio.to_thread(blocking_parse, file_path)

        monkeypatch.setattr(file_component_module, "aparse_text_file_to_data", fake_parse)

        async def tool_for(name: str):
            file_path = tmp_path / name
            file_path.write_text(name, encoding="utf-8")
            component = FileComponent()
            component._attributes["path"] = [str(file_path)]
            component.path = [str(file_path)]
            return (await component._get_tools())[0]

        first_tool = await tool_for("first.txt")
        second_tool = await tool_for("second.txt")
        first_task = asyncio.create_task(first_tool.coroutine())
        assert await asyncio.to_thread(first_started.wait, 2), "native loader did not start parsing"

        first_task.cancel()
        second_task = asyncio.create_task(second_tool.coroutine())
        try:
            assert not await asyncio.to_thread(second_started.wait, 0.1), (
                "a second loader started before the cancelled parser released its admission slot"
            )
        finally:
            release_first.set()

        with pytest.raises(asyncio.CancelledError):
            await first_task
        assert first_finished.is_set()
        assert await asyncio.wait_for(second_task, timeout=5) == "second.txt"
