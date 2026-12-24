from types import UnionType
from typing import Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, Field, create_model
from pydantic.fields import PydanticUndefined

from lfx.inputs.input_mixin import FieldTypes
from lfx.inputs.inputs import (
    BoolInput,
    DictInput,
    DropdownInput,
    FloatInput,
    InputTypes,
    IntInput,
    JSONInput,
    MessageTextInput,
    NestedDictInput,
)
from lfx.log.logger import logger
from lfx.schema.dotdict import dotdict

# Maximum number of options to include as enum in tool schemas.
# Dropdowns with more options will use string type with default value instead,
# avoiding token waste when sending tool schemas to LLMs.
MAX_OPTIONS_FOR_TOOL_ENUM = 50

_convert_field_type_to_type: dict[FieldTypes, type] = {
    FieldTypes.TEXT: str,
    FieldTypes.INTEGER: int,
    FieldTypes.FLOAT: float,
    FieldTypes.BOOLEAN: bool,
    FieldTypes.DICT: dict,
    FieldTypes.NESTED_DICT: dict,
    FieldTypes.TABLE: dict,
    FieldTypes.FILE: str,
    FieldTypes.PROMPT: str,
    FieldTypes.CODE: str,
    FieldTypes.OTHER: str,
    FieldTypes.TAB: str,
    FieldTypes.QUERY: str,
}

# Serialized component templates carry frontend field-type identifiers as strings.
# Keep the conversion closed over known identifiers so Pydantic never interprets
# an untrusted string as a ForwardRef during model rebuilding.
_serialized_field_type_to_type: dict[str, type] = {
    FieldTypes.TEXT.value: str,
    FieldTypes.INTEGER.value: int,
    FieldTypes.FLOAT.value: float,
    FieldTypes.BOOLEAN.value: bool,
    "boolean": bool,
    FieldTypes.DICT.value: dict,
    FieldTypes.NESTED_DICT.value: dict,
    FieldTypes.SORTABLE_LIST.value: list,
    FieldTypes.ACTION_PICKER.value: list,
    FieldTypes.DURATION.value: dict,
    FieldTypes.CONNECTION.value: str,
    FieldTypes.CONNECTION_REF.value: str,
    FieldTypes.AUTH.value: dict,
    FieldTypes.FILE.value: str,
    FieldTypes.PROMPT.value: str,
    FieldTypes.MUSTACHE_PROMPT.value: str,
    FieldTypes.CODE.value: str,
    FieldTypes.OTHER.value: str,
    FieldTypes.TABLE.value: dict,
    FieldTypes.LINK.value: str,
    FieldTypes.SLIDER.value: float,
    FieldTypes.TAB.value: str,
    FieldTypes.QUERY.value: str,
    FieldTypes.TOOLS.value: list,
    FieldTypes.MCP.value: dict,
    FieldTypes.MODEL.value: list,
    FieldTypes.DATA_DISPLAY.value: dict,
    FieldTypes.DB_PROVIDER.value: str,
}


_convert_type_to_field_type = {
    str: MessageTextInput,
    int: IntInput,
    float: FloatInput,
    bool: BoolInput,
    dict: DictInput,
    list: MessageTextInput,
}


# Input types assigned to schema-generated inputs so the frontend renders
# connection handles for non-string fields (MCP tools, dynamic Composio tools, etc.).
# Without these, int/float/bool/dict inputs render as UI-only widgets with no
# input port, preventing values from being wired in from other components.
# See https://github.com/langflow-ai/langflow/issues/9424
_SCHEMA_INPUT_TYPES_BY_CLS: dict[type[InputTypes], list[str]] = {
    IntInput: ["Message"],
    FloatInput: ["Message"],
    BoolInput: ["Message"],
    DictInput: ["JSON"],
    NestedDictInput: ["JSON"],
}


def _annotation_has_literal(annotation: Any) -> bool:
    """Return True if a ``Literal`` appears anywhere in the annotation (e.g. ``list[Literal[...]] | None``)."""
    if get_origin(annotation) is Literal:
        return True
    return any(_annotation_has_literal(arg) for arg in get_args(annotation))


