import contextlib
import csv
import json
import os
from collections.abc import AsyncIterator, Iterator
from io import StringIO
from itertools import islice
from pathlib import Path, PurePath, PureWindowsPath
from typing import Any

import orjson
import pandas as pd
from fastapi import UploadFile
from fastapi.encoders import jsonable_encoder

from lfx.custom import Component
from lfx.inputs import SortableListInput
from lfx.inputs.inputs import DataFrameInput
from lfx.io import BoolInput, DropdownInput, SecretStrInput, StrInput
from lfx.log.logger import logger
from lfx.schema import Data, DataFrame, Message
from lfx.services.deps import get_settings_service, get_storage_service, session_scope
from lfx.template.field.base import Output
from lfx.utils.end_user_storage import end_user_folder_segment, record_end_user_folder
from lfx.utils.file_path_security import component_file_access_scopes, enforce_local_file_access
from lfx.utils.validate_cloud import is_astra_cloud_environment


def _get_storage_location_options():
    """Get storage location options, filtering out Local if in Astra cloud environment."""
    all_options = [{"name": "AWS", "icon": "Amazon"}, {"name": "Google Drive", "icon": "google"}]
    if is_astra_cloud_environment():
        return all_options
    return [{"name": "Local", "icon": "hard-drive"}, *all_options]


def _get_default_storage_location() -> list[dict[str, str]]:
    """Return the default storage selection for the component template."""
    return [_get_storage_location_options()[0]]


def _is_default_storage(storage_name: str) -> bool:
    """Check whether a storage type is the default selection."""
    return _get_default_storage_location()[0]["name"] == storage_name


