import json
from io import StringIO

import pandas as pd
import pytest
from lfx.components.processing.converter import TypeConverterComponent
from lfx.helpers.data import safe_convert
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message

from tests.base import ComponentTestBaseWithoutClient


class TestTypeConverterComponent(ComponentTestBaseWithoutClient):
    @pytest.fixture
    def component_class(self):
        """Return the component class to test."""
        return TypeConverterComponent

    @pytest.fixture
    def default_kwargs(self):
        """Return the default kwargs for the component."""
        return {"input_data": Message(text="Hello World"), "output_type": "Message"}

    @pytest.fixture
    def file_names_mapping(self):
        """Return an empty list since this component doesn't have version-specific files."""
        return []

    # Message to other types
    def test_message_to_message(self, component_class):
        """Test converting Message to Message."""
        component = component_class(input_data=Message(text="Hello World"), output_type="Message")
        result = component.convert_to_message()
        assert isinstance(result, Message)
        assert result.text == "Hello World"

    def test_message_to_data(self, component_class):
        """Test converting Message to Data."""
        component = component_class(input_data=Message(text="Hello"), output_type="Data")
        result = component.convert_to_data()
        assert isinstance(result, Data)
        assert result.data == {"text": "Hello"}

    def test_message_to_dataframe(self, component_class):
        """Test converting Message to DataFrame."""
        component = component_class(input_data=Message(text="Hello"), output_type="DataFrame")
        result = component.convert_to_dataframe()
        assert isinstance(result, DataFrame)
        assert list(result.columns) == ["text"]
        assert result.iloc[0]["text"] == "Hello"

    @pytest.mark.parametrize("auto_parse", [False, True])
    @pytest.mark.parametrize(
        "payload",
        [{}, {"text": "Hello", "items": [1, {"name": "Ada"}]}, {"data": {"id": 42}, "text_key": "source"}],
    )
    def test_dict_to_data(self, component_class, payload, auto_parse):
        """Dictionary input is payload, including keys that match model fields."""
        expected = json.loads(json.dumps(payload))
        component = component_class(input_data=payload, output_type="JSON", auto_parse=auto_parse)
        result = component.convert_to_data()
        assert isinstance(result, Data)
        assert result.data == expected
        assert payload == expected
        assert component.status == result

    @pytest.mark.parametrize(
        ("payload", "expected_text"),
        [
            ({"text": "Hello", "items": [1]}, "Hello"),
            ({"name": "Ada"}, str({"name": "Ada"})),
            ({"data": {"id": 42}, "text_key": "source"}, str({"data": {"id": 42}, "text_key": "source"})),
            ({}, "{}"),
        ],
    )
    def test_dict_to_message(self, component_class, payload, expected_text):
        """Dictionary input converts to Message the same way a JSON input with that payload does."""
        expected_payload = json.loads(json.dumps(payload))
        component = component_class(input_data=payload, output_type="Message")
        result = component.convert_to_message()
        assert isinstance(result, Message)
        assert result.text == expected_text
        assert result.text == Data(data=payload).to_message().text
        assert payload == expected_payload
        assert component.status == result

    # Data to other types
    def test_data_to_message(self, component_class):
        """Test converting Data to Message."""
        component = component_class(input_data=Data(data={"text": "Hello World"}), output_type="Message")
        result = component.convert_to_message()
        assert isinstance(result, Message)
        assert result.text == "Hello World"

    def test_data_to_data(self, component_class):
        """Test converting Data to Data."""
        component = component_class(input_data=Data(data={"key": "value"}), output_type="Data")
        result = component.convert_to_data()
        assert isinstance(result, Data)
        assert result.data == {"key": "value"}

    def test_data_to_dataframe(self, component_class):
        """Test converting Data to DataFrame."""
        component = component_class(input_data=Data(data={"text": "Hello World"}), output_type="DataFrame")
        result = component.convert_to_dataframe()
        assert isinstance(result, DataFrame)
        assert "text" in result.columns
        assert result.iloc[0]["text"] == "Hello World"

    # DataFrame to other types
    def test_dataframe_to_message(self, component_class):
        """Test converting DataFrame to Message."""
        df_data = pd.DataFrame({"col1": ["Hello"], "col2": ["World"]})
        component = component_class(input_data=DataFrame(data=df_data), output_type="Message")
        result = component.convert_to_message()
        assert isinstance(result, Message)
        assert result.text == "| col1   | col2   |\n|:-------|:-------|\n| Hello  | World  |"

    def test_dataframe_to_data(self, component_class):
        """Test converting DataFrame to Data."""
        df_data = pd.DataFrame({"col1": ["Hello"]})
        component = component_class(input_data=DataFrame(data=df_data), output_type="Data")
        result = component.convert_to_data()
        assert isinstance(result, Data)
        assert isinstance(result.data, dict)

    def test_dataframe_to_dataframe(self, component_class):
        """Test converting DataFrame to DataFrame."""
        df_data = pd.DataFrame({"col1": ["Hello"], "col2": ["World"]})
        component = component_class(input_data=DataFrame(data=df_data), output_type="DataFrame")
        result = component.convert_to_dataframe()
        assert isinstance(result, DataFrame)
        assert "col1" in result.columns
        assert "col2" in result.columns
        assert result.iloc[0]["col1"] == "Hello"
        assert result.iloc[0]["col2"] == "World"

    def test_update_outputs(self, component_class):
        """Test the update_outputs method."""
        component = component_class(input_data=Message(text="Hello"), output_type="Message")
        frontend_node = {"outputs": []}

        # Test with Message output
        updated = component.update_outputs(frontend_node, "output_type", "Message")
        assert len(updated["outputs"]) == 1
        assert updated["outputs"][0]["name"] == "message_output"

        # Test with Data output
        updated = component.update_outputs(frontend_node, "output_type", "Data")
        assert len(updated["outputs"]) == 1
        assert updated["outputs"][0]["name"] == "data_output"

        # Test with DataFrame output
        updated = component.update_outputs(frontend_node, "output_type", "DataFrame")
        assert len(updated["outputs"]) == 1
        assert updated["outputs"][0]["name"] == "dataframe_output"

    def test_message_with_valid_json_text_to_data(self, component_class):
        """Test converting Message to Data."""
        valid_json_text = '{"foo": "bar"}'
        component = component_class(input_data=Message(text=valid_json_text), output_type="Data", auto_parse=True)
        result = component.convert_to_data()
        assert isinstance(result, Data)
        assert result.data == json.loads(valid_json_text)

    def test_message_with_invalid_json_text_to_data(self, component_class):
        """Test converting Message to Data."""
        invalid_json_text = '{"foo", "bar"}'
        component = component_class(input_data=Message(text=invalid_json_text), output_type="Data", auto_parse=True)
        result = component.convert_to_data()
        assert isinstance(result, Data)
        assert isinstance(result.data["text"], str)
        assert result.data == {"text": invalid_json_text}

    def test_message_with_valid_json_array_to_data(self, component_class):
        """Test converting Message with JSON array to Data."""
        valid_json_text = '[{"name": "Ana", "age": 28}, {"name": "Bruno", "age": 34}]'
        component = component_class(input_data=Message(text=valid_json_text), output_type="Data", auto_parse=True)
        result = component.convert_to_data()

        expected_data = {"records": json.loads(valid_json_text)}

        assert isinstance(result, Data)
        assert result.data == expected_data

    def test_message_with_valid_csv_to_data(self, component_class):
        """Test converting Message with CSV to Data."""
        valid_csv_text = "name,age,email\nAna,28,ana@email.com\nBruno,34,bruno@email.com\nCarla,22,carla@email.com\n"
        component = component_class(input_data=Message(text=valid_csv_text), output_type="Data", auto_parse=True)
        result = component.convert_to_data()

        expected_data = {
            "records": [
                {"name": "Ana", "age": 28, "email": "ana@email.com"},
                {"name": "Bruno", "age": 34, "email": "bruno@email.com"},
                {"name": "Carla", "age": 22, "email": "carla@email.com"},
            ]
        }

        assert isinstance(result, Data)
        assert result.data == expected_data

    def test_message_with_csv_keeps_leading_zeros(self, component_class):
        """Test that auto parse keeps zero-padded CSV values as text for JSON and Table outputs."""
        csv_text = "order_id,zip,qty\n00123,02134,2\n00456,10001,1\n"
        data_component = component_class(input_data=Message(text=csv_text), output_type="JSON", auto_parse=True)
        assert data_component.convert_to_data().data == {
            "records": [
                {"order_id": "00123", "zip": "02134", "qty": 2},
                {"order_id": "00456", "zip": "10001", "qty": 1},
            ]
        }

        table_component = component_class(input_data=Message(text=csv_text), output_type="Table", auto_parse=True)
        table_result = table_component.convert_to_dataframe()
        assert table_result["order_id"].tolist() == ["00123", "00456"]
        assert table_result["zip"].tolist() == ["02134", "10001"]
        assert table_result["qty"].tolist() == [2, 1]

    def test_message_with_csv_keeps_whitespace_and_signed_zero_padded_values(self, component_class):
        """Test whitespace-padded and signed zero-padded CSV values remain strings."""
        csv_text = "id, zip,neg,pos\n1, 02134,-007,+008\n2,10001,12,34\n"
        component = component_class(input_data=Message(text=csv_text), output_type="JSON", auto_parse=True)
        assert component.convert_to_data().data == {
            "records": [
                {"id": 1, " zip": " 02134", "neg": "-007", "pos": "+008"},
                {"id": 2, " zip": "10001", "neg": "12", "pos": "34"},
            ]
        }

    def test_message_with_csv_preserves_plain_zero_and_decimal_floats(self, component_class):
        """Test plain 0 and decimal values stay numeric while 00 and 00.5 stay strings."""
        csv_text = "z,f,lz,lf\n0,0.5,00,00.5\n0,-0.25,01,1.0\n"
        component = component_class(input_data=Message(text=csv_text), output_type="JSON", auto_parse=True)
        assert component.convert_to_data().data == {
            "records": [
                {"z": 0, "f": 0.5, "lz": "00", "lf": "00.5"},
                {"z": 0, "f": -0.25, "lz": "01", "lf": "1.0"},
            ]
        }

    def test_message_with_csv_handles_implicit_index_columns(self, component_class):
        """Test zero-padded column selection stays aligned when CSV has implicit index columns."""
        one_level_csv = "a,b\n1,7,01\n2,8,02\n"
        component = component_class(input_data=Message(text=one_level_csv), output_type="JSON", auto_parse=True)
        assert component.convert_to_data().data == {
            "records": [
                {"a": 7, "b": "01"},
                {"a": 8, "b": "02"},
            ]
        }

        two_level_csv = "a,b\n1,2,7,01\n3,4,8,02\n"
        component = component_class(input_data=Message(text=two_level_csv), output_type="JSON", auto_parse=True)
        assert component.convert_to_data().data == {
            "records": [
                {"a": 7, "b": "01"},
                {"a": 8, "b": "02"},
            ]
        }

    def test_message_with_csv_handles_duplicate_headers_with_leading_zeros(self, component_class):
        """Test only the column with leading zeros stays string when headers repeat."""
        first_padded = "id,id\n001,2\n003,4\n"
        component = component_class(input_data=Message(text=first_padded), output_type="JSON", auto_parse=True)
        assert component.convert_to_data().data == {
            "records": [
                {"id": "001", "id.1": 2},
                {"id": "003", "id.1": 4},
            ]
        }

        second_padded = "id,id\n2,001\n4,003\n"
        component = component_class(input_data=Message(text=second_padded), output_type="JSON", auto_parse=True)
        assert component.convert_to_data().data == {
            "records": [
                {"id": 2, "id.1": "001"},
                {"id": 4, "id.1": "003"},
            ]
        }

    def test_message_with_csv_leading_zeros_later_row_and_blank_cell(self, component_class):
        """Test leading zeros are preserved when appearing only in later rows or with blank cells."""
        later_row = "order_id,qty\n10001,2\n00456,1\n"
        component = component_class(input_data=Message(text=later_row), output_type="JSON", auto_parse=True)
        assert component.convert_to_data().data == {
            "records": [
                {"order_id": "10001", "qty": 2},
                {"order_id": "00456", "qty": 1},
            ]
        }

        blank_cell = "order_id,qty\n00123,2\n,1\n"
        component = component_class(input_data=Message(text=blank_cell), output_type="JSON", auto_parse=True)
        records = component.convert_to_data().data["records"]
        assert records[0] == {"order_id": "00123", "qty": 2}
        assert pd.isna(records[1]["order_id"])
        assert records[1]["qty"] == 1

    def test_message_with_csv_table_keeps_leading_zeros_in_markdown_output(self, component_class):
        """Test Table markdown rendering keeps zeros with blank cells and zero-padded decimals."""
        empty_cell_csv = "id,qty\n00123,2\n,1\n007,3\n"
        empty_table = component_class(
            input_data=Message(text=empty_cell_csv),
            output_type="Table",
            auto_parse=True,
        ).convert_to_dataframe()
        for markdown in (safe_convert(empty_table, clean_data=True), empty_table.to_message().text):
            rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in markdown.splitlines()[2:]]
            assert rows == [["00123", "2"], ["", "1"], ["007", "3"]]
            assert "nan" not in markdown.lower()

        decimal_csv = "id,qty\na,2\nb,00.1\n"
        decimal_table = component_class(
            input_data=Message(text=decimal_csv),
            output_type="Table",
            auto_parse=True,
        ).convert_to_dataframe()
        for markdown in (safe_convert(decimal_table, clean_data=True), decimal_table.to_message().text):
            rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in markdown.splitlines()[2:]]
            assert rows == [["a", "2"], ["b", "00.1"]]

    def test_message_with_valid_csv_to_dataframe(self, component_class):
        """Test converting Message to DataFrame."""
        valid_csv_text = (
            "name,age,email,city\n"
            "Ana,28,ana@email.com,São Paulo\n"
            "Bruno,34,bruno@email.com,Rio de Janeiro\n"
            "Carla,22,carla@email.com,Belo Horizonte\n"
            "Diego,40,diego@email.com,Curitiba\n"
            "Elisa,31,elisa@email.com,Porto Alegre\n"
        )
        component = component_class(input_data=Message(text=valid_csv_text), output_type="DataFrame", auto_parse=True)
        result = component.convert_to_dataframe()
        expected = pd.read_csv(StringIO(valid_csv_text))
        assert isinstance(result, DataFrame)
        assert list(result.columns) == ["name", "age", "email", "city"]
        pd.testing.assert_frame_equal(result, expected)

    def test_message_with_valid_json_object_to_dataframe(self, component_class):
        """Test converting Message with JSON object to DataFrame."""
        valid_json_text = '{"name": "Ana", "age": 28, "email": "ana@email.com", "city": "São Paulo"}'
        component = component_class(input_data=Message(text=valid_json_text), output_type="DataFrame", auto_parse=True)
        result = component.convert_to_dataframe()

        expected_data = [json.loads(valid_json_text)]
        expected = pd.DataFrame(expected_data)

        assert isinstance(result, DataFrame)
        assert list(result.columns) == ["name", "age", "email", "city"]
        pd.testing.assert_frame_equal(result, expected)

    def test_message_with_valid_json_array_to_dataframe(self, component_class):
        """Test converting Message with JSON array to DataFrame."""
        valid_json_text = """[
            {"name": "Ana", "age": 28, "email": "ana@email.com", "city": "São Paulo"},
            {"name": "Bruno", "age": 34, "email": "bruno@email.com", "city": "Rio de Janeiro"},
            {"name": "Carla", "age": 22, "email": "carla@email.com", "city": "Belo Horizonte"}
        ]"""
        component = component_class(input_data=Message(text=valid_json_text), output_type="DataFrame", auto_parse=True)
        result = component.convert_to_dataframe()

        expected_data = json.loads(valid_json_text)
        expected = pd.DataFrame(expected_data)

        assert isinstance(result, DataFrame)
        assert list(result.columns) == ["name", "age", "email", "city"]
        assert len(result) == 3
        pd.testing.assert_frame_equal(result, expected)

    def test_message_with_compact_json_array_to_dataframe(self, component_class):
        """Test converting Message with compact JSON array to DataFrame."""
        valid_json_text = '[{"name":"Ana","age":28},{"name":"Bruno","age":34},{"name":"Carla","age":22}]'
        component = component_class(input_data=Message(text=valid_json_text), output_type="DataFrame", auto_parse=True)
        result = component.convert_to_dataframe()

        expected_data = json.loads(valid_json_text)
        expected = pd.DataFrame(expected_data)

        assert isinstance(result, DataFrame)
        assert list(result.columns) == ["name", "age"]
        assert len(result) == 3
        pd.testing.assert_frame_equal(result, expected)