def _resolve_input_type(annotation: Any, *, required: bool) -> tuple[type[InputTypes], bool, list[Any] | None]:
    """Resolve a Pydantic annotation into a Langflow input type."""
    ann = annotation

    if isinstance(ann, UnionType) or get_origin(ann) is Union:
        non_none_types = [t for t in get_args(ann) if t is not type(None)]
        if len(non_none_types) == 1:
            ann = non_none_types[0]

    is_list = False

    # Handle unparameterized list (e.g., coming from nullable array schemas)
    # Treat it as a list of strings for input purposes.
    if ann is list:
        is_list = True
        ann = str

    if get_origin(ann) is list:
        is_list = True
        ann = get_args(ann)[0]
        # Unwrap nullable items (e.g. list[Literal[...] | None]) before the Literal check below.
        if isinstance(ann, UnionType) or get_origin(ann) is Union:
            non_none_items = [t for t in get_args(ann) if t is not type(None)]
            if len(non_none_items) == 1:
                ann = non_none_items[0]

    options: list[Any] | None = None
    if get_origin(ann) is Literal:
        literal_args = [a for a in get_args(ann) if a is not None and a is not type(None)]
        if not is_list and literal_args and all(isinstance(a, str) for a in literal_args):
            options = list(literal_args)
            ann = str
        elif literal_args and len({type(a) for a in literal_args}) == 1:
            # DropdownInput.options only accepts list[str]; map homogeneous non-string
            # enums back to their primitive input type so form generation does not abort.
            ann = type(literal_args[0])
        else:
            return MessageTextInput, is_list, options

    if get_origin(ann) is Union:
        non_none = [t for t in get_args(ann) if t is not type(None)]
        if len(non_none) == 1:
            ann = non_none[0]

    if get_origin(ann) is dict:
        ann = dict

    if isinstance(ann, type) and issubclass(ann, BaseModel):
        return NestedDictInput, is_list, options

    if ann is dict and not required:
        return NestedDictInput, is_list, options

    if options is not None:
        return DropdownInput, is_list, options

    if ann is Any:
        return MessageTextInput, is_list, options

    try:
        return _convert_type_to_field_type[ann], is_list, options
    except KeyError as err:
        msg = f"Unsupported field type: {ann}"
        raise TypeError(msg) from err


def _get_langflow_input_default(model_field: Any, input_cls: type[InputTypes]) -> Any:
    """Return a Langflow-safe default value for a Pydantic model field."""
    default = model_field.default
    if default is PydanticUndefined:
        return PydanticUndefined

    if default is None and input_cls is not NestedDictInput:
        return PydanticUndefined

    return default


def _coerce_default_value(value: Any) -> Any:
    """Coerce non-native scalars (e.g. numpy.int64) to native Python types.

    Values may originate from a DB round-trip where integers/floats are
    deserialized as numpy scalars. Pydantic's Field cannot introspect these
    as defaults and raises TypeError. numpy/pandas scalars expose .item() which
    returns the equivalent native Python value.
    """
    if value is None:
        return value
    cls = type(value)
    module = getattr(cls, "__module__", "") or ""
    if not module.startswith(("numpy", "pandas")):
        return value
    item = getattr(value, "item", None)
    if not callable(item):
        return value
    try:
        return item()
    except (TypeError, ValueError, AttributeError):
        return value


