from string import Formatter

import pandas as pd

from lfx.custom.custom_component.component import Component
from lfx.helpers.data import safe_convert
from lfx.inputs.inputs import BoolInput, HandleInput, MessageTextInput, MultilineInput, TabInput
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame, restore_missing_strings
from lfx.schema.message import Message
from lfx.template.field.base import Output


class _ParserFormatter(Formatter):
    def get_field(self, field_name, args, kwargs):
        # This hook also runs for replacement fields nested inside a format specifier.
        if "." in field_name or "[" in field_name:
            msg = (
                "Parser templates only support top-level field names. "
                f"To replace {{{field_name}}}, extract the value into its own field before the Parser, "
                "for example with a Data Operations component."
            )
            raise ValueError(msg)
        return super().get_field(field_name, args, kwargs)


class _DefaultDict(dict):
    def __init__(self, data_item: Data):
        super().__init__(data_item.data)
        self.default_value = data_item.default_value

    def __missing__(self, key):
        return self.default_value if self.default_value is not None else ""


class ParserComponent(Component):
    display_name = "Parser"
    description = "Extracts text using a template."
    documentation: str = "https://docs.langflow.org/parser"
    icon = "braces"

    inputs = [
        HandleInput(
            name="input_data",
            display_name="JSON or Table",
            input_types=["DataFrame", "Table", "Data", "JSON"],
            info="Accepts a DataFrame, a Data object, or a list of Data objects.",
            required=True,
        ),
        TabInput(
            name="mode",
            display_name="Mode",
            options=["Parser", "Stringify"],
            value="Parser",
            info="Convert into raw string instead of using a template.",
            real_time_refresh=True,
        ),
        MultilineInput(
            name="pattern",
            display_name="Template",
            info=(
                "Use top-level JSON keys or Table column names in curly braces. "
                "For example: `Name: {Name}, Age: {Age}, Country: {Country}`"
            ),
            value="Text: {text}",  # Example default
            dynamic=True,
            show=True,
            required=True,
        ),
        MessageTextInput(
            name="sep",
            display_name="Separator",
            advanced=True,
            value="\n",
            info="String used to separate rows/items.",
        ),
    ]

    outputs = [
        Output(
            display_name="Parsed Text",
            name="parsed_text",
            info="Formatted text output.",
            method="parse_combined_text",
        ),
    ]

    def update_build_config(self, build_config, field_value, field_name=None):
        """Dynamically hide/show `template` and enforce requirement based on `stringify`."""
        if field_name == "mode":
            build_config["pattern"]["show"] = self.mode == "Parser"
            build_config["pattern"]["required"] = self.mode == "Parser"
            if field_value:
                clean_data = BoolInput(
                    name="clean_data",
                    display_name="Clean Data",
                    info=(
                        "Enable to clean the data by removing empty rows and lines "
                        "in each cell of the DataFrame/ Data object."
                    ),
                    value=True,
                    advanced=True,
                    required=False,
                )
                build_config["clean_data"] = clean_data.to_dict()
            else:
                build_config.pop("clean_data", None)

        return build_config

    def _clean_args(self) -> tuple[DataFrame | None, Data | list[Data] | None]:
        """Prepare arguments based on input type."""
        input_data = self.input_data

        match input_data:
            case list() if all(isinstance(item, Data) for item in input_data):
                return None, input_data
            case DataFrame():
                return input_data, None
            case Data():
                return None, input_data
            case dict() if "data" in input_data:
                try:
                    if "columns" in input_data:  # Likely a DataFrame
                        return DataFrame.from_dict(input_data), None
                    # Likely a Data object
                    return None, Data(**input_data)
                except (TypeError, ValueError, KeyError) as e:
                    msg = f"Invalid structured input provided: {e!s}"
                    raise ValueError(msg) from e
            case _:
                msg = f"Unsupported input type: {type(input_data)}. Expected DataFrame, Data, or list[Data]."
                raise ValueError(msg)

    def parse_combined_text(self) -> Message:
        """Parse all rows/items into a single text or convert input to string if `stringify` is enabled."""
        # Early return for stringify option
        if self.mode == "Stringify":
            return self.convert_to_string()

        df, data = self._clean_args()

        formatter = _ParserFormatter()
        lines = []
        if df is not None:
            legacy_rows = None
            df = restore_missing_strings(df)
            # Preserve column types and keep zero-column rows by iterating with the index.
            for position, row in enumerate(df.itertuples(name=None)):
                values = dict(zip(df.columns, row[1:], strict=True))
                if any(value is pd.NA for value in values.values()):
                    # Match iterrows' coercion for pd.NA without inferring a Series dtype on other rows.
                    if legacy_rows is None:
                        legacy_rows = df.to_numpy()
                    legacy_values = pd.Series(
                        legacy_rows[position], index=df.columns, dtype=legacy_rows.dtype
                    ).to_dict()
                    values = {key: legacy_values[key] if value is pd.NA else value for key, value in values.items()}
                lines.append(formatter.vformat(self.pattern, (), values))
        elif data is not None:
            data_items = data if isinstance(data, list) else [data]
            lines = [formatter.vformat(self.pattern, (), _DefaultDict(data_item)) for data_item in data_items]

        combined_text = self.sep.join(lines)
        self.status = combined_text
        return Message(text=combined_text)

    def convert_to_string(self) -> Message:
        """Convert input data to string with proper error handling."""
        clean_data = getattr(self, "clean_data", False)
        if isinstance(self.input_data, list):
            result = "\n".join(safe_convert(item, clean_data=clean_data) for item in self.input_data)
        else:
            result = safe_convert(self.input_data, clean_data=clean_data)
        self.log(f"Converted to string with length: {len(result)}")

        message = Message(text=result)
        self.status = message
        return message
