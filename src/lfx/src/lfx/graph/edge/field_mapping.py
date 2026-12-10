"""Map one field of an upstream structured output into a downstream input.

An edge normally hands its target the whole value of one upstream output. An edge
whose ``data`` carries a ``fieldMapping`` still connects that output to that
input, but at run time it reads one field out of the value (for example
``payload.data.from`` from a trigger event) and hands the target only that field,
converted to the input's type::

    "data": {
        "sourceHandle": {...},
        "targetHandle": {...},
        "fieldMapping": {"version": 1, "path": ["payload", "data", "from"], "onMissing": "error"},
    }

The path is a list of object keys (strings) and list indexes (integers; a
negative index counts from the end). It is never parsed from dotted text, so a
key that contains a dot or a space is unambiguous. No sample value is stored: the
field is read from the live upstream value on every run.

Resolution happens here, in the engine, rather than in each component, because a
saved flow carries its own frozen copy of every component's code.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd
from pydantic import BaseModel as PydanticBaseModel
from pydantic import ConfigDict, Field, ValidationError, field_validator

from lfx.helpers.base_model import BaseModel
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.serialization.serialization import serialize

if TYPE_CHECKING:
    from lfx.graph.edge.base import Edge
    from lfx.graph.edge.schema import FieldMappingDict
    from lfx.graph.vertex.base import Vertex

#: Key of the mapping inside ``edge["data"]``, beside ``sourceHandle`` and ``targetHandle``.
FIELD_MAPPING_KEY = "fieldMapping"
#: The only mapping format this engine reads. A later format bumps it.
FIELD_MAPPING_VERSION = 1
MAX_FIELD_PATH_SEGMENTS = 32

ON_MISSING_ERROR = "error"
ON_MISSING_DEFAULT = "default"

#: Output types whose values have fields to map.
STRUCTURED_OUTPUT_TYPES = frozenset({"Data", "JSON", "DataFrame", "Table"})
_JSON_INPUT_TYPES = frozenset({"Data", "JSON"})
_TABLE_INPUT_TYPES = frozenset({"DataFrame", "Table"})
_MESSAGE_INPUT_TYPES = frozenset({"Message"})
#: Field types that never take a mapped value, even when they declare a JSON or Table handle.
_UNMAPPABLE_FIELD_TYPES = frozenset(
    {"auth", "code", "connect", "connection_ref", "file", "mcp", "model", "mustache", "prompt", "tools"}
)

_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*", re.ASCII)
_INTEGER_TEXT = re.compile(r"[+-]?\d+", re.ASCII)
_NUMBER_TEXT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", re.ASCII)
_MAX_LISTED_FIELDS = 10
_MAX_SHOWN_TEXT = 40

# What each kind of input expects, as error messages put it: "expected a whole number, got text `abc`".
_EXPECTS_INTEGER = "a whole number"
_EXPECTS_NUMBER = "a number"
_EXPECTS_BOOLEAN = "true or false"
_EXPECTS_TABLE = "a list of objects"


class FieldMappingError(ValueError):
    """A field mapping that is malformed, does not fit its edge, or cannot be resolved in this run."""


class FieldMappingTargetKind(str, Enum):
    """How a mapped value is converted for the input that receives it."""

    TEXT = "text"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    JSON = "json"
    TABLE = "table"
    #: Only for a handle that also accepts JSON or a Table; see ``choose_target_kind``.
    MESSAGE = "message"


_SCALAR_KINDS = {
    "str": FieldMappingTargetKind.TEXT,
    "int": FieldMappingTargetKind.INTEGER,
    "float": FieldMappingTargetKind.NUMBER,
    "bool": FieldMappingTargetKind.BOOLEAN,
}


class FieldMapping(BaseModel):
    """The ``fieldMapping`` object stored on an edge."""

    model_config = ConfigDict(populate_by_name=True, frozen=True, extra="ignore")

    version: int = FIELD_MAPPING_VERSION
    path: tuple[str | int, ...]
    on_missing: Literal["error", "default"] = Field(default=ON_MISSING_ERROR, alias="onMissing")

    @field_validator("version", mode="before")
    @classmethod
    def _check_version(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            msg = "version must be a positive whole number"
            raise ValueError(msg)
        if value > FIELD_MAPPING_VERSION:
            msg = (
                f"it uses field mapping version {value}, and this version of Langflow reads only "
                f"version {FIELD_MAPPING_VERSION}. Update Langflow to run this flow"
            )
            raise ValueError(msg)
        return value

    @field_validator("path", mode="before")
    @classmethod
    def _check_path(cls, value: Any) -> tuple[str | int, ...]:
        if not isinstance(value, list | tuple):
            msg = "path must be a list of keys and indexes"
            raise ValueError(msg)  # noqa: TRY004
        if not value:
            msg = "path is empty"
            raise ValueError(msg)
        if len(value) > MAX_FIELD_PATH_SEGMENTS:
            msg = f"path has {len(value)} segments, and the limit is {MAX_FIELD_PATH_SEGMENTS}"
            raise ValueError(msg)
        for segment in value:
            if isinstance(segment, bool) or not isinstance(segment, str | int):
                msg = f"path segment {segment!r} is neither a key (text) nor an index (whole number)"
                raise ValueError(msg)  # noqa: TRY004
        return tuple(value)

    @field_validator("on_missing", mode="before")
    @classmethod
    def _check_on_missing(cls, value: Any) -> str:
        if value not in {ON_MISSING_ERROR, ON_MISSING_DEFAULT}:
            msg = f'onMissing must be "{ON_MISSING_ERROR}" or "{ON_MISSING_DEFAULT}", not {value!r}'
            raise ValueError(msg)
        return value

    @property
    def display_path(self) -> str:
        return format_field_path(self.path)

    def to_dict(self) -> FieldMappingDict:
        return {"version": self.version, "path": list(self.path), "onMissing": self.on_missing}


def parse_field_mapping(raw: Any) -> FieldMapping:
    """Validate a stored ``fieldMapping`` object.

    Raises:
        FieldMappingError: The object is malformed; the message says what is wrong.
    """
    if not isinstance(raw, Mapping):
        msg = "it is not an object"
        raise FieldMappingError(msg)
    try:
        return FieldMapping.model_validate(raw)
    except ValidationError as exc:
        raise FieldMappingError(_first_validation_problem(exc)) from None


def _first_validation_problem(exc: ValidationError) -> str:
    error = exc.errors()[0]
    if error.get("type") == "missing":
        return f"it has no {'.'.join(str(part) for part in error.get('loc', ()))}"
    return str(error.get("msg", "it is not valid")).removeprefix("Value error, ")


def format_field_path(path: Sequence[str | int]) -> str:
    """Format a path for display, for example ``payload.items[0].id``.

    Keys that are not plain identifiers use bracket notation with a quoted key,
    such as ``headers["x-id"]``, so every display reads back to one location. This
    matches ``formatValuePath`` in the frontend.
    """
    text = ""
    for segment in path:
        if isinstance(segment, int):
            text += f"[{segment}]"
        elif _IDENTIFIER.fullmatch(segment):
            text += f".{segment}" if text else segment
        else:
            text += f"[{json.dumps(segment, ensure_ascii=False)}]"
    return text


# ---------------------------------------------------------------------------
# Eligibility
# ---------------------------------------------------------------------------


def is_structured_output(output_types: Sequence[str] | None) -> bool:
    """True when an output with these types has fields to map (JSON or Table)."""
    return any(output_type in STRUCTURED_OUTPUT_TYPES for output_type in output_types or ())


def _classify_target(
    field: Mapping[str, Any] | None, *, node_tool_mode: bool
) -> tuple[tuple[FieldMappingTargetKind, ...], str | None]:
    if not isinstance(field, Mapping):
        return (), "it is not an input of that component"
    reason = None
    field_type = field.get("type")
    input_types = set(field.get("input_types") or ())
    if field.get("password"):
        reason = "it is a secret field"
    elif field.get("list"):
        reason = "it takes a list of values"
    elif field.get("advanced"):
        reason = "it is an advanced setting"
    elif field.get("tool_mode") and node_tool_mode:
        reason = "the component is in tool mode, so an agent fills this field"
    elif "Tool" in input_types:
        reason = "it takes tools"
    elif isinstance(field.get("options"), list):
        reason = "it is a dropdown"
    if reason:
        return (), reason

    if field_type in _SCALAR_KINDS:
        # The scalar type wins: a text field that also accepts JSON receives text.
        return (_SCALAR_KINDS[field_type],), None
    if field_type not in _UNMAPPABLE_FIELD_TYPES and input_types & (_JSON_INPUT_TYPES | _TABLE_INPUT_TYPES):
        accepted = (
            (FieldMappingTargetKind.JSON, _JSON_INPUT_TYPES),
            (FieldMappingTargetKind.TABLE, _TABLE_INPUT_TYPES),
            (FieldMappingTargetKind.MESSAGE, _MESSAGE_INPUT_TYPES),
        )
        return tuple(kind for kind, types in accepted if input_types & types), None
    return (), f"a {field_type or 'untyped'} field cannot receive a mapped value"


def mapping_target_kinds(
    field: Mapping[str, Any] | None, *, node_tool_mode: bool = False
) -> tuple[FieldMappingTargetKind, ...]:
    """The kinds of value this template field accepts, or an empty tuple when it is not mappable.

    A text, number, or true or false field accepts one kind. A field with a handle
    accepts every kind among JSON, Table, and Message that its ``input_types``
    name, and ``choose_target_kind`` picks one for each value.
    """
    kinds, _ = _classify_target(field, node_tool_mode=node_tool_mode)
    return kinds


def mapping_target_problem(field: Mapping[str, Any] | None, *, node_tool_mode: bool = False) -> str | None:
    """Why this template field cannot receive a mapped value, or None when it can."""
    _, reason = _classify_target(field, node_tool_mode=node_tool_mode)
    return reason


def mapping_loop_problem(
    output: Mapping[str, Any] | None, target_handle: Mapping[str, Any] | str | None, *, output_label: str
) -> str | None:
    """Why a loop would skip a mapping on this edge, or None.

    A Loop hands each item to its loop body, and collects each result from the
    body, without reading those two edges, so a mapping on them would never run.
    Every other edge into or out of a component in a loop resolves its mapping
    like any edge, in ``ComponentVertex._get_result``.

    Args:
        output: The source output's metadata, as in ``vertex.outputs``.
        target_handle: The edge's stored target handle. A loop feedback edge
            names the loop's output (``name``) instead of an input field.
        output_label: The output's name for the message.
    """
    if isinstance(target_handle, Mapping) and "name" in target_handle:
        return (
            "the connection feeds a result back into a loop, which collects it directly, "
            "so a mapping there would be skipped"
        )
    if isinstance(output, Mapping) and output.get("allows_loop"):
        return (
            f"the {output_label} output feeds a loop body, which receives each item directly, "
            "so a mapping there would be skipped"
        )
    return None


def mapping_fallback_problem(field: Mapping[str, Any] | None, mapping: FieldMapping) -> str | None:
    """Why ``mapping`` can't fall back to this field's saved value, or None when it can.

    A field with an incoming edge never loads its global variable, so falling back
    to a saved variable would hand the component the variable's name as text.
    """
    if mapping.on_missing != ON_MISSING_DEFAULT or not isinstance(field, Mapping):
        return None
    if field.get("load_from_db") and field.get("value"):
        return (
            "its saved value is a global variable, and a mapping can't fall back to a global variable. "
            "Choose to stop with an error when the field is missing"
        )
    return None


def field_label(template: Mapping[str, Any], field_name: str | None) -> str:
    """The display name of a template field, falling back to its name."""
    field = template.get(field_name) if field_name else None
    label = field.get("display_name") if isinstance(field, Mapping) else None
    return str(label or field_name or "an input")


# ---------------------------------------------------------------------------
# Reading a path
# ---------------------------------------------------------------------------


def normalize_structured_value(value: Any) -> Any:
    """Return a value the way the canvas shows a component's output.

    ``Data`` and ``Message`` become their ``data`` dict, a ``DataFrame`` becomes a
    list of row dicts, and any other pydantic model becomes its ``model_dump()``.
    Paths picked from a recorded output therefore line up with run-time values.
    """
    if isinstance(value, Data):
        return value.data
    if isinstance(value, pd.DataFrame):
        return [serialize(row) for row in value.to_dict(orient="records")]
    if isinstance(value, PydanticBaseModel):
        return value.model_dump()
    return value


@dataclass(frozen=True)
class FieldLookup:
    """The result of reading a path.

    When ``found`` is False, ``stopped_at`` is the deepest path that could be
    read, ``container`` is the value there, and ``segment`` is the key or index
    that it did not have.
    """

    found: bool
    value: Any = None
    stopped_at: tuple[str | int, ...] = ()
    container: Any = None
    segment: str | int | None = None


def lookup_field(value: Any, path: Sequence[str | int]) -> FieldLookup:
    """Read ``path`` from ``value``.

    A string segment reads a key of an object and an integer segment reads an
    item of a list. Any other combination, an absent key, or an index out of
    range means the field is missing.
    """
    current = normalize_structured_value(value)
    for depth, segment in enumerate(path):
        has_key = isinstance(segment, str) and isinstance(current, Mapping) and segment in current
        has_item = (
            isinstance(segment, int) and isinstance(current, list | tuple) and -len(current) <= segment < len(current)
        )
        if not (has_key or has_item):
            return FieldLookup(found=False, stopped_at=tuple(path[:depth]), container=current, segment=segment)
        current = normalize_structured_value(current[segment])
    return FieldLookup(found=True, value=current)


# ---------------------------------------------------------------------------
# Converting a value for its input
# ---------------------------------------------------------------------------


class IncompatibleValueError(ValueError):
    """The mapped field holds a value the target input cannot take."""

    def __init__(self, expected: str, value: Any) -> None:
        self.expected = expected
        self.value = value
        super().__init__(f"expected {expected}, got {describe_value(value)}")


def _to_plain(value: Any) -> Any:
    """Turn a value into JSON-shaped Python: dicts, lists, text, numbers, booleans, and None."""
    value = normalize_structured_value(value)
    if isinstance(value, Mapping):
        return {key: _to_plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_to_plain(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, str | bool | int):
        return value
    return serialize(value)


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float | Mapping | list):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    return str(value)


def _parse_number_text(text: str) -> int | float | None:
    text = text.strip()
    if _INTEGER_TEXT.fullmatch(text):
        return int(text)
    if _NUMBER_TEXT.fullmatch(text):
        number = float(text)
        return number if math.isfinite(number) else None
    return None


def _as_integer(value: Any) -> int:
    number = _parse_number_text(value) if isinstance(value, str) else value
    if isinstance(number, int) and not isinstance(number, bool):
        return number
    if isinstance(number, float) and math.isfinite(number) and number.is_integer():
        return int(number)
    raise IncompatibleValueError(_EXPECTS_INTEGER, value)


def _as_number(value: Any) -> float:
    number = _parse_number_text(value) if isinstance(value, str) else value
    if isinstance(number, int | float) and not isinstance(number, bool):
        try:
            converted = float(number)
        except OverflowError:
            converted = math.inf
        if math.isfinite(converted):
            return converted
    raise IncompatibleValueError(_EXPECTS_NUMBER, value)


def _as_boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise IncompatibleValueError(_EXPECTS_BOOLEAN, value)


def _is_rows(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(row, dict) for row in value)


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, str | int | float | bool)


def choose_target_kind(value: Any, kinds: Sequence[FieldMappingTargetKind]) -> FieldMappingTargetKind:
    """Pick the kind ``value`` becomes, among the kinds its input accepts.

    A field with one kind always gets that kind. Otherwise the value's shape
    decides: a list of objects (an empty list included) becomes a Table, an object
    becomes JSON, and text, a number, true or false, or null becomes a Message,
    each only when the input accepts that kind. Any other value becomes JSON as
    ``{"result": value}`` when the input accepts JSON, or else Message text.

    Raises:
        ValueError: ``kinds`` is empty, so the field is not mappable.
    """
    if not kinds:
        msg = "the field accepts no mapped value"
        raise ValueError(msg)
    if len(kinds) == 1:
        return kinds[0]
    plain = _to_plain(value)
    if FieldMappingTargetKind.TABLE in kinds and _is_rows(plain):
        return FieldMappingTargetKind.TABLE
    if FieldMappingTargetKind.JSON in kinds and isinstance(plain, dict):
        return FieldMappingTargetKind.JSON
    if FieldMappingTargetKind.MESSAGE in kinds and _is_scalar(plain):
        return FieldMappingTargetKind.MESSAGE
    for fallback in (FieldMappingTargetKind.JSON, FieldMappingTargetKind.MESSAGE):
        if fallback in kinds:
            return fallback
    return kinds[0]


def convert_mapped_value(value: Any, kind: FieldMappingTargetKind, *, input_type: str | None = None) -> Any:
    """Convert the value read from a path for an input of the given kind.

    Raises:
        IncompatibleValueError: The value cannot become that kind.
    """
    plain = _to_plain(value)
    if kind is FieldMappingTargetKind.TEXT or kind is FieldMappingTargetKind.MESSAGE:
        text = _as_text(plain)
        if kind is FieldMappingTargetKind.MESSAGE or input_type == "MessageInput":
            from lfx.schema.message import Message

            return Message.model_validate({"text": text})
        return text
    if kind is FieldMappingTargetKind.INTEGER:
        return _as_integer(plain)
    if kind is FieldMappingTargetKind.NUMBER:
        return _as_number(plain)
    if kind is FieldMappingTargetKind.BOOLEAN:
        return _as_boolean(plain)
    if kind is FieldMappingTargetKind.JSON:
        return Data(data=plain if isinstance(plain, dict) else {"result": plain})
    if _is_rows(plain):
        return DataFrame(data=plain)
    raise IncompatibleValueError(_EXPECTS_TABLE, plain)


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------


def _shorten(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _MAX_SHOWN_TEXT else f"{text[: _MAX_SHOWN_TEXT - 3]}..."


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def describe_value(value: Any) -> str:
    """A short phrase for a value in an error message, such as ``text `abc```."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return f"`{'true' if value else 'false'}`"
    if isinstance(value, int | float):
        return f"the number `{value}`"
    if isinstance(value, str):
        return f"text `{_shorten(value)}`" if value else "empty text"
    if isinstance(value, list | tuple):
        return f"a list of {_plural(len(value), 'item')}" if value else "an empty list"
    if isinstance(value, Mapping):
        return "an object" if value else "an empty object"
    return f"a value of type {type(value).__name__}"


