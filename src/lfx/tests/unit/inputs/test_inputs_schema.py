from collections.abc import Sequence as SequenceABC
from types import NoneType
from typing import Literal, Union

import pytest
from lfx.inputs.inputs import (
    BoolInput,
    DictInput,
    DropdownInput,
    FloatInput,
    InputTypes,
    IntInput,
    MessageTextInput,
    MultiselectInput,
    NestedDictInput,
    instantiate_input,
)
from lfx.io.schema import _resolve_input_type, schema_to_langflow_inputs
from lfx.schema.data import Data
from lfx.schema.json_schema import create_input_schema_from_json_schema
from lfx.template import Input, Output
from lfx.template.field.base import UNDEFINED
from lfx.type_extraction.type_extraction import post_process_type
from pydantic import BaseModel, Field, ValidationError


@pytest.mark.parametrize("by_alias", [True, False])
@pytest.mark.parametrize("is_list", [True, False])
def test_multiselect_serialized_field_names_round_trip(by_alias, is_list):
    original = MultiselectInput(name="checks", options=["PII"], value=["PII"], is_list=is_list)
    payload = original.model_dump(by_alias=by_alias)
    payload.pop("_input_type", None)
    restored = instantiate_input("MultiselectInput", payload)
    assert restored.is_list is is_list
    assert restored.value == ["PII"]


class TestInput:
    def test_field_type_str(self):
        input_obj = Input(field_type="str")
        assert input_obj.field_type == "str"

    def test_field_type_type(self):
        input_obj = Input(field_type=int)
        assert input_obj.field_type == "int"

    def test_invalid_field_type(self):
        with pytest.raises(ValidationError):
            Input(field_type=123)

    def test_serialize_field_type(self):
        input_obj = Input(field_type="str")
        assert input_obj.serialize_field_type("str", None) == "str"

    def test_validate_type_string(self):
        input_obj = Input(field_type="str")
        assert input_obj.field_type == "str"

    def test_validate_type_class(self):
        input_obj = Input(field_type=int)
        assert input_obj.field_type == "int"

    def test_post_process_type_function(self):
        # Basic types
        assert set(post_process_type(int)) == {int}
        assert set(post_process_type(float)) == {float}

        # List and Sequence types
        assert set(post_process_type(list[int])) == {int}
        assert set(post_process_type(SequenceABC[float])) == {float}

        # Union types
        assert set(post_process_type(Union[int, str])) == {int, str}  # noqa: UP007
        assert set(post_process_type(Union[int, SequenceABC[str]])) == {int, str}  # noqa: UP007
        assert set(post_process_type(Union[int, SequenceABC[int]])) == {int}  # noqa: UP007

        # Nested Union with lists
        assert set(post_process_type(Union[list[int], list[str]])) == {int, str}  # noqa: UP007
        assert set(post_process_type(Union[int, list[str], list[float]])) == {int, str, float}  # noqa: UP007

        # Custom data types
        assert set(post_process_type(Data)) == {Data}
        assert set(post_process_type(list[Data])) == {Data}

        # Union with custom types
        assert set(post_process_type(Union[Data, str])) == {Data, str}  # noqa: UP007
        assert set(post_process_type(Union[Data, int, list[str]])) == {Data, int, str}  # noqa: UP007

        # Empty lists and edge cases
        assert set(post_process_type(list)) == {list}
        assert set(post_process_type(Union[int, None])) == {int, NoneType}  # noqa: UP007
        assert set(post_process_type(Union[list[None], None])) == {None, NoneType}  # noqa: UP007

        # Handling complex nested structures
        assert set(post_process_type(Union[SequenceABC[int | str], list[float]])) == {int, str, float}  # noqa: UP007
        assert set(post_process_type(Union[int | list[str] | list[float], str])) == {int, str, float}  # noqa: UP007

        # Non-generic types should return as is
        assert set(post_process_type(dict)) == {dict}
        assert set(post_process_type(tuple)) == {tuple}

        # Union with custom types
        assert set(post_process_type(Union[Data, str])) == {Data, str}  # noqa: UP007
        assert set(post_process_type(Data | str)) == {Data, str}
        assert set(post_process_type(Data | int | list[str])) == {Data, int, str}

        # More complex combinations with Data
        assert set(post_process_type(Data | list[float])) == {Data, float}
        assert set(post_process_type(Data | Union[int, str])) == {Data, int, str}  # noqa: UP007
        assert set(post_process_type(Data | list[int] | None)) == {Data, int, type(None)}
        assert set(post_process_type(Data | Union[float, None])) == {Data, float, type(None)}  # noqa: UP007

        # Multiple Data types combined
        assert set(post_process_type(Union[Data, str | float])) == {Data, str, float}  # noqa: UP007
        assert set(post_process_type(Union[Data | float | str, int])) == {Data, int, float, str}  # noqa: UP007

        # Testing with nested unions and lists
        assert set(post_process_type(Union[list[Data], list[int | str]])) == {Data, int, str}  # noqa: UP007
        assert set(post_process_type(Data | list[float | str])) == {Data, float, str}

    def test_input_to_dict(self):
        input_obj = Input(field_type="str")
        assert input_obj.to_dict() == {
            "type": "str",
            "required": False,
            "placeholder": "",
            "list": False,
            "show": True,
            "multiline": False,
            "fileTypes": [],
            "file_path": "",
            "advanced": False,
            "api_editable": False,
            "title_case": False,
            "dynamic": False,
            "info": "",
            "input_types": ["Text"],
            "load_from_db": False,
        }

    def test_input_api_editable_flag(self):
        input_obj = Input(field_type="str")
        assert input_obj.to_dict()["api_editable"] is False
        input_obj.api_editable = True
        assert input_obj.to_dict()["api_editable"] is True

    def test_mixin_input_api_editable_flag(self):
        default_input = MessageTextInput(name="prompt")
        assert default_input.to_dict()["api_editable"] is False
        exposed_input = MessageTextInput(name="prompt", api_editable=True)
        assert exposed_input.to_dict()["api_editable"] is True


