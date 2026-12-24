import json
from pathlib import Path

from json_repair import repair_json

from lfx.base.data.storage_utils import read_file_text
from lfx.custom.custom_component.component import Component
from lfx.io import FileInput, MessageTextInput, MultilineInput, Output
from lfx.schema.data import Data
from lfx.utils.async_helpers import run_until_complete
from lfx.utils.file_path_security import component_file_access_scopes, enforce_local_file_access


def _value_to_data(value: object) -> Data:
    """Wrap one parsed JSON value as Data: objects keep their keys, any other value becomes text."""
    if isinstance(value, dict):
        return Data(data=value)
    return Data(data={"text": str(value)})


class JSONToDataComponent(Component):
    display_name = "Load JSON"
    description = (
        "Convert a JSON file, JSON from a file path, or a JSON string to a Data object or a list of Data objects"
    )
    icon = "braces"
    name = "JSONtoData"
    legacy = True
    replacement = ["files_and_knowledge.File"]

    inputs = [
        FileInput(
            name="json_file",
            display_name="JSON File",
            file_types=["json"],
            info="Upload a JSON file to convert to a Data object or list of Data objects",
        ),
        MessageTextInput(
            name="json_path",
            display_name="JSON File Path",
            info="Provide the path to the JSON file as pure text",
        ),
        MultilineInput(
            name="json_string",
            display_name="JSON String",
            info="Enter a valid JSON string (object or array) to convert to a Data object or list of Data objects",
        ),
    ]

    outputs = [
        Output(name="data", display_name="JSON", method="convert_json_to_data"),
    ]

    def convert_json_to_data(self) -> Data | list[Data]:
        if sum(bool(field) for field in [self.json_file, self.json_path, self.json_string]) != 1:
            msg = "Please provide exactly one of: JSON file, file path, or JSON string."
            self.status = msg
            raise ValueError(msg)

        json_data = None

        try:
            if self.json_file:
                # FileInput always provides a local file path
                file_path = self.json_file
                if not file_path.lower().endswith(".json"):
                    self.status = "The provided file must be a JSON file."
                else:
                    # Resolve to absolute path and read from local filesystem
                    # (confined to the storage dir in restricted multi-tenant mode).
                    resolved_path = enforce_local_file_access(
                        self.resolve_path(file_path), scope_ids=component_file_access_scopes(self)
                    )
                    json_data = Path(resolved_path).read_text(encoding="utf-8")

            elif self.json_path:
                # User-provided text path - could be local or S3 key
                file_path = self.json_path
                if not file_path.lower().endswith(".json"):
                    self.status = "The provided path must be to a JSON file."
                else:

                    def _resolve_local_path(p: str) -> str:
                        # Confine the resolved path to the storage dir in restricted mode.
                        return str(
                            enforce_local_file_access(
                                self.resolve_path(p), scope_ids=component_file_access_scopes(self)
                            )
                        )

                    json_data = run_until_complete(
                        read_file_text(file_path, encoding="utf-8", resolve_path=_resolve_local_path)
                    )

            else:
                json_data = self.json_string

            if json_data:
                # Try to parse the JSON string
                try:
                    parsed_data = json.loads(json_data)
                except json.JSONDecodeError:
                    # If JSON parsing fails, try to repair the JSON string
                    repaired_json_string = repair_json(json_data)
                    parsed_data = json.loads(repaired_json_string)

                if isinstance(parsed_data, list):
                    result = [_value_to_data(item) for item in parsed_data]
                else:
                    result = _value_to_data(parsed_data)
                self.status = result
                return result

        except (json.JSONDecodeError, SyntaxError, ValueError) as e:
            error_message = f"Invalid JSON or Python literal: {e}"
            self.status = error_message
            raise ValueError(error_message) from e

        except Exception as e:
            error_message = f"An error occurred: {e}"
            self.status = error_message
            raise ValueError(error_message) from e

        # An error occurred
        raise ValueError(self.status)