def flatten_schema(root_schema: dict[str, Any]) -> dict[str, Any]:
    """Flatten a JSON RPC style schema into a single level JSON Schema.

    If the input schema is already flat (no $defs / $ref / nested objects or arrays)
    the function simply returns the original i.e. a noop.
    """
    defs = root_schema.get("$defs", {})

    # --- Fast path: schema is already flat ---------------------------------
    props = root_schema.get("properties", {})
    if not defs and all("$ref" not in v and v.get("type") not in ("object", "array") for v in props.values()):
        return root_schema
    # -----------------------------------------------------------------------

    flat_props: dict[str, dict[str, Any]] = {}
    required_list: list[str] = []

    def _walk(
        name: str,
        schema: dict[str, Any],
        *,
        inherited_req: bool,
        _visiting_refs: frozenset[str] = frozenset(),
    ) -> None:
        # Resolve $ref while tracking which refs are currently being expanded
        visited: set[str] = set()
        while "$ref" in schema:
            ref_name = schema["$ref"].split("/")[-1]
            if ref_name in _visiting_refs or ref_name in visited:
                logger.warning(
                    "Flattening schema: circular/self-referential $ref '%s' detected, skipping field '%s'",
                    ref_name,
                    name,
                )
                return  # Self-referential schema — stop recursion
            visited.add(ref_name)
            resolved = defs.get(ref_name)
            if resolved is None:
                logger.warning("Flattening schema: definition '%s' not found, skipping field '%s'", ref_name, name)
                return
            schema = resolved
        # Merge newly resolved refs into the visiting set for nested calls
        new_visiting = _visiting_refs | visited

        t = schema.get("type")

        # ── objects ─────────────────────────────────────────────────────────
        if t == "object":
            req_here = set(schema.get("required", []))
            for k, subschema in schema.get("properties", {}).items():
                child_name = f"{name}.{k}" if name else k
                _walk(
                    name=child_name,
                    schema=subschema,
                    inherited_req=inherited_req and k in req_here,
                    _visiting_refs=new_visiting,
                )
            return

        # ── arrays (always recurse into the first item as "[0]") ───────────
        if t == "array":
            items = schema.get("items", {})
            _walk(name=f"{name}[0]", schema=items, inherited_req=inherited_req, _visiting_refs=new_visiting)
            return

        leaf: dict[str, Any] = {
            k: v
            for k, v in schema.items()
            if k
            in (
                "type",
                "description",
                "pattern",
                "format",
                "enum",
                "default",
                "minLength",
                "maxLength",
                "minimum",
                "maximum",
                "exclusiveMinimum",
                "exclusiveMaximum",
                "additionalProperties",
                "examples",
            )
        }
        flat_props[name] = leaf
        if inherited_req:
            required_list.append(name)

    # kick things off at the true root
    root_required = set(root_schema.get("required", []))
    for k, subschema in props.items():
        _walk(k, subschema, inherited_req=k in root_required)

    # build the flattened schema; keep any descriptive metadata
    result: dict[str, Any] = {
        "type": "object",
        "properties": flat_props,
        **{k: v for k, v in root_schema.items() if k not in ("properties", "$defs")},
    }
    if required_list:
        result["required"] = required_list
    return result


def schema_to_langflow_inputs(schema: type[BaseModel]) -> list[InputTypes]:
    inputs: list[InputTypes] = []

    for field_name, model_field in schema.model_fields.items():
        required = model_field.is_required()
        lf_cls, is_list, options = _resolve_input_type(model_field.annotation, required=required)
        input_kwargs: dict[str, Any] = {
            "display_name": model_field.title or field_name.replace("_", " ").title(),
            "name": field_name,
            "info": model_field.description or "",
            "required": required,
        }
        if lf_cls is not DropdownInput:
            input_kwargs["is_list"] = is_list

        default = _get_langflow_input_default(model_field, lf_cls)
        if default is not PydanticUndefined:
            input_kwargs["value"] = default

        if options is not None:
            input_kwargs["options"] = options
        if _annotation_has_literal(model_field.annotation):
            # Enums come from arbitrary external schemas: preserve MessageTextInput's privacy
            # default instead of inheriting the Dropdown/Int/Bool widget's telemetry opt-in.
            input_kwargs["track_in_telemetry"] = False

        handle_input_types = _SCHEMA_INPUT_TYPES_BY_CLS.get(lf_cls)
        if handle_input_types is not None:
            input_kwargs["input_types"] = list(handle_input_types)

        inputs.append(lf_cls(**input_kwargs))

    return inputs