def _describe_kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a true or false value"
    if isinstance(value, int | float):
        return "a number"
    if isinstance(value, str):
        return "text"
    return f"a value of type {type(value).__name__}"


def _key_phrase(key: str) -> str:
    return f"`{key}`" if _IDENTIFIER.fullmatch(key) else json.dumps(key, ensure_ascii=False)


def _fields_present(container: Mapping[str, Any]) -> str:
    keys = [str(key) for key in container]
    shown = ", ".join(keys[:_MAX_LISTED_FIELDS])
    if len(keys) > _MAX_LISTED_FIELDS:
        shown += f", and {len(keys) - _MAX_LISTED_FIELDS} more"
    return f"Fields present: {shown}."


def explain_missing_field(lookup: FieldLookup) -> str:
    """Say where a path stopped in this run's value, for example "`payload.data` has no field `from`"."""
    location = f"`{format_field_path(lookup.stopped_at)}`" if lookup.stopped_at else "the output"
    container = lookup.container
    segment = lookup.segment
    wanted = f"field {_key_phrase(segment)}" if isinstance(segment, str) else f"item [{segment}]"
    if isinstance(container, Mapping):
        if not container:
            return f"{location} has no {wanted}; it is empty."
        if isinstance(segment, str):
            return f"{location} has no {wanted}. {_fields_present(container)}"
        return f"{location} is an object, so it has no {wanted}. {_fields_present(container)}"
    if isinstance(container, list | tuple):
        if isinstance(segment, str):
            example = format_field_path((*lookup.stopped_at, 0, segment))
            return f"{location} is a list, so it has no {wanted}. Choose an item first, such as `{example}`."
        if not container:
            return f"{location} is an empty list, so there is no {wanted}."
        return f"{location} has {_plural(len(container), 'item')}, so there is no {wanted}."
    return f"{location} is {_describe_kind(container)}, so it has no {wanted}."