class SaveToFileComponent(Component):
    display_name = "Write File"
    description = "Save content to a file in the specified format and return its path."
    documentation: str = "https://docs.langflow.org/write-file"
    icon = "file-text"
    name = "SaveToFile"

    # File format options for different storage types
    LOCAL_DATA_FORMAT_CHOICES = ["csv", "excel", "json", "markdown"]
    LOCAL_MESSAGE_FORMAT_CHOICES = ["txt", "html", "json", "markdown"]
    AWS_FORMAT_CHOICES = [
        "txt",
        "json",
        "csv",
        "xml",
        "html",
        "md",
        "yaml",
        "log",
        "tsv",
        "jsonl",
        "parquet",
        "xlsx",
        "zip",
    ]
    GDRIVE_FORMAT_CHOICES = ["txt", "html", "json", "csv", "xlsx", "slides", "docs", "jpg", "mp3"]

    inputs = [
        SortableListInput(
            name="storage_location",
            display_name="Storage Location",
            placeholder="Select Location",
            info="Choose where to save the file.",
            options=_get_storage_location_options(),
            real_time_refresh=True,
            limit=1,
            value=_get_default_storage_location(),
            advanced=True,
        ),
        # Common inputs
        DataFrameInput(
            name="input",
            display_name="File Content",
            info=(
                "The content to save. Accepts a DataFrame, Data, or Message object directly. "
                'Can also accept a JSON string (e.g. \'[{"col1": "val1"}]\') which will be '
                "parsed into a DataFrame, or plain text which will be saved as a Message."
            ),
            input_types=["Data", "JSON", "DataFrame", "Table", "Message"],
            required=True,
            tool_mode=True,
        ),
        StrInput(
            name="file_name",
            display_name="File Name",
            info="File name without extension (e.g. 'report'). Extension is added automatically.",
            required=True,
            show=True,
            tool_mode=True,
        ),
        StrInput(
            name="file_format",
            display_name="File Format (Tool)",
            info="Output format: 'csv', 'json', 'txt', 'html', 'excel', 'markdown'. Overrides pre-configured format.",
            required=False,
            show=False,
            tool_mode=True,
        ),
        BoolInput(
            name="append_mode",
            display_name="Append",
            info=(
                "Append to file if it exists (only for Local storage with plain text formats). "
                "Not supported for cloud storage (AWS/Google Drive)."
            ),
            value=False,
            show=_is_default_storage("Local"),
        ),
        # Format inputs (dynamic based on storage location)
        DropdownInput(
            name="local_format",
            display_name="File Format",
            options=list(dict.fromkeys(LOCAL_DATA_FORMAT_CHOICES + LOCAL_MESSAGE_FORMAT_CHOICES)),
            info="Select the file format for local storage.",
            value="json",
            show=_is_default_storage("Local"),
        ),
        DropdownInput(
            name="aws_format",
            display_name="File Format",
            options=AWS_FORMAT_CHOICES,
            info="Select the file format for AWS S3 storage.",
            value="txt",
            show=_is_default_storage("AWS"),
        ),
        DropdownInput(
            name="gdrive_format",
            display_name="File Format",
            options=GDRIVE_FORMAT_CHOICES,
            info="Select the file format for Google Drive storage.",
            value="txt",
            show=_is_default_storage("Google Drive"),
        ),
        # AWS S3 specific inputs
        SecretStrInput(
            name="aws_access_key_id",
            display_name="AWS Access Key ID",
            info="Optional. Falls back to the AWS_ACCESS_KEY_ID environment variable.",
            show=_is_default_storage("AWS"),
            advanced=not _is_default_storage("AWS"),
            required=False,
        ),
        SecretStrInput(
            name="aws_secret_access_key",
            display_name="AWS Secret Key",
            info="Optional. Falls back to the AWS_SECRET_ACCESS_KEY environment variable.",
            show=_is_default_storage("AWS"),
            advanced=not _is_default_storage("AWS"),
            required=False,
        ),
        StrInput(
            name="bucket_name",
            display_name="S3 Bucket Name",
            info="Optional. Falls back to the configured object storage bucket.",
            show=_is_default_storage("AWS"),
            advanced=not _is_default_storage("AWS"),
            required=False,
        ),
        StrInput(
            name="aws_region",
            display_name="AWS Region",
            info="AWS region (e.g., us-east-1, eu-west-1).",
            show=_is_default_storage("AWS"),
            advanced=not _is_default_storage("AWS"),
        ),
        StrInput(
            name="s3_prefix",
            display_name="S3 Prefix",
            info="Prefix for all files in S3.",
            show=_is_default_storage("AWS"),
            advanced=not _is_default_storage("AWS"),
        ),
        # Google Drive specific inputs
        SecretStrInput(
            name="service_account_key",
            display_name="GCP Credentials Secret Key",
            info="Your Google Cloud Platform service account JSON key as a secret string (complete JSON content).",
            show=_is_default_storage("Google Drive"),
            advanced=not _is_default_storage("Google Drive"),
            required=True,
        ),
        StrInput(
            name="folder_id",
            display_name="Google Drive Folder ID",
            info=(
                "The Google Drive folder ID where the file will be uploaded. "
                "The folder must be shared with the service account email."
            ),
            required=True,
            show=_is_default_storage("Google Drive"),
            advanced=not _is_default_storage("Google Drive"),
        ),
    ]

    outputs = [
        Output(
            display_name="File Path",
            name="message",
            method="save_to_file",
            # Tool-facing documentation: ``build_description`` prefers output
            # ``info`` over the component description when this component is
            # exposed as an agent tool, so the argument reference lives here
            # instead of bloating the UI card description.
            info=(
                "Save data to a file. "
                "Arguments: 'input' — the content to save (pass a DataFrame directly, or a JSON string "
                "for tabular data, or plain text for messages); "
                "'file_name' — the name to save as, without extension (e.g. 'report'); "
                "'file_format' — output format: 'csv', 'json', 'txt', 'html', 'excel', 'markdown' (optional). "
                "Returns a confirmation with the file path or URL."
            ),
        )
    ]

    def update_build_config(self, build_config, field_value, field_name=None):
        """Update build configuration to show/hide fields based on storage location selection."""
        # Update options dynamically based on cloud environment
        # This ensures options are refreshed when build_config is updated
        if "storage_location" in build_config:
            updated_options = _get_storage_location_options()
            build_config["storage_location"]["options"] = updated_options

        # When tool_mode is toggled, hide storage-specific format dropdowns
        # (the agent uses the unified file_format input instead)
        if field_name == "tool_mode":
            format_fields = ["local_format", "aws_format", "gdrive_format"]
            for f_name in format_fields:
                if f_name in build_config:
                    build_config[f_name]["show"] = not bool(field_value)
            return build_config

        if field_name != "storage_location":
            return build_config

        # Extract selected storage location
        selected = [location["name"] for location in field_value] if isinstance(field_value, list) else []

        # Hide all dynamic fields first
        dynamic_fields = [
            "file_name",  # Common fields (input is always visible)
            "append_mode",
            "local_format",
            "aws_format",
            "gdrive_format",
            "aws_access_key_id",
            "aws_secret_access_key",
            "bucket_name",
            "aws_region",
            "s3_prefix",
            "service_account_key",
            "folder_id",
        ]

        for f_name in dynamic_fields:
            if f_name in build_config:
                build_config[f_name]["show"] = False

        # Show fields based on selected storage location
        is_tool_mode = build_config.get("tools_metadata", {}).get("show", False)

        if len(selected) == 1:
            location = selected[0]

            # Show file_name when any storage location is selected
            if "file_name" in build_config:
                build_config["file_name"]["show"] = True

            # Show append_mode only for Local storage (not supported for cloud storage)
            if "append_mode" in build_config:
                build_config["append_mode"]["show"] = location == "Local"

            if location == "Local":
                if "local_format" in build_config:
                    build_config["local_format"]["show"] = not is_tool_mode

            elif location == "AWS":
                aws_fields = [
                    "aws_format",
                    "aws_access_key_id",
                    "aws_secret_access_key",
                    "bucket_name",
                    "aws_region",
                    "s3_prefix",
                ]
                for f_name in aws_fields:
                    if f_name in build_config:
                        show = f_name != "aws_format" or not is_tool_mode
                        build_config[f_name]["show"] = show
                        build_config[f_name]["advanced"] = False

            elif location == "Google Drive":
                gdrive_fields = ["gdrive_format", "service_account_key", "folder_id"]
                for f_name in gdrive_fields:
                    if f_name in build_config:
                        show = f_name != "gdrive_format" or not is_tool_mode
                        build_config[f_name]["show"] = show
                        build_config[f_name]["advanced"] = False

        return build_config

    async def save_to_file(self) -> Message:
        """Save the input to a file and upload it, returning a confirmation message."""
        # Validate inputs
        if not self.file_name:
            msg = "File name must be provided."
            raise ValueError(msg)
        if not self._get_input_type():
            msg = "Input type is not set."
            raise ValueError(msg)

        # Get selected storage location
        storage_location = self._get_selected_storage_location()
        if not storage_location:
            msg = "Storage location must be selected."
            raise ValueError(msg)

        # Check if Local storage is disabled in cloud environment
        if storage_location == "Local" and is_astra_cloud_environment():
            msg = "Local storage is not available in cloud environment. Please use AWS or Google Drive."
            raise ValueError(msg)

        # Route to appropriate save method based on storage location
        if storage_location == "Local":
            return await self._save_to_local()
        if storage_location == "AWS":
            return await self._save_to_aws()
        if storage_location == "Google Drive":
            return await self._save_to_google_drive()
        msg = f"Unsupported storage location: {storage_location}"
        raise ValueError(msg)

    def _get_input_type(self) -> str:
        """Determine the input type based on the provided input."""
        # Use exact type checking (type() is) instead of isinstance() to avoid inheritance issues.
        # Since Message inherits from Data, isinstance(message, Data) would return True for Message objects,
        # causing Message inputs to be incorrectly identified as Data type.
        if type(self.input) is DataFrame:
            return "DataFrame"
        if type(self.input) is Message:
            return "Message"
        if type(self.input) is Data:
            return "Data"
        # When invoked by a code agent (e.g. OpenDsStar), the input may be a raw
        # pandas DataFrame rather than Langflow's DataFrame wrapper.
        if isinstance(self.input, pd.DataFrame):
            self.input = DataFrame(self.input)
            return "DataFrame"
        # When invoked as a tool, the agent passes a string. Try to parse it as
        # tabular JSON (list of objects) → DataFrame, otherwise wrap as Message.
        if isinstance(self.input, str):
            self.input = self._coerce_string_input(self.input)
            return self._get_input_type()
        msg = f"Unsupported input type: {type(self.input)}"
        raise ValueError(msg)

    def _coerce_string_input(self, value: str) -> DataFrame | Message:
        """Convert a raw string (from agent tool call) into a DataFrame or Message.

        Tries to parse as JSON first — a list of objects or a single object becomes
        a DataFrame. Anything else is wrapped in a Message.
        """
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                return DataFrame(pd.DataFrame(parsed))
            if isinstance(parsed, dict):
                return DataFrame(pd.DataFrame([parsed]))
        except (json.JSONDecodeError, ValueError):
            pass
        return Message(text=value)

    def _get_default_format(self) -> str:
        """Return the default file format based on input type."""
        if self._get_input_type() == "DataFrame":
            return "csv"
        if self._get_input_type() == "Data":
            return "json"
        if self._get_input_type() == "Message":
            return "json"
        return "json"  # Fallback

    def _adjust_file_path_with_format(self, path: Path, fmt: str) -> Path:
        """Adjust the file path to include the correct extension."""
        file_extension = path.suffix.lower().lstrip(".")
        if fmt == "excel":
            return Path(f"{path}.xlsx").expanduser() if file_extension not in ["xlsx", "xls"] else path
        return Path(f"{path}.{fmt}").expanduser() if file_extension != fmt else path

    def _get_safe_local_file_name(self) -> str:
        """Return a local file basename, rejecting paths before any file access."""
        file_name = str(self.file_name).strip()
        if not file_name:
            msg = "File name must be provided."
            raise ValueError(msg)

        local_path = PurePath(file_name)
        windows_path = PureWindowsPath(file_name)
        path_parts = (*local_path.parts, *windows_path.parts)

        if (
            "\x00" in file_name
            or local_path.is_absolute()
            or windows_path.is_absolute()
            or windows_path.drive
            or len(local_path.parts) != 1
            or len(windows_path.parts) != 1
            or any(part in {"", ".", ".."} for part in path_parts)
        ):
            msg = "Local file name must be a file name only, without paths or parent directory references."
            raise ValueError(msg)

        return file_name

    def _is_plain_text_format(self, fmt: str) -> bool:
        """Check if a file format is plain text (supports appending)."""
        plain_text_formats = ["txt", "json", "markdown", "md", "csv", "xml", "html", "yaml", "log", "tsv", "jsonl"]
        return fmt.lower() in plain_text_formats

    async def _upload_file(self, file_path: Path, *, appended: bool = False) -> Any:
        """Upload the saved file using the upload_user_file service.

        Returns the ``UploadFileResponse`` (with the durable storage ``path`` and
        ``provider``) so the caller can report the real destination and, for
        remote backends, discard the local staging copy.
        """
        from langflow.api.v2.files import upload_user_file
        from langflow.services.database.models.user.crud import get_user_by_id

        record_appended = None
        if appended:
            try:
                from langflow.api.v2.file_replace import record_appended_user_file as record_appended
            except ImportError:  # an older langflow-base: upload a copy as before
                record_appended = None

        # Ensure the file exists
        if not file_path.exists():
            msg = f"File not found: {file_path}"
            raise FileNotFoundError(msg)

        # Upload the file - always use append=False because the local file already contains
        # the correct content (either new or appended locally)
        with file_path.open("rb") as f:
            async with session_scope() as db:
                if not self.user_id:
                    msg = "User ID is required for file saving."
                    raise ValueError(msg)
                current_user = await get_user_by_id(db, self.user_id)
                storage_service = get_storage_service()

                # An append to the file My Files already stores updates that entry
                # instead of adding a numbered copy on every run.
                if record_appended is not None:
                    recorded = await record_appended(file_path, db, current_user, storage_service)
                    if recorded is not None:
                        return recorded

                return await upload_user_file(
                    file=UploadFile(filename=file_path.name, file=f, size=file_path.stat().st_size),
                    session=db,
                    current_user=current_user,
                    storage_service=storage_service,
                    settings_service=get_settings_service(),
                    append=False,
                )

    async def _ensure_append_in_place_allowed(self, file_path: Path) -> None:
        """Refuse an append to a My Files entry the user may not write, before the file changes."""
        try:
            from langflow.api.v2.file_replace import ensure_appended_user_file_writable
        except ImportError:  # an older langflow-base records no entry in place
            return
        from langflow.services.database.models.user.crud import get_user_by_id

        if not self.user_id:
            msg = "User ID is required for file saving."
            raise ValueError(msg)
        async with session_scope() as db:
            current_user = await get_user_by_id(db, self.user_id)
            await ensure_appended_user_file_writable(file_path, db, current_user, get_storage_service())

    def _write_csv(self, frame: pd.DataFrame, path: Path, *, append: bool) -> None:
        """Write CSV rows; an append to a non-empty file follows the file's own header."""
        if append and frame.empty:
            return
        if not append or path.stat().st_size == 0:
            frame.to_csv(path, index=False)
            return
        frame = self._align_to_csv_header(frame, path)
        newline = self._end_last_csv_record(path)
        frame.to_csv(path, index=False, mode="a", header=False, lineterminator=newline)

    @staticmethod
    def _end_last_csv_record(path: Path) -> str:
        """Terminate a last record that has no newline; return the file's own line ending."""
        with path.open("rb") as stream:
            first_line = stream.readline()
            stream.seek(-1, os.SEEK_END)
            ended = stream.read(1) in (b"\n", b"\r")
        newline = "\r\n" if first_line.endswith(b"\r\n") else "\n" if first_line.endswith(b"\n") else os.linesep
        if not ended:
            with path.open("a", encoding="ascii", newline="") as stream:
                stream.write(newline)
        return newline

    @staticmethod
    def _align_to_csv_header(frame: pd.DataFrame, path: Path) -> pd.DataFrame:
        """Reorder columns to the existing header, or refuse before the file is touched."""
        new_header = list(csv.reader(StringIO(frame.iloc[:0].to_csv(index=False))))
        # A header that cannot be decoded or parsed only has to fail the comparison.
        # Later rows may hold any bytes; only undecodable header bytes are refused.
        with path.open(encoding="utf-8-sig", errors="surrogateescape", newline="") as stream:
            try:
                existing_header = list(islice(csv.reader(stream, strict=True), len(new_header)))
            except csv.Error:
                existing_header = []
        if any("\udc80" <= char <= "\udcff" for row in existing_header for field in row for char in field):
            existing_header = []
        if existing_header == new_header:
            return frame
        new_columns = new_header[0]
        existing_columns = existing_header[0] if existing_header else []
        # Only a single header row of distinct names can be matched up by name.
        if (
            len(new_header) != 1
            or len(set(new_columns)) != len(new_columns)
            or sorted(new_columns) != sorted(existing_columns)
        ):
            msg = (
                f"Cannot append to '{path.name}': the columns {new_columns} do not match "
                f"the columns of the existing CSV file {existing_columns}. "
                "Send the same columns, or write to a new file."
            )
            raise ValueError(msg)
        positions = {column: index for index, column in enumerate(new_columns)}
        return frame.iloc[:, [positions[column] for column in existing_columns]]

    def _save_dataframe(self, dataframe: DataFrame, path: Path, fmt: str) -> str:
        """Save a DataFrame to the specified file format."""
        append_mode = getattr(self, "append_mode", False)
        should_append = append_mode and path.exists() and self._is_plain_text_format(fmt)

        if fmt == "csv":
            self._write_csv(dataframe, path, append=should_append)
        elif fmt == "excel":
            dataframe.to_excel(path, index=False, engine="openpyxl")
        elif fmt == "json":
            if should_append:
                # Read and parse existing JSON
                existing_data = []
                try:
                    existing_content = path.read_text(encoding="utf-8").strip()
                    if existing_content:
                        parsed = json.loads(existing_content)
                        # Handle case where existing content is a single object
                        if isinstance(parsed, dict):
                            existing_data = [parsed]
                        elif isinstance(parsed, list):
                            existing_data = parsed
                except (json.JSONDecodeError, FileNotFoundError):
                    # Treat parse errors or missing file as empty array
                    existing_data = []

                # Append new data
                new_records = json.loads(dataframe.to_json(orient="records"))
                existing_data.extend(new_records)

                # Write back as a single JSON array
                path.write_text(json.dumps(existing_data, indent=2), encoding="utf-8")
            else:
                dataframe.to_json(path, orient="records", indent=2)
        elif fmt == "markdown":
            content = dataframe.to_markdown(index=False)
            if should_append:
                path.write_text(path.read_text(encoding="utf-8") + "\n\n" + content, encoding="utf-8")
            else:
                path.write_text(content, encoding="utf-8")
        else:
            msg = f"Unsupported DataFrame format: {fmt}"
            raise ValueError(msg)
        action = "appended to" if should_append else "saved successfully as"
        return f"DataFrame {action} '{path}'"

    def _save_data(self, data: Data, path: Path, fmt: str) -> str:
        """Save a Data object to the specified file format."""
        append_mode = getattr(self, "append_mode", False)
        should_append = append_mode and path.exists() and self._is_plain_text_format(fmt)

        if fmt == "csv":
            self._write_csv(pd.DataFrame(data.data), path, append=should_append)
        elif fmt == "excel":
            pd.DataFrame(data.data).to_excel(path, index=False, engine="openpyxl")
        elif fmt == "json":
            new_data = jsonable_encoder(data.data)
            if should_append:
                # Read and parse existing JSON
                existing_data = []
                try:
                    existing_content = path.read_text(encoding="utf-8").strip()
                    if existing_content:
                        parsed = json.loads(existing_content)
                        # Handle case where existing content is a single object
                        if isinstance(parsed, dict):
                            existing_data = [parsed]
                        elif isinstance(parsed, list):
                            existing_data = parsed
                except (json.JSONDecodeError, FileNotFoundError):
                    # Treat parse errors or missing file as empty array
                    existing_data = []

                # Append new data
                if isinstance(new_data, list):
                    existing_data.extend(new_data)
                else:
                    existing_data.append(new_data)

                # Write back as a single JSON array
                path.write_text(json.dumps(existing_data, indent=2), encoding="utf-8")
            else:
                content = orjson.dumps(new_data, option=orjson.OPT_INDENT_2).decode("utf-8")
                path.write_text(content, encoding="utf-8")
        elif fmt == "markdown":
            content = pd.DataFrame(data.data).to_markdown(index=False)
            if should_append:
                path.write_text(path.read_text(encoding="utf-8") + "\n\n" + content, encoding="utf-8")
            else:
                path.write_text(content, encoding="utf-8")
        else:
            msg = f"Unsupported Data format: {fmt}"
            raise ValueError(msg)
        action = "appended to" if should_append else "saved successfully as"
        return f"Data {action} '{path}'"

    async def _save_message(self, message: Message, path: Path, fmt: str) -> str:
        """Save a Message to the specified file format, handling async iterators."""
        content = ""
        stream = message.text_stream if hasattr(message, "text_stream") else None
        if stream is not None and isinstance(stream, AsyncIterator):
            async for item in stream:
                content += str(item) + " "
            content = content.strip()
        elif stream is not None and isinstance(stream, Iterator):
            content = " ".join(str(item) for item in stream)
        else:
            content = str(message.text)

        append_mode = getattr(self, "append_mode", False)
        should_append = append_mode and path.exists() and self._is_plain_text_format(fmt)

        if fmt in ("txt", "html"):
            if should_append:
                path.write_text(path.read_text(encoding="utf-8") + "\n" + content, encoding="utf-8")
            else:
                path.write_text(content, encoding="utf-8")
        elif fmt == "json":
            new_message = {"message": content}
            if should_append:
                # Read and parse existing JSON
                existing_data = []
                try:
                    existing_content = path.read_text(encoding="utf-8").strip()
                    if existing_content:
                        parsed = json.loads(existing_content)
                        # Handle case where existing content is a single object
                        if isinstance(parsed, dict):
                            existing_data = [parsed]
                        elif isinstance(parsed, list):
                            existing_data = parsed
                except (json.JSONDecodeError, FileNotFoundError):
                    # Treat parse errors or missing file as empty array
                    existing_data = []

                # Append new message
                existing_data.append(new_message)

                # Write back as a single JSON array
                path.write_text(json.dumps(existing_data, indent=2), encoding="utf-8")
            else:
                path.write_text(json.dumps(new_message, indent=2), encoding="utf-8")
        elif fmt == "markdown":
            md_content = f"**Message:**\n\n{content}"
            if should_append:
                path.write_text(path.read_text(encoding="utf-8") + "\n\n" + md_content, encoding="utf-8")
            else:
                path.write_text(md_content, encoding="utf-8")
        else:
            msg = f"Unsupported Message format: {fmt}"
            raise ValueError(msg)
        action = "appended to" if should_append else "saved successfully as"
        return f"Message {action} '{path}'"

    def _get_selected_storage_location(self) -> str:
        """Get the selected storage location from the SortableListInput."""
        if hasattr(self, "storage_location") and self.storage_location:
            if isinstance(self.storage_location, list) and len(self.storage_location) > 0:
                return self.storage_location[0].get("name", "")
            if isinstance(self.storage_location, dict):
                return self.storage_location.get("name", "")
        return ""

    def _get_file_format_for_location(self, location: str) -> str:
        """Get the appropriate file format based on storage location.

        If the agent set file_format via tool mode, that takes priority.
        """
        agent_format = getattr(self, "file_format", None)
        if agent_format:
            return agent_format
        if location == "Local":
            return getattr(self, "local_format", None) or self._get_default_format()
        if location == "AWS":
            return getattr(self, "aws_format", "txt")
        if location == "Google Drive":
            return getattr(self, "gdrive_format", "txt")
        return self._get_default_format()

    def _serving_end_user_segment(self) -> str | None:
        """Filesystem-safe end-user id to namespace saved files under, or ``None``.

        On the serving plane an identified end user owns the files they write during their
        session, so their id (``graph.end_user_id``) namespaces the save destination instead
        of the shared service account. Encode the complete identity so distinct ids never
        share a folder, including on case-insensitive filesystems. ``None`` off / editor / anonymous, so
        the destination falls back to the SID scope exactly as before (strict BC).
        """
        end_user = self._serving_end_user_id()
        if not end_user:
            return None
        return end_user_folder_segment(end_user)

    def _serving_end_user_id(self) -> str:
        graph = getattr(getattr(self, "_vertex", None), "graph", None)
        end_user = getattr(graph, "end_user_id", None)
        return str(end_user) if end_user else ""

    async def _save_to_local(self) -> Message:
        """Save file to local storage (original functionality)."""
        file_format = self._get_file_format_for_location("Local")

        # Validate file format based on input type
        allowed_formats = (
            self.LOCAL_MESSAGE_FORMAT_CHOICES if self._get_input_type() == "Message" else self.LOCAL_DATA_FORMAT_CHOICES
        )
        if file_format not in allowed_formats:
            msg = f"Invalid file format '{file_format}' for {self._get_input_type()}. Allowed: {allowed_formats}"
            raise ValueError(msg)

        # Prepare file path. file_name is tenant-controlled and this writes to local disk.
        settings = get_settings_service().settings
        scope_ids = component_file_access_scopes(self)
        # Serving plane: an identified end user owns their files, so their encoded id
        # becomes the namespace folder AND an allowed access scope for enforce_local_file_access.
        # None off / editor / anonymous -> scope_ids unchanged -> SID namespace as before (BC).
        end_user_segment = self._serving_end_user_segment()
        if end_user_segment:
            scope_ids = (end_user_segment, *scope_ids)
        file_path = Path(self._get_safe_local_file_name()).expanduser()
        in_end_user_folder = False
        if settings.restrict_local_file_access and not file_path.is_absolute():
            # New files belong to the authenticated user's storage namespace. If no
            # user/flow scope exists, ``enforce_local_file_access`` below fails closed.
            scope_root = Path(scope_ids[0]) if scope_ids else Path()
            file_path = Path(settings.config_dir) / scope_root / file_path
            in_end_user_folder = end_user_segment is not None
        file_path = self._adjust_file_path_with_format(file_path, file_format)
        file_path = enforce_local_file_access(file_path, scope_ids=scope_ids)
        if in_end_user_folder:
            # Erasure deletes this folder only for the end users recorded as its owners.
            record_end_user_folder(
                Path(settings.config_dir), end_user_segment, self._serving_end_user_id(), exclusive=True
            )
        if not file_path.parent.exists():
            file_path.parent.mkdir(parents=True, exist_ok=True)

        appends_in_place = (
            getattr(self, "append_mode", False) and file_path.exists() and self._is_plain_text_format(file_format)
        )
        if appends_in_place:
            await self._ensure_append_in_place_allowed(file_path)

        # Save the input to file based on type
        if self._get_input_type() == "DataFrame":
            confirmation = self._save_dataframe(self.input, file_path, file_format)
        elif self._get_input_type() == "Data":
            confirmation = self._save_data(self.input, file_path, file_format)
        elif self._get_input_type() == "Message":
            confirmation = await self._save_message(self.input, file_path, file_format)
        else:
            msg = f"Unsupported input type: {self._get_input_type()}"
            raise ValueError(msg)

        # Upload the saved file into the configured storage backend.
        upload_result = await self._upload_file(file_path, appended=appends_in_place)

        # When the backend is remote (e.g. S3) the local file was only a
        # serialization staging area — the durable copy now lives in the storage
        # service. Delete the staging file (matching AWS-mode cleanup) and report
        # the storage destination instead of the misleading local path.
        # Why: on disposable executor pods the local copy is both redundant and
        # unreachable by other pods, so leaving it behind leaks a file and makes
        # the returned path point somewhere that does not durably exist. For local
        # storage the staged file IS the durable artifact, so it is kept as-is.
        #
        # Exception: append_mode accumulates content by reading the persisted local
        # file across calls (should_append hinges on path.exists()). Deleting it
        # would make the next append silently fall back to overwrite and lose the
        # accumulated content — so the staging file is preserved when appending.
        settings = get_settings_service().settings
        if settings.storage_type != "local":
            if not getattr(self, "append_mode", False):
                with contextlib.suppress(OSError):
                    file_path.unlink()
            destination = upload_result.path if upload_result is not None else file_path.name
            provider = (
                upload_result.provider
                if upload_result is not None and upload_result.provider
                else settings.storage_type
            ).upper()
            action = (
                "appended to"
                if getattr(self, "append_mode", False) and self._is_plain_text_format(file_format)
                else "saved successfully as"
            )
            return Message(text=f"{self._get_input_type()} {action} '{destination}' in {provider} storage")

        # Local storage: the staged file is the durable artifact — keep it and
        # report its on-disk path.
        final_path = Path.cwd() / file_path if not file_path.is_absolute() else file_path
        return Message(text=f"{confirmation} at {final_path}")

    @staticmethod
    def _delete_temp_file(temp_file_path: str | None) -> None:
        """Delete the local copy of an upload, without hiding the result of the upload if that fails."""
        if temp_file_path is None:
            return
        try:
            Path(temp_file_path).unlink(missing_ok=True)
        except OSError as e:
            logger.warning("Could not delete the temporary file %s: %s", temp_file_path, e)

    async def _save_to_aws(self) -> Message:
        """Save file to AWS S3 using S3 functionality."""
        import os

        import boto3

        # Get AWS credentials from component inputs or fall back to environment variables
        aws_access_key_id = getattr(self, "aws_access_key_id", None)
        if aws_access_key_id and hasattr(aws_access_key_id, "get_secret_value"):
            aws_access_key_id = aws_access_key_id.get_secret_value()
        access_key_from_environment = not aws_access_key_id
        if access_key_from_environment:
            aws_access_key_id = os.getenv("AWS_ACCESS_KEY_ID")

        aws_secret_access_key = getattr(self, "aws_secret_access_key", None)
        if aws_secret_access_key and hasattr(aws_secret_access_key, "get_secret_value"):
            aws_secret_access_key = aws_secret_access_key.get_secret_value()
        secret_key_from_environment = not aws_secret_access_key
        if secret_key_from_environment:
            aws_secret_access_key = os.getenv("AWS_SECRET_ACCESS_KEY")

        bucket_name = getattr(self, "bucket_name", None)
        if not bucket_name:
            # Try to get from storage service settings
            settings = get_settings_service().settings
            bucket_name = settings.object_storage_bucket_name

        # Validate AWS credentials
        if not aws_access_key_id:
            msg = (
                "AWS Access Key ID is required for S3 storage. Provide it as a component input "
                "or set AWS_ACCESS_KEY_ID environment variable."
            )
            raise ValueError(msg)
        if not aws_secret_access_key:
            msg = (
                "AWS Secret Key is required for S3 storage. Provide it as a component input "
                "or set AWS_SECRET_ACCESS_KEY environment variable."
            )
            raise ValueError(msg)
        if not bucket_name:
            msg = (
                "S3 Bucket Name is required for S3 storage. Provide it as a component input "
                "or set LANGFLOW_OBJECT_STORAGE_BUCKET_NAME environment variable."
            )
            raise ValueError(msg)

        # Create S3 client from the resolved component or fallback values
        client_config: dict[str, Any] = {
            "aws_access_key_id": str(aws_access_key_id),
            "aws_secret_access_key": str(aws_secret_access_key),
        }
        if access_key_from_environment and secret_key_from_environment:
            aws_session_token = os.getenv("AWS_SESSION_TOKEN")
            if aws_session_token:
                client_config["aws_session_token"] = aws_session_token

        # Get region from component input, environment variable, or settings
        aws_region = getattr(self, "aws_region", None)
        if not aws_region:
            aws_region = os.getenv("AWS_DEFAULT_REGION") or os.getenv("AWS_REGION")
        if aws_region:
            client_config["region_name"] = str(aws_region)

        s3_client = boto3.client("s3", **client_config)

        # Extract content
        content = self._extract_content_for_upload()
        file_format = self._get_file_format_for_location("AWS")

        # Generate file path. Namespace by user_id so concurrent multi-user runs
        # writing the same file_name don't overwrite each other — mirrors how the
        # platform storage service isolates files under "{user_id}/". Layout:
        #   {s3_prefix}/{user_id}/{file_name}.{ext}
        file_name = f"{self.file_name}.{file_format}"
        path_segments = []
        if hasattr(self, "s3_prefix") and self.s3_prefix:
            path_segments.append(self.s3_prefix.rstrip("/"))
        # Serving plane: an identified end user owns their files (encoded id); else the SID.
        user_id = self._serving_end_user_segment() or self.user_id
        if user_id and str(user_id) != "None":
            path_segments.append(str(user_id))
        path_segments.append(file_name)
        file_path = "/".join(path_segments)

        # Create temporary file
        import tempfile

        temp_file_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=f".{file_format}", delete=False
            ) as temp_file:
                temp_file_path = temp_file.name
                temp_file.write(content)

            # Upload to S3
            s3_client.upload_file(temp_file_path, bucket_name, file_path)
            s3_url = f"s3://{bucket_name}/{file_path}"
            return Message(text=f"File successfully uploaded to {s3_url}")
        finally:
            # Clean up temp file, also when writing it failed
            self._delete_temp_file(temp_file_path)

    async def _save_to_google_drive(self) -> Message:
        """Save file to Google Drive using Google Drive functionality."""
        import tempfile

        from googleapiclient.http import MediaFileUpload

        from lfx.base.data.cloud_storage_utils import create_google_drive_service

        # Validate Google Drive credentials
        if not getattr(self, "service_account_key", None):
            msg = "GCP Credentials Secret Key is required for Google Drive storage"
            raise ValueError(msg)
        if not getattr(self, "folder_id", None):
            msg = "Google Drive Folder ID is required for Google Drive storage"
            raise ValueError(msg)

        # Create Google Drive service with full drive scope (needed for folder operations)
        drive_service, credentials = create_google_drive_service(
            self.service_account_key, scopes=["https://www.googleapis.com/auth/drive"], return_credentials=True
        )

        # Extract content and format
        content = self._extract_content_for_upload()
        file_format = self._get_file_format_for_location("Google Drive")

        # Handle special Google Drive formats
        if file_format in ["slides", "docs"]:
            return await self._save_to_google_apps(drive_service, credentials, content, file_format)

        # Create temporary file
        file_path = f"{self.file_name}.{file_format}"
        temp_file_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                suffix=f".{file_format}",
                delete=False,
            ) as temp_file:
                temp_file_path = temp_file.name
                temp_file.write(content)

            # Upload to Google Drive
            # Note: We skip explicit folder verification since it requires broader permissions.
            # If the folder doesn't exist or isn't accessible, the create() call will fail with a clear error.
            file_metadata = {"name": file_path, "parents": [self.folder_id]}
            media = MediaFileUpload(temp_file_path, resumable=True)

            try:
                uploaded_file = (
                    drive_service.files().create(body=file_metadata, media_body=media, fields="id").execute()
                )
            except Exception as e:
                msg = (
                    f"Unable to upload file to Google Drive folder '{self.folder_id}'. "
                    f"Error: {e!s}. "
                    "Please ensure: 1) The folder ID is correct, 2) The folder exists, "
                    "3) The service account has been granted access to this folder."
                )
                raise ValueError(msg) from e

            file_id = uploaded_file.get("id")
            file_url = f"https://drive.google.com/file/d/{file_id}/view"
            return Message(text=f"File successfully uploaded to Google Drive: {file_url}")
        finally:
            # Clean up temp file, also when writing it failed
            self._delete_temp_file(temp_file_path)

    async def _save_to_google_apps(self, drive_service, credentials, content: str, app_type: str) -> Message:
        """Save content to Google Apps (Slides or Docs)."""
        import time

        if app_type == "slides":
            from googleapiclient.discovery import build

            slides_service = build("slides", "v1", credentials=credentials)

            file_metadata = {
                "name": self.file_name,
                "mimeType": "application/vnd.google-apps.presentation",
                "parents": [self.folder_id],
            }

            created_file = drive_service.files().create(body=file_metadata, fields="id").execute()
            presentation_id = created_file["id"]

            time.sleep(2)  # Wait for file to be available  # noqa: ASYNC251

            presentation = slides_service.presentations().get(presentationId=presentation_id).execute()
            slide_id = presentation["slides"][0]["objectId"]

            # Add content to slide
            requests = [
                {
                    "createShape": {
                        "objectId": "TextBox_01",
                        "shapeType": "TEXT_BOX",
                        "elementProperties": {
                            "pageObjectId": slide_id,
                            "size": {
                                "height": {"magnitude": 3000000, "unit": "EMU"},
                                "width": {"magnitude": 6000000, "unit": "EMU"},
                            },
                            "transform": {
                                "scaleX": 1,
                                "scaleY": 1,
                                "translateX": 1000000,
                                "translateY": 1000000,
                                "unit": "EMU",
                            },
                        },
                    }
                },
                {"insertText": {"objectId": "TextBox_01", "insertionIndex": 0, "text": content}},
            ]

            slides_service.presentations().batchUpdate(
                presentationId=presentation_id, body={"requests": requests}
            ).execute()
            file_url = f"https://docs.google.com/presentation/d/{presentation_id}/edit"

        elif app_type == "docs":
            from googleapiclient.discovery import build

            docs_service = build("docs", "v1", credentials=credentials)

            file_metadata = {
                "name": self.file_name,
                "mimeType": "application/vnd.google-apps.document",
                "parents": [self.folder_id],
            }

            created_file = drive_service.files().create(body=file_metadata, fields="id").execute()
            document_id = created_file["id"]

            time.sleep(2)  # Wait for file to be available  # noqa: ASYNC251

            # Add content to document
            requests = [{"insertText": {"location": {"index": 1}, "text": content}}]
            docs_service.documents().batchUpdate(documentId=document_id, body={"requests": requests}).execute()
            file_url = f"https://docs.google.com/document/d/{document_id}/edit"

        return Message(text=f"File successfully created in Google {app_type.title()}: {file_url}")

    def _extract_content_for_upload(self) -> str:
        """Extract content from input for upload to cloud services."""
        if self._get_input_type() == "DataFrame":
            return self.input.to_csv(index=False)
        if self._get_input_type() == "Data":
            if hasattr(self.input, "data") and self.input.data:
                if isinstance(self.input.data, dict):
                    import json

                    return json.dumps(self.input.data, indent=2, ensure_ascii=False)
                return str(self.input.data)
            return str(self.input)
        if self._get_input_type() == "Message":
            return str(self.input.text) if self.input.text else str(self.input)
        return str(self.input)