def create_input_schema(inputs: list["InputTypes"]) -> type[BaseModel]:
    if not isinstance(inputs, list):
        msg = "inputs must be a list of Inputs"
        raise TypeError(msg)
    fields = {}
    for input_model in inputs:
        if input_model.field_type == FieldTypes.CONNECTION_REF:
            continue
        is_json_input = isinstance(input_model, JSONInput) and input_model.field_type == FieldTypes.OTHER
        # Create a Pydantic Field for each input field
        field_type = input_model.field_type
        if isinstance(field_type, FieldTypes):
            field_type = _convert_field_type_to_type[field_type]
        else:
            msg = f"Invalid field type: {field_type}"
            raise TypeError(msg)
        if is_json_input:
            field_type = dict
        # Skip enum for large option lists to avoid token waste
        if (
            hasattr(input_model, "options")
            and isinstance(input_model.options, list)
            and input_model.options
            and len(input_model.options) <= MAX_OPTIONS_FOR_TOOL_ENUM
        ):
            field_type = Literal[tuple(input_model.options)]
        if hasattr(input_model, "is_list") and input_model.is_list:
            field_type = list[field_type]  # type: ignore[valid-type]
        if input_model.name:
            name = input_model.name.replace("_", " ").title()
        elif input_model.display_name:
            name = input_model.display_name
        else:
            msg = "Input name or display_name is required"
            raise ValueError(msg)
        field_dict = {
            "title": name,
            "description": input_model.info or "",
        }
        if input_model.required is False:
            default = _coerce_default_value(input_model.value)
            if is_json_input and (default is None or default == ""):
                field_type = field_type | None
                default = None
            field_dict["default"] = default
        pydantic_field = Field(**field_dict)

        fields[input_model.name] = (field_type, pydantic_field)

    # Create and return the InputSchema model
    model = create_model("InputSchema", **fields)
    model.model_rebuild()
    return model


def create_input_schema_from_dict(inputs: list[dotdict], param_key: str | None = None) -> type[BaseModel]:
    if not isinstance(inputs, list):
        msg = "inputs must be a list of Inputs"
        raise TypeError(msg)
    fields = {}
    for input_model in inputs:
        if input_model.type == FieldTypes.CONNECTION_REF.value:
            continue
        is_json_input = input_model.type == FieldTypes.OTHER.value and input_model.get("_input_type") in {
            "JSONInput",
            "DataInput",
        }
        # Create a Pydantic Field for each input field
        try:
            field_type = _serialized_field_type_to_type[input_model.type]
        except (KeyError, TypeError) as err:
            msg = f"Unsupported serialized field type: {input_model.type!r}"
            raise TypeError(msg) from err
        if is_json_input:
            field_type = dict
        # Skip enum for large option lists to avoid token waste
        if (
            hasattr(input_model, "options")
            and isinstance(input_model.options, list)
            and input_model.options
            and len(input_model.options) <= MAX_OPTIONS_FOR_TOOL_ENUM
        ):
            field_type = Literal[tuple(input_model.options)]
        if input_model.get("is_list", input_model.get("list", False)):
            field_type = list[field_type]  # type: ignore[valid-type]
        if input_model.name:
            name = input_model.name.replace("_", " ").title()
        elif input_model.display_name:
            name = input_model.display_name
        else:
            msg = "Input name or display_name is required"
            raise ValueError(msg)
        field_dict = {
            "title": name,
            "description": input_model.info or "",
        }
        if input_model.required is False:
            default = _coerce_default_value(input_model.value)
            if is_json_input and (default is None or default == ""):
                field_type = field_type | None
                default = None
            field_dict["default"] = default
        pydantic_field = Field(**field_dict)

        fields[input_model.name] = (field_type, pydantic_field)

    # Wrap fields in a dictionary with the key as param_key
    if param_key is not None:
        # Create an inner model with the fields
        inner_model = create_model("InnerModel", **fields)

        # Ensure the model is wrapped correctly in a dictionary
        # model = create_model("InputSchema", **{param_key: (inner_model, Field(default=..., description=description))})
        model = create_model("InputSchema", **{param_key: (inner_model, ...)})
    else:
        # Create and return the InputSchema model
        model = create_model("InputSchema", **fields)

    model.model_rebuild()
    return model