class TestOutput:
    def test_output_default(self):
        output_obj = Output(name="test_output")
        assert output_obj.name == "test_output"
        assert output_obj.value == UNDEFINED
        assert output_obj.cache is True

    def test_output_add_types(self):
        output_obj = Output(name="test_output")
        output_obj.add_types(["str", "int"])
        assert output_obj.types == ["str", "int"]

    def test_output_to_dict(self):
        output_obj = Output(name="test_output")
        assert output_obj.to_dict() == {
            "allows_loop": False,
            "types": [],
            "name": "test_output",
            "display_name": "test_output",
            "group_outputs": False,
            "cache": True,
            "value": "__UNDEFINED__",
            "tool_mode": True,
        }

    def test_output_validate_display_name(self):
        output_obj = Output(name="test_output")
        assert output_obj.display_name == "test_output"

    def test_output_validate_model(self):
        output_obj = Output(name="test_output", value="__UNDEFINED__")
        assert output_obj.validate_model() == output_obj

    async def test_cached_dataframe_output_avoids_elementwise_undefined_comparison(self):
        from lfx.custom.custom_component.component import Component
        from lfx.schema.data import Data
        from lfx.schema.dataframe import DataFrame

        class CachedTableComponent(Component):
            outputs = [Output(display_name="Table", name="dataframe", method="build_table")]

            def build_table(self) -> DataFrame:
                msg = "Cached output should not invoke build_table"
                raise AssertionError(msg)

        df = DataFrame([Data(text="cached row")])
        output_obj = Output(name="dataframe", value=df)
        assert output_obj.value is df
        assert output_obj.to_dict()["name"] == "dataframe"

        component = CachedTableComponent()
        component.set_on_output(name="dataframe", value=df, cache=True)
        assert await component.resolve_output("dataframe") is df


class TestPostProcessType:
    def test_int_type(self):
        assert post_process_type(int) == [int]

    def test_list_int_type(self):
        assert post_process_type(list[int]) == [int]

    def test_union_type(self):
        assert set(post_process_type(Union[int, str])) == {int, str}  # noqa: UP007

    def test_custom_type(self):
        class CustomType:
            pass

        assert post_process_type(CustomType) == [CustomType]

    def test_list_custom_type(self):
        class CustomType:
            pass

        assert post_process_type(list[CustomType]) == [CustomType]

    def test_union_custom_type(self):
        class CustomType:
            pass

        assert set(post_process_type(Union[CustomType, int])) == {CustomType, int}  # noqa: UP007