# ---------------------------------------------------------------------------
# Resolving an edge's mapping during a run
# ---------------------------------------------------------------------------


def _is_trigger_vertex(vertex: Vertex) -> bool:
    from lfx.base.triggers.base import TRIGGER_EVENT_FIELD

    template = vertex.data.get("node", {}).get("template", {})
    return isinstance(template, Mapping) and TRIGGER_EVENT_FIELD in template


def apply_field_mapping(value: Any, edge: Edge, *, source: Vertex, target: Vertex) -> Any:
    """Read the edge's mapped field from ``value``, the live upstream output, for ``target``.

    Returns the converted value, or the target field's saved value when the field
    is missing and the mapping says to use it.

    Raises:
        FieldMappingError: The field is missing (and the mapping says to stop), or
            its value cannot be converted for the input.
    """
    mapping = edge.field_mapping
    if mapping is None:
        return value
    field_name = edge.target_param or ""
    template = target.data.get("node", {}).get("template", {})
    label = field_label(template, field_name)
    subject = f"`{mapping.display_path}` from {source.display_name} into {label} on {target.display_name}"

    lookup = lookup_field(value, mapping.path)
    if not lookup.found:
        if mapping.on_missing == ON_MISSING_DEFAULT:
            notice = (
                f"`{mapping.display_path}` was not in the output of {source.display_name}, "
                f"so {label} used its saved value. {explain_missing_field(lookup)}"
            )
            logger.warning(notice)
            _log_on_component(target, notice)
            return target.get_value_from_template_dict(field_name)
        if not lookup.stopped_at and lookup.container == {} and _is_trigger_vertex(source):
            reason = (
                f"In this run, {source.display_name} has no trigger event, because the run was not started "
                "by the trigger. Run the flow from its trigger, or with a captured event, to read this field."
            )
        else:
            reason = f"In this run, {explain_missing_field(lookup)}"
        msg = f"Could not map {subject}. {reason}"
        raise FieldMappingError(msg)

    field = template.get(field_name) if field_name else None
    kinds, problem = _classify_target(field, node_tool_mode=bool(target.data.get("node", {}).get("tool_mode")))
    if not kinds or not isinstance(field, Mapping):
        msg = f"Could not map {subject}: {problem}."
        raise FieldMappingError(msg)
    input_type = field.get("_input_type")
    try:
        kind = choose_target_kind(lookup.value, kinds)
        return convert_mapped_value(lookup.value, kind, input_type=input_type)
    except IncompatibleValueError as exc:
        # The value comes from the source's raw output, not its masked results, so
        # mask the secrets it tracks before quoting any of it.
        msg = f"Could not map {subject}: expected {exc.expected}, got {_describe_masked(exc.value, source)}."
        raise FieldMappingError(msg) from None


def _describe_masked(value: Any, source: Vertex) -> str:
    """Describe a value for an error message with the source component's tracked secrets masked.

    The whole value is masked before ``describe_value`` shortens it, so a long
    secret can't slip through as a shortened prefix.
    """
    sanitize = getattr(getattr(source, "custom_component", None), "_sanitize_secret_values", None)
    if not callable(sanitize):
        return describe_value(value)
    try:
        return describe_value(sanitize(value))
    except Exception:  # noqa: BLE001
        logger.debug("Could not mask secrets in a field mapping message", exc_info=True)
        return _describe_kind(value)


def _log_on_component(vertex: Vertex, message: str) -> None:
    """Add a notice to the component's own log, which the canvas shows with its output."""
    component = getattr(vertex, "custom_component", None)
    log = getattr(component, "log", None)
    if not callable(log):
        return
    try:
        log(message, name="Field mapping")
    except Exception:  # noqa: BLE001
        logger.debug("Could not add the field mapping notice to the component log", exc_info=True)
