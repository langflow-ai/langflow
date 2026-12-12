import re

import pandas as pd
import pytest
from lfx.components.processing.converter import TypeConverterComponent
from lfx.components.processing.parser import ParserComponent
from lfx.schema import Data, DataFrame
from lfx.schema.message import Message

from tests.base import ComponentTestBaseWithoutClient


class TestParserComponent(ComponentTestBaseWithoutClient):
    @pytest.fixture
    def component_class(self):
        """Return the component class to test."""
        return ParserComponent

    @pytest.fixture
    def default_kwargs(self):
        """Return the default kwargs for the component."""
        return {
            "input_data": DataFrame({"Name": ["John"], "Age": [30], "Country": ["USA"]}),
            "pattern": "Name: {Name}, Age: {Age}, Country: {Country}",
            "sep": "\n",
            "stringify": False,
            "clean_data": False,
        }

    @pytest.fixture
    def file_names_mapping(self):
        """Return an empty list since this component doesn't have version-specific files."""
        return []

    def test_parse_dataframe(self, component_class, default_kwargs):
        # Arrange
        component = component_class(**default_kwargs)

        # Act
        result = component.parse_combined_text()

        # Assert
        assert isinstance(result, Message)
        assert result.text == "Name: John, Age: 30, Country: USA"

    @pytest.mark.parametrize("id_template", ["{doc id}", "{doc id:d}"])
    def test_parse_dataframe_preserves_numeric_types(self, component_class, id_template):
        data = {"doc id": [2**53, 2**53 + 1], "_score": [0.5, 0.25]}
        dataframe = DataFrame(data, index=[10, 20])
        component = component_class(
            input_data=dataframe,
            pattern=id_template + ": {_score:.2f}",
            sep=" | ",
        )

        result = component.parse_combined_text()

        assert result.text == "9007199254740992: 0.50 | 9007199254740993: 0.25"
        assert component.status == result.text
        assert dataframe.to_dict(orient="list") == data

    def test_parse_dataframe_without_columns(self, component_class):
        component = component_class(input_data=DataFrame(index=[10, 20]), pattern="row", sep=" | ")

        assert component.parse_combined_text().text == "row | row"

    @pytest.mark.parametrize("dtype", ["Int64", "Float64", "boolean", "string"])
    def test_parse_dataframe_nullable_value(self, component_class, dtype):
        """Pair with the numeric-only test to preserve both sides of legacy row coercion."""
        dataframe = DataFrame({"value": pd.Series([pd.NA], dtype=dtype), "label": ["row"]})
        component = component_class(input_data=dataframe, pattern="{value} {label}")

        assert component.parse_combined_text().text == "None row"

    @pytest.mark.parametrize("dtype", ["Int64", "Float64"])
    @pytest.mark.parametrize("pattern", ["{value}", "{value:.2f}"])
    def test_parse_dataframe_numeric_nullable_value(self, component_class, dtype, pattern):
        """Pair with the mixed-row test to retain legacy numeric nan rendering for this patch."""
        dataframe = DataFrame({"value": pd.Series([pd.NA], dtype=dtype)})
        component = component_class(input_data=dataframe, pattern=pattern)

        assert component.parse_combined_text().text == "nan"

    def test_parse_dataframe_missing_value_preserves_large_integer(self, component_class):
        dataframe = DataFrame(
            {"doc id": [2**53 + 1, 2**53 + 3], "score": pd.Series([pd.NA, 0.25], dtype="Float64")},
        )
        component = component_class(input_data=dataframe, pattern="{doc id:d} {score}", sep=" | ")

        assert component.parse_combined_text().text == "9007199254740993 None | 9007199254740995 0.25"

    @pytest.mark.parametrize(("value", "expected"), [(None, "None"), (float("nan"), "nan"), (pd.NaT, "NaT")])
    def test_parse_dataframe_preserves_other_missing_values(self, component_class, value, expected):
        dataframe = DataFrame({"value": pd.Series([value], dtype="object")})
        component = component_class(input_data=dataframe, pattern="{value}")

        assert component.parse_combined_text().text == expected

    def test_parse_data_object(self, component_class):
        # Arrange
        data = Data(text="Hello World")
        kwargs = {
            "input_data": data,
            "pattern": "text: {text}",
            "sep": "\n",
            "stringify": False,
        }
        component = component_class(**kwargs)

        # Act
        result = component.parse_combined_text()

        # Assert
        assert isinstance(result, Message)
        assert result.text == "text: Hello World"

    def test_parse_data_list(self, component_class):
        data = [
            Data(data={"name": "John", "age": 30}),
            Data(data={"name": "Jane", "age": 25}),
        ]
        component = component_class(
            input_data=data,
            pattern="{name} is {age} years old",
            sep=" | ",
            mode="Parser",
        )

        result = component.parse_combined_text()

        assert isinstance(result, Message)
        assert result.text == "John is 30 years old | Jane is 25 years old"

    def test_parse_data_list_uses_each_item_default_value(self, component_class):
        data = [
            Data(data={"name": "John"}, default_value="unknown"),
            Data(data={"name": "Jane"}, default_value="not provided"),
        ]
        component = component_class(
            input_data=data,
            pattern="{name}: {role}",
            sep="\n",
            mode="Parser",
        )

        result = component.parse_combined_text()

        assert isinstance(result, Message)
        assert result.text == "John: unknown\nJane: not provided"

    def test_stringify_dataframe(self, component_class):
        # Arrange
        data_frame = DataFrame({"Name": ["John", "Jane"], "Age": [30, 25]})
        kwargs = {
            "input_data": data_frame,
            "mode": "Stringify",
            "clean_data": False,
        }
        component = component_class(**kwargs)

        # Act
        result = component.parse_combined_text()

        # Assert
        assert isinstance(result, Message)
        assert "| Name   |   Age |" in result.text
        assert "| John   |    30 |" in result.text
        assert "| Jane   |    25 |" in result.text

    def test_stringify_table_from_json_preserves_integer_ids(self, component_class):
        converter = TypeConverterComponent(
            input_data=Message(text='[{"id": 1234567, "score": 0.5}, {"id": 1234568, "score": 0.25}]'),
            output_type="Table",
            auto_parse=True,
        )
        component = component_class(input_data=converter.convert_to_dataframe(), mode="Stringify")

        result = component.parse_combined_text()

        rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in result.text.splitlines()[2:]]
        assert rows == [["1234567", "0.5"], ["1234568", "0.25"]]

    def test_stringify_data_object(self, component_class):
        # Arrange
        data = Data(text="Hello\nWorld\nMultiline\nText")
        kwargs = {
            "input_data": data,
            "stringify": True,
            "clean_data": True,
        }
        component = component_class(**kwargs)

        # Act
        result = component.parse_combined_text()

        # Assert
        assert isinstance(result, Message)
        assert "Hello" in result.text
        assert "World" in result.text
        assert "Multiline" in result.text
        assert "Text" in result.text

    def test_stringify_message_object(self, component_class):
        # Arrange
        message = Message(text="Test message content")
        kwargs = {
            "input_data": message,
            "mode": "Stringify",
        }
        component = component_class(**kwargs)

        # Act
        result = component.parse_combined_text()

        # Assert
        assert isinstance(result, Message)
        assert result.text == "Test message content"

    def test_stringify_list_without_clean_data(self, component_class):
        component = component_class(
            input_data=[Message(text="First"), Message(text="Second")],
            mode="Stringify",
        )

        result = component.parse_combined_text()

        assert isinstance(result, Message)
        assert result.text == "First\nSecond"

    @pytest.mark.parametrize(("input_data", "expected"), [("", ""), (0, "0")])
    def test_stringify_preserves_falsy_scalar_input(self, component_class, input_data, expected):
        component = component_class(input_data=input_data, mode="Stringify")

        result = component.parse_combined_text()

        assert isinstance(result, Message)
        assert result.text == expected

    def test_clean_data_with_stringify(self, component_class):
        # Arrange
        data_frame = DataFrame(
            {
                "Name": ["John", "Jane\n", "\nBob"],
                "Age": [30, None, 25],
                "Notes": ["Good\n\nPerson", "", "Nice\n"],
            }
        )
        kwargs = {
            "input_data": data_frame,
            "mode": "Stringify",
            "clean_data": True,
        }
        component = component_class(**kwargs)

        # Act
        result = component.parse_combined_text()

        # Assert
        assert isinstance(result, Message)
        # Check for table structure
        assert "| Name" in result.text
        assert "|   Age" in result.text
        assert "| Notes" in result.text
        # Check for cleaned data
        assert "| John" in result.text
        assert "| Jane" in result.text
        assert "| Bob" in result.text
        assert "| Good<br/>Person" in result.text
        assert "| Nice" in result.text
        # Verify data is cleaned
        assert "Jane\n" not in result.text
        assert "\nBob" not in result.text
        assert "Good\n\nPerson" not in result.text
        assert "Nice\n" not in result.text

    def test_invalid_input_type(self, component_class):
        # Arrange
        kwargs = {
            "input_data": 123,  # Invalid input type
            "pattern": "{value}",
            "sep": "\n",
        }
        component = component_class(**kwargs)

        # Act & Assert
        with pytest.raises(
            ValueError,
            match=re.escape("Unsupported input type: <class 'int'>. Expected DataFrame, Data, or list[Data]."),
        ):
            component.parse_combined_text()

    def test_none_input(self, component_class):
        # Arrange
        kwargs = {
            "input_data": None,
            "pattern": "{value}",
            "sep": "\n",
        }
        component = component_class(**kwargs)

        # Act & Assert
        with pytest.raises(
            ValueError,
            match=re.escape("Unsupported input type: <class 'NoneType'>. Expected DataFrame, Data, or list[Data]."),
        ):
            component.parse_combined_text()

    def test_invalid_template(self, component_class):
        # Arrange
        data_frame = DataFrame({"Name": ["John"]})
        kwargs = {
            "input_data": data_frame,
            "pattern": "{InvalidColumn}",  # Invalid column name
            "sep": "\n",
            "stringify": False,
        }
        component = component_class(**kwargs)

        # Act & Assert
        with pytest.raises(KeyError):
            component.parse_combined_text()

    @pytest.fixture(params=["json", "json-list", "table"])
    def template_input(self, request):
        row = {"name": "example", "value": 3.5, "width": 6}
        if request.param == "table":
            return DataFrame([row])
        data = Data(data=row)
        return [data] if request.param == "json-list" else data

    @pytest.mark.parametrize("pattern", ["{name.label}", "{name[0]}", "{value:{name[0]}}"])
    def test_template_rejects_field_traversal(self, component_class, template_input, pattern):
        component = component_class(input_data=template_input, pattern=pattern)

        with pytest.raises(ValueError, match=r"Parser templates only support top-level field names\."):
            component.parse_combined_text()

    @pytest.mark.parametrize(
        ("pattern", "rejected"),
        [("{customer[name]}", "{customer[name]}"), ("{text.upper}", "{text.upper}"), ("{id:{size[0]}}", "{size[0]}")],
    )
    def test_nested_field_error_names_the_field_and_how_to_fix_it(self, component_class, pattern, rejected):
        data = Data(data={"customer": {"name": "Ana"}, "text": "hi", "id": 1, "size": [4]})
        component = component_class(input_data=data, pattern=pattern)

        with pytest.raises(ValueError, match="top-level field names") as raised:
            component.parse_combined_text()

        message = str(raised.value)
        assert rejected in message
        assert "Data Operations" in message

    def test_template_supports_conversions_and_nested_format_specs(self, component_class, template_input):
        component = component_class(
            input_data=template_input,
            pattern="{{label}} {name!r} {value:0{width}.2f}",
        )

        assert component.parse_combined_text().text == "{label} 'example' 003.50"

    def test_multiple_rows_with_custom_separator(self, component_class):
        # Arrange
        data_frame = DataFrame(
            {
                "Name": ["John", "Jane", "Bob"],
                "Age": [30, 25, 35],
            }
        )
        kwargs = {
            "input_data": data_frame,
            "pattern": "{Name} is {Age} years old",
            "sep": " | ",
            "mode": "Parser",
        }
        component = component_class(**kwargs)

        # Act
        result = component.parse_combined_text()

        # Assert
        assert isinstance(result, Message)
        expected = "John is 30 years old | Jane is 25 years old | Bob is 35 years old"
        assert result.text == expected

    def test_empty_data_with_template(self, component_class):
        # Arrange - Data with empty data dict but template expects keys
        data = Data(text_key="text", data={}, default_value="")
        kwargs = {
            "input_data": data,
            "pattern": "Text: {text}",
            "sep": "\n",
            "mode": "Parser",
        }
        component = component_class(**kwargs)

        # Act
        result = component.parse_combined_text()

        # Assert - Should use default_value when key is missing
        assert isinstance(result, Message)
        assert result.text == "Text: "

    @pytest.mark.parametrize("mode", ["Parser", "Stringify"])
    def test_mode_refresh_shows_only_applicable_fields(self, component_class, mode):
        component = component_class(mode=mode)
        build_config = {"pattern": {"show": True, "required": True}}

        result = component.update_build_config(build_config, mode, "mode")

        assert result["pattern"]["show"] is (mode == "Parser")
        assert result["pattern"]["required"] is (mode == "Parser")
        assert ("clean_data" in result) is (mode == "Stringify")

    def test_switching_back_to_parser_removes_stringify_cleaning(self, component_class):
        component = component_class(mode="Stringify")
        build_config = {"pattern": {"show": True, "required": True}}
        component.update_build_config(build_config, "Stringify", "mode")
        assert build_config["clean_data"]["value"] is True

        component.set(mode="Parser", input_data=Data(text="First\n\nSecond"), pattern="{text}")
        result = component.update_build_config(build_config, "Parser", "mode")

        assert "clean_data" not in result
        assert component.parse_combined_text().text == "First\n\nSecond"