def test_schema_to_langflow_inputs():
    # Define a test Pydantic model with various field types
    class TestSchema(BaseModel):
        text_field: str = Field(title="Custom Text Title", description="A text field")
        number_field: int = Field(description="A number field")
        bool_field: bool = Field(description="A boolean field")
        dict_field: dict = Field(description="A dictionary field")
        list_field: list[str] = Field(description="A list of strings")

    # Convert schema to Langflow inputs
    inputs = schema_to_langflow_inputs(TestSchema)

    # Verify the number of inputs matches the schema fields
    expected_len = 5
    assert len(inputs) == expected_len

    # Helper function to find input by name
    def find_input(name: str) -> InputTypes | None:
        for _input in inputs:
            if _input.name == name:
                return _input
        return None

    # Test text field
    text_input = find_input("text_field")
    assert text_input.display_name == "Custom Text Title"
    assert text_input.info == "A text field"
    assert isinstance(text_input, MessageTextInput)  # Check the instance type instead of field_type

    # Test number field
    number_input = find_input("number_field")
    assert number_input.display_name == "Number Field"
    assert number_input.info == "A number field"
    assert isinstance(number_input, IntInput | FloatInput)

    # Test boolean field
    bool_input = find_input("bool_field")
    assert isinstance(bool_input, BoolInput)

    # Test dictionary field
    dict_input = find_input("dict_field")
    assert isinstance(dict_input, DictInput)

    # Test list field
    list_input = find_input("list_field")
    assert list_input.is_list is True
    assert isinstance(list_input, MessageTextInput)


def test_schema_to_langflow_inputs_sets_input_types_for_connectable_handles():
    """Non-string schema fields must carry input_types so the frontend renders connection handles.

    Regression test for https://github.com/langflow-ai/langflow/issues/9424:
    MCP Tool components did not expose input ports for number, bool, or dict/JSON fields
    because schema_to_langflow_inputs left input_types unset, and the frontend's
    computeDisplayHandle hides handles for LANGFLOW_SUPPORTED_TYPES with no input_types.
    """

    class ConnectableSchema(BaseModel):
        lat: float = Field(description="Latitude")
        count: int = Field(description="Count")
        enabled: bool = Field(description="Enabled flag")
        payload: dict = Field(description="JSON payload")

    inputs = {inp.name: inp for inp in schema_to_langflow_inputs(ConnectableSchema)}

    assert isinstance(inputs["lat"], FloatInput)
    assert inputs["lat"].input_types == ["Message"]

    assert isinstance(inputs["count"], IntInput)
    assert inputs["count"].input_types == ["Message"]

    assert isinstance(inputs["enabled"], BoolInput)
    assert inputs["enabled"].input_types == ["Message"]

    assert isinstance(inputs["payload"], DictInput)
    assert inputs["payload"].input_types == ["JSON"]


def test_schema_to_langflow_inputs_sets_data_input_types_for_nested_dict():
    """Nullable object fields resolve to NestedDictInput and must also advertise a JSON handle."""
    schema = {
        "type": "object",
        "properties": {
            "config": {
                "anyOf": [{"type": "object"}, {"type": "null"}],
                "default": None,
            },
        },
    }
    model = create_input_schema_from_json_schema(schema)
    inputs = {inp.name: inp for inp in schema_to_langflow_inputs(model)}

    assert isinstance(inputs["config"], NestedDictInput)
    assert inputs["config"].input_types == ["JSON"]


def test_schema_to_langflow_inputs_preserves_optional_defaults_and_nullable_objects():
    schema = {
        "type": "object",
        "properties": {
            "task": {"type": "string"},
            "model": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": "claude-sonnet-4.6",
            },
            "keep_alive": {
                "anyOf": [{"type": "boolean"}, {"type": "null"}],
                "default": False,
            },
            "output_schema": {
                "anyOf": [{"type": "object"}, {"type": "null"}],
                "default": None,
            },
            "proxy_country": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": "us",
            },
        },
        "required": ["task"],
    }
    model = create_input_schema_from_json_schema(schema)

    inputs = {input_.name: input_ for input_ in schema_to_langflow_inputs(model)}

    assert isinstance(inputs["task"], MessageTextInput)
    assert inputs["task"].required is True
    assert inputs["task"].value == ""

    assert isinstance(inputs["model"], MessageTextInput)
    assert inputs["model"].value == "claude-sonnet-4.6"

    assert isinstance(inputs["keep_alive"], BoolInput)
    assert inputs["keep_alive"].value is False

    assert isinstance(inputs["output_schema"], NestedDictInput)
    assert inputs["output_schema"].required is False
    assert inputs["output_schema"].value is None

    assert isinstance(inputs["proxy_country"], MessageTextInput)
    assert inputs["proxy_country"].value == "us"


