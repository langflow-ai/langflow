"""Tests for the Load JSON component's conversion of parsed JSON values into Data."""

import json

import pytest
from lfx.components.data_source.json_to_data import JSONToDataComponent
from lfx.schema.data import Data
from lfx.services.deps import get_settings_service


def _convert(json_string: str) -> Data | list[Data]:
    component = JSONToDataComponent(json_string=json_string)
    return component.convert_json_to_data()


def _texts(result: list[Data]) -> list[str]:
    return [item.get_text() for item in result]


class TestPrimitiveArrays:
    def test_should_return_one_text_data_per_string_when_array_holds_strings(self):
        result = _convert('["a", "b"]')

        assert result == [Data(text="a"), Data(text="b")]
        assert _texts(result) == ["a", "b"]

    def test_should_return_numbers_as_text_when_array_holds_numbers(self):
        result = _convert("[1, 2, 3.5]")

        assert _texts(result) == ["1", "2", "3.5"]

    def test_should_return_booleans_and_null_as_text_when_array_holds_them(self):
        result = _convert("[true, false, null]")

        assert _texts(result) == ["True", "False", "None"]

    def test_should_return_nested_array_as_one_text_item_when_element_is_a_list(self):
        result = _convert("[[1, 2], [3]]")

        assert _texts(result) == ["[1, 2]", "[3]"]

    def test_should_return_empty_list_when_array_is_empty(self):
        assert _convert("[]") == []

    def test_should_keep_json_looking_text_as_text_when_element_is_a_string(self):
        result = _convert(json.dumps(['{"a": 1}', "<script>alert(1)</script>", "héllo ✓"]))

        assert _texts(result) == ['{"a": 1}', "<script>alert(1)</script>", "héllo ✓"]
        assert all(isinstance(item.data, dict) for item in result)


class TestScalarRoots:
    @pytest.mark.parametrize(
        ("json_string", "expected_text"),
        [
            ('"hello"', "hello"),
            ("42", "42"),
            ("-0.5", "-0.5"),
            ("true", "True"),
            ("12345678901234567890", "12345678901234567890"),
        ],
    )
    def test_should_return_single_text_data_when_root_is_a_scalar(self, json_string, expected_text):
        result = _convert(json_string)

        assert isinstance(result, Data)
        assert result.get_text() == expected_text


class TestObjectsUnchanged:
    def test_should_keep_each_object_as_data_when_array_holds_objects(self):
        result = _convert('[{"name": "Ada", "age": 36}, {"name": "Alan"}]')

        assert [item.data for item in result] == [{"name": "Ada", "age": 36}, {"name": "Alan"}]

    def test_should_keep_object_as_data_when_root_is_an_object(self):
        result = _convert('{"text": "hi", "nested": {"k": [1, 2]}}')

        assert isinstance(result, Data)
        assert result.data == {"text": "hi", "nested": {"k": [1, 2]}}

    def test_should_keep_objects_and_convert_scalars_when_array_is_mixed(self):
        result = _convert('["a", {"name": "ok"}, 7, null]')

        assert result == [Data(text="a"), Data(data={"name": "ok"}), Data(text="7"), Data(text="None")]


class TestInputSources:
    def test_should_convert_primitive_array_when_read_from_a_json_file(self, tmp_path, monkeypatch):
        # tmp_path sits outside the storage dir, so lift the local-file restriction for this test only.
        monkeypatch.setattr(get_settings_service().settings, "restrict_local_file_access", False)
        json_file = tmp_path / "values.json"
        json_file.write_text('["x", 1]', encoding="utf-8")
        component = JSONToDataComponent(json_file=str(json_file))

        result = component.convert_json_to_data()

        assert _texts(result) == ["x", "1"]


class TestInvalidInput:
    def test_should_raise_value_error_when_json_cannot_be_parsed_or_repaired(self):
        with pytest.raises(ValueError, match="Invalid JSON or Python literal"):
            _convert("not json at all")

    def test_should_raise_value_error_when_no_input_is_given(self):
        with pytest.raises(ValueError, match="exactly one of"):
            JSONToDataComponent().convert_json_to_data()