def test_float_input_allows_range_spec_minimum_for_non_negative_values():
    input_field = FloatInput.model_validate(
        {
            "name": "tool_execution_timeout",
            "value": 0.0,
            "range_spec": {"min": 0.0, "max": 3600.0, "step": 0.01},
        }
    )

    assert input_field.range_spec is not None
    assert input_field.range_spec.min == 0.0
    assert input_field.range_spec.max == 3600.0
    assert input_field.range_spec.step == 0.01


def test_schema_to_langflow_inputs_invalid_type():
    # Define a schema with an unsupported type
    class CustomType:
        pass

    class InvalidSchema(BaseModel):
        model_config = {"arbitrary_types_allowed": True}  # Add this line
        invalid_field: CustomType

    # Test that attempting to convert an unsupported type raises TypeError
    with pytest.raises(TypeError, match="Unsupported field type:"):
        schema_to_langflow_inputs(InvalidSchema)


def test_schema_to_langflow_inputs_handles_enum_types_and_privacy():
    schema = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["fast", "accurate"]},
            "opt_mode": {"anyOf": [{"type": "string", "enum": ["a", "b"]}, {"type": "null"}]},
            "retries": {"type": "integer", "enum": [1, 2, 3]},
            "flag": {"type": "boolean", "enum": [True, False]},
            "mixed": {"enum": ["a", 1]},
        },
        "required": ["mode", "retries", "flag", "mixed"],
    }
    model = create_input_schema_from_json_schema(schema)
    inputs = {inp.name: inp for inp in schema_to_langflow_inputs(model)}

    assert isinstance(inputs["mode"], DropdownInput)
    assert inputs["mode"].options == ["fast", "accurate"]
    assert inputs["mode"].track_in_telemetry is False

    assert isinstance(inputs["opt_mode"], DropdownInput)
    assert inputs["opt_mode"].options == ["a", "b"]
    assert inputs["opt_mode"].track_in_telemetry is False

    assert isinstance(inputs["retries"], IntInput)
    assert isinstance(inputs["flag"], BoolInput)
    assert isinstance(inputs["mixed"], MessageTextInput)


def test_schema_to_langflow_inputs_enum_inputs_are_not_tracked_in_telemetry():
    schema = {
        "type": "object",
        "properties": {
            "retries": {"enum": [1, 2, 3]},
            "flag": {"type": "boolean", "enum": [True, False]},
            "plain_count": {"type": "integer"},
        },
        "required": ["retries", "flag", "plain_count"],
    }
    model = create_input_schema_from_json_schema(schema)
    inputs = {inp.name: inp for inp in schema_to_langflow_inputs(model)}

    assert isinstance(inputs["retries"], IntInput)
    assert inputs["retries"].track_in_telemetry is False
    assert isinstance(inputs["flag"], BoolInput)
    assert inputs["flag"].track_in_telemetry is False
    # Ordinary (non-enum) inputs keep their widget's default.
    assert inputs["plain_count"].track_in_telemetry is IntInput.model_fields["track_in_telemetry"].default


def test_schema_to_langflow_inputs_multi_branch_enum_becomes_one_dropdown():
    schema = {
        "type": "object",
        "properties": {
            "choice": {"anyOf": [{"type": "string", "enum": ["a"]}, {"type": "string", "enum": ["b"]}]},
            "other": {"type": "string"},
        },
        "required": ["choice", "other"],
    }
    model = create_input_schema_from_json_schema(schema)
    inputs = {inp.name: inp for inp in schema_to_langflow_inputs(model)}

    assert isinstance(inputs["choice"], DropdownInput)
    assert inputs["choice"].options == ["a", "b"]
    # Unrelated fields are still generated.
    assert isinstance(inputs["other"], MessageTextInput)


def test_schema_to_langflow_inputs_list_of_nullable_enum_items():
    schema = {
        "type": "object",
        "properties": {
            "tags": {"type": "array", "items": {"anyOf": [{"type": "string", "enum": ["a", "b"]}, {"type": "null"}]}},
        },
        "required": ["tags"],
    }
    model = create_input_schema_from_json_schema(schema)
    inputs = {inp.name: inp for inp in schema_to_langflow_inputs(model)}

    assert isinstance(inputs["tags"], MessageTextInput)
    assert inputs["tags"].is_list is True
    assert inputs["tags"].track_in_telemetry is False


def test_resolve_input_type_unwraps_typing_union_literal():
    # Python 3.11 produces typing.Union for Literal[...] | None rather than types.UnionType.
    lf_cls, is_list, options = _resolve_input_type(Union[Literal["a", "b"], None], required=False)  # noqa: UP007
    assert lf_cls is DropdownInput
    assert is_list is False
    assert options == ["a", "b"]
