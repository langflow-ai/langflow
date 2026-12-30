"""The field mapping model, path reading, eligibility, and conversion rules.

The eligibility and conversion tables here are the run-time contract. When the
canvas gains its own copy of these rules, keep the two case lists in step.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest
from lfx.graph.edge.field_mapping import (
    MAX_FIELD_PATH_SEGMENTS,
    FieldMapping,
    FieldMappingError,
    FieldMappingTargetKind,
    IncompatibleValueError,
    choose_target_kind,
    convert_mapped_value,
    explain_missing_field,
    format_field_path,
    is_structured_output,
    lookup_field,
    mapping_target_kinds,
    mapping_target_problem,
    normalize_structured_value,
    parse_field_mapping,
)
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message

TEXT = FieldMappingTargetKind.TEXT
INTEGER = FieldMappingTargetKind.INTEGER
NUMBER = FieldMappingTargetKind.NUMBER
BOOLEAN = FieldMappingTargetKind.BOOLEAN
JSON_KIND = FieldMappingTargetKind.JSON
TABLE = FieldMappingTargetKind.TABLE
MESSAGE = FieldMappingTargetKind.MESSAGE


class TestModel:
    def test_parses_the_stored_shape_and_dumps_it_back(self):
        raw = {"version": 1, "path": ["payload", "items", -1, "id"], "onMissing": "default"}

        mapping = parse_field_mapping(raw)

        assert mapping.path == ("payload", "items", -1, "id")
        assert mapping.on_missing == "default"
        assert mapping.to_dict() == raw

    def test_defaults_to_version_1_and_stopping_on_a_missing_field(self):
        mapping = parse_field_mapping({"path": ["a"]})

        assert mapping.version == 1
        assert mapping.on_missing == "error"

    def test_ignores_keys_it_does_not_know(self):
        assert parse_field_mapping({"path": ["a"], "label": "A"}) == FieldMapping(path=("a",))

    def test_is_hashable_and_compares_by_value(self):
        first = parse_field_mapping({"path": ["a", 0]})
        second = parse_field_mapping({"path": ["a", 0], "onMissing": "error"})

        assert first == second
        assert hash(first) == hash(second)
        assert first != parse_field_mapping({"path": ["a", "0"]})

    @pytest.mark.parametrize(
        ("raw", "reason"),
        [
            ("payload.data", "it is not an object"),
            ({}, "it has no path"),
            ({"path": []}, "path is empty"),
            ({"path": "payload.data"}, "path must be a list of keys and indexes"),
            ({"path": ["a"] * (MAX_FIELD_PATH_SEGMENTS + 1)}, "path has 33 segments, and the limit is 32"),
            ({"path": ["a", True]}, "path segment True is neither a key"),
            ({"path": ["a", 1.5]}, "path segment 1.5 is neither a key"),
            ({"path": ["a", None]}, "path segment None is neither a key"),
            ({"path": ["a"], "onMissing": "skip"}, 'onMissing must be "error" or "default"'),
            ({"path": ["a"], "version": 2}, "version 2, and this version of Langflow reads only version 1"),
            ({"path": ["a"], "version": 0}, "version must be a positive whole number"),
            ({"path": ["a"], "version": "1"}, "version must be a positive whole number"),
        ],
    )
    def test_rejects_malformed_mappings_with_a_reason(self, raw, reason):
        with pytest.raises(FieldMappingError) as excinfo:
            parse_field_mapping(raw)

        assert reason in str(excinfo.value)

    def test_accepts_the_longest_allowed_path(self):
        assert len(parse_field_mapping({"path": ["a"] * MAX_FIELD_PATH_SEGMENTS}).path) == MAX_FIELD_PATH_SEGMENTS


@pytest.mark.parametrize(
    ("path", "display"),
    [
        (["payload", "data", "from"], "payload.data.from"),
        (["payload", "items", 0, "id"], "payload.items[0].id"),
        (["items", -1], "items[-1]"),
        (["payload", "first name"], 'payload["first name"]'),
        (["headers", "x-id"], 'headers["x-id"]'),
        (["a.b"], '["a.b"]'),
        (["0"], '["0"]'),
        ([0], "[0]"),
        (["$ref", "_x1"], "$ref._x1"),
        (["", "café"], '[""]["café"]'),
    ],
)
def test_format_field_path_matches_the_canvas(path, display):
    assert format_field_path(path) == display


class TestNormalize:
    def test_data_and_message_become_their_data_dict(self):
        assert normalize_structured_value(Data(data={"a": 1})) == {"a": 1}
        assert normalize_structured_value(Message(text="hi"))["text"] == "hi"

    def test_a_dataframe_becomes_plain_rows(self):
        frame = DataFrame([{"id": 1, "score": 0.5}, {"id": 2, "score": float("nan")}])

        rows = normalize_structured_value(frame)

        assert rows == [{"id": 1, "score": 0.5}, {"id": 2, "score": None}]
        assert type(rows[0]["id"]) is int

    def test_plain_dicts_lists_and_scalars_pass_through(self):
        value = {"a": [1, 2]}
        assert normalize_structured_value(value) is value
        assert normalize_structured_value("text") == "text"


class TestLookup:
    EVENT = Data(
        data={
            "payload": {
                "data": {"from": "+15551234", "first name": "Ada", "a.b": "dotted", "0": "zero key"},
                "items": [{"id": "first"}, {"id": "last"}],
                "nested": Data(data={"inner": "value"}),
                "empty": None,
            }
        }
    )

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            (["payload", "data", "from"], "+15551234"),
            (["payload", "data", "first name"], "Ada"),
            (["payload", "data", "a.b"], "dotted"),
            (["payload", "data", "0"], "zero key"),
            (["payload", "items", 0, "id"], "first"),
            (["payload", "items", -1, "id"], "last"),
            (["payload", "items", -2, "id"], "first"),
            (["payload", "nested", "inner"], "value"),
            (["payload", "empty"], None),
        ],
    )
    def test_reads_keys_and_indexes(self, path, expected):
        lookup = lookup_field(self.EVENT, path)

        assert lookup.found
        assert lookup.value == expected

    @pytest.mark.parametrize(
        ("path", "stopped_at", "segment"),
        [
            (["payload", "data", "to"], ("payload", "data"), "to"),
            (["payload", "items", 2], ("payload", "items"), 2),
            (["payload", "items", -3], ("payload", "items"), -3),
            (["payload", "items", "id"], ("payload", "items"), "id"),
            (["payload", "data", 0], ("payload", "data"), 0),
            (["payload", "data", "from", "x"], ("payload", "data", "from"), "x"),
            (["payload", "data", "from", 0], ("payload", "data", "from"), 0),
            (["payload", "empty", "x"], ("payload", "empty"), "x"),
            (["missing"], (), "missing"),
        ],
    )
    def test_reports_where_a_missing_path_stopped(self, path, stopped_at, segment):
        lookup = lookup_field(self.EVENT, path)

        assert not lookup.found
        assert lookup.stopped_at == stopped_at
        assert lookup.segment == segment

    def test_reads_rows_of_a_table_output(self):
        frame = DataFrame([{"id": 1}, {"id": 2}])

        assert lookup_field(frame, [1, "id"]).value == 2


class TestExplainMissing:
    def _explain(self, value, path):
        return explain_missing_field(lookup_field(value, path))

    def test_absent_key_lists_the_fields_present(self):
        value = {"payload": {"data": {"id": 1, "status": "sent", "timestamp": 3}}}

        assert self._explain(value, ["payload", "data", "from"]) == (
            "`payload.data` has no field `from`. Fields present: id, status, timestamp."
        )

    def test_long_field_lists_are_shortened(self):
        value = {f"k{index}": index for index in range(12)}

        assert self._explain(value, ["x"]).endswith("k8, k9, and 2 more.")

    def test_empty_object_at_the_root(self):
        assert self._explain({}, ["payload"]) == "the output has no field `payload`; it is empty."

    def test_key_that_needs_quoting(self):
        assert self._explain({"a": 1}, ["first name"]) == 'the output has no field "first name". Fields present: a.'

    def test_index_out_of_range(self):
        assert self._explain({"items": [1, 2]}, ["items", 5]) == "`items` has 2 items, so there is no item [5]."
        assert self._explain({"items": [1]}, ["items", 1]) == "`items` has 1 item, so there is no item [1]."
        assert self._explain({"items": []}, ["items", 0]) == "`items` is an empty list, so there is no item [0]."

    def test_key_on_a_list_suggests_an_item(self):
        assert self._explain({"items": [{"id": 1}]}, ["items", "id"]) == (
            "`items` is a list, so it has no field `id`. Choose an item first, such as `items[0].id`."
        )

    def test_index_on_an_object(self):
        assert self._explain({"data": {"id": 1}}, ["data", 0]) == (
            "`data` is an object, so it has no item [0]. Fields present: id."
        )

    @pytest.mark.parametrize(
        ("leaf", "phrase"),
        [("abc", "text"), (3, "a number"), (True, "a true or false value"), (None, "null")],
    )
    def test_reading_into_a_scalar(self, leaf, phrase):
        assert self._explain({"x": leaf}, ["x", "y"]) == f"`x` is {phrase}, so it has no field `y`."


# --- Eligibility ------------------------------------------------------------------------------
# (template field, node in tool mode, the kinds it accepts; empty when it is not mappable)
ELIGIBILITY_CASES = [
    pytest.param({"type": "str", "_input_type": "StrInput"}, False, (TEXT,), id="StrInput"),
    pytest.param(
        {"type": "str", "_input_type": "MessageTextInput", "input_types": ["Message"]}, False, (TEXT,), id="msg"
    ),
    pytest.param({"type": "str", "_input_type": "MultilineInput", "input_types": ["Message"]}, False, (TEXT,), id="ml"),
    pytest.param({"type": "str", "_input_type": "MessageInput", "input_types": ["Message"]}, False, (TEXT,), id="mi"),
    pytest.param({"type": "str", "input_types": ["Message"]}, False, (TEXT,), id="prompt-variable"),
    # The scalar type wins over the handle's types.
    pytest.param({"type": "str", "input_types": ["Message", "Data"]}, False, (TEXT,), id="str-accepts-data"),
    pytest.param({"type": "int", "_input_type": "IntInput"}, False, (INTEGER,), id="IntInput"),
    pytest.param({"type": "float", "_input_type": "FloatInput"}, False, (NUMBER,), id="FloatInput"),
    pytest.param({"type": "bool", "_input_type": "BoolInput"}, False, (BOOLEAN,), id="BoolInput"),
    pytest.param({"type": "other", "input_types": ["Data", "JSON"]}, False, (JSON_KIND,), id="JSONInput"),
    pytest.param({"type": "other", "input_types": ["JSON"]}, False, (JSON_KIND,), id="JSON-only"),
    pytest.param({"type": "other", "input_types": ["DataFrame", "Table"]}, False, (TABLE,), id="DataFrameInput"),
    pytest.param({"type": "table", "input_types": ["DataFrame", "Table"]}, False, (TABLE,), id="TableInput"),
    # Handles that take several kinds: Parser, Loop, Chat Output, Type Convert, Save File, Split Text.
    pytest.param(
        {"type": "other", "input_types": ["DataFrame", "Table", "Data", "JSON"]},
        False,
        (JSON_KIND, TABLE),
        id="parser",
    ),
    pytest.param(
        {"type": "other", "input_types": ["DataFrame", "Table", "Data", "Message"]},
        False,
        (JSON_KIND, TABLE, MESSAGE),
        id="loop",
    ),
    pytest.param(
        {"type": "other", "input_types": ["Data", "JSON", "DataFrame", "Table", "Message"]},
        False,
        (JSON_KIND, TABLE, MESSAGE),
        id="chat-output",
    ),
    pytest.param({"type": "other", "input_types": ["Data", "Message"]}, False, (JSON_KIND, MESSAGE), id="json-msg"),
    pytest.param({"type": "str", "tool_mode": True}, False, (TEXT,), id="tool-mode-field-on-normal-node"),
    pytest.param({"type": "str", "load_from_db": True}, False, (TEXT,), id="global-variable-field"),
    # Never mappable
    pytest.param({"type": "str", "password": True}, False, (), id="secret"),
    pytest.param({"type": "str", "list": True}, False, (), id="list"),
    pytest.param({"type": "int", "list": True}, False, (), id="int-list"),
    pytest.param({"type": "str", "advanced": True}, False, (), id="advanced"),
    pytest.param({"type": "str", "tool_mode": True}, True, (), id="tool-mode"),
    pytest.param({"type": "str", "options": ["a", "b"]}, False, (), id="dropdown"),
    pytest.param({"type": "str", "options": []}, False, (), id="empty-dropdown"),
    pytest.param({"type": "other", "input_types": ["Tool"]}, False, (), id="tools-handle"),
    pytest.param({"type": "tools"}, False, (), id="tools"),
    pytest.param({"type": "file", "input_types": ["Data"]}, False, (), id="file"),
    pytest.param({"type": "code"}, False, (), id="code"),
    pytest.param({"type": "model", "input_types": ["LanguageModel"]}, False, (), id="model"),
    pytest.param({"type": "connection_ref"}, False, (), id="connection-ref"),
    pytest.param({"type": "auth"}, False, (), id="auth"),
    pytest.param({"type": "prompt", "input_types": ["Data"]}, False, (), id="prompt"),
    pytest.param({"type": "mustache", "input_types": ["Data"]}, False, (), id="mustache"),
    pytest.param({"type": "mcp", "input_types": ["Data"]}, False, (), id="mcp"),
    pytest.param({"type": "connect", "input_types": ["Data"]}, False, (), id="connect"),
    pytest.param({"type": "dict"}, False, (), id="dict"),
    pytest.param({"type": "other", "input_types": ["Message"]}, False, (), id="message-handle"),
    pytest.param({"type": "other", "input_types": ["LanguageModel"]}, False, (), id="model-handle"),
    pytest.param(None, False, (), id="no-such-field"),
]


@pytest.mark.parametrize(("field", "node_tool_mode", "kinds"), ELIGIBILITY_CASES)
def test_target_eligibility(field, node_tool_mode, kinds):
    assert mapping_target_kinds(field, node_tool_mode=node_tool_mode) == kinds
    problem = mapping_target_problem(field, node_tool_mode=node_tool_mode)
    assert (problem is None) == bool(kinds)


@pytest.mark.parametrize(
    ("field", "node_tool_mode", "reason"),
    [
        ({"type": "str", "password": True}, False, "it is a secret field"),
        ({"type": "str", "list": True}, False, "it takes a list of values"),
        ({"type": "str", "advanced": True}, False, "it is an advanced setting"),
        ({"type": "str", "tool_mode": True}, True, "the component is in tool mode, so an agent fills this field"),
        ({"type": "str", "options": ["a"]}, False, "it is a dropdown"),
        ({"type": "other", "input_types": ["Tool"]}, False, "it takes tools"),
        ({"type": "file"}, False, "a file field cannot receive a mapped value"),
        (None, False, "it is not an input of that component"),
    ],
)
def test_target_problem_says_why(field, node_tool_mode, reason):
    assert mapping_target_problem(field, node_tool_mode=node_tool_mode) == reason


@pytest.mark.parametrize(
    ("output_types", "expected"),
    [
        (["JSON"], True),
        (["Data"], True),
        (["Table"], True),
        (["DataFrame"], True),
        (["Message", "Data"], True),
        (["Message"], False),
        (["LanguageModel"], False),
        ([], False),
        (None, False),
    ],
)
def test_structured_outputs(output_types, expected):
    assert is_structured_output(output_types) is expected


# --- Conversion -------------------------------------------------------------------------------
CONVERSION_CASES = [
    # Text: strings pass; numbers and booleans become JSON text; null becomes ""; objects and lists compact JSON.
    pytest.param("+15551234", TEXT, "+15551234", id="text-string"),
    pytest.param(3, TEXT, "3", id="text-int"),
    pytest.param(2.5, TEXT, "2.5", id="text-float"),
    pytest.param(True, TEXT, "true", id="text-true"),
    pytest.param(False, TEXT, "false", id="text-false"),
    pytest.param(None, TEXT, "", id="text-null"),
    pytest.param({"a": 1, "b": [1, "x"]}, TEXT, '{"a":1,"b":[1,"x"]}', id="text-object"),
    pytest.param([1, 2], TEXT, "[1,2]", id="text-list"),
    pytest.param({"name": "Zoë"}, TEXT, '{"name":"Zoë"}', id="text-unicode"),
    # Integer: integers pass, whole floats and numeric text convert.
    pytest.param(42, INTEGER, 42, id="int-int"),
    pytest.param(-3, INTEGER, -3, id="int-negative"),
    pytest.param(4.0, INTEGER, 4, id="int-whole-float"),
    pytest.param("42", INTEGER, 42, id="int-text"),
    pytest.param(" 42 ", INTEGER, 42, id="int-padded-text"),
    pytest.param("1e3", INTEGER, 1000, id="int-exponent-text"),
    pytest.param("7.0", INTEGER, 7, id="int-whole-decimal-text"),
    # Number: integers and floats pass, numeric text parses.
    pytest.param(2.5, NUMBER, 2.5, id="number-float"),
    pytest.param(3, NUMBER, 3.0, id="number-int"),
    pytest.param("2.5", NUMBER, 2.5, id="number-text"),
    pytest.param("-.5", NUMBER, -0.5, id="number-leading-dot"),
    # Boolean: booleans pass, "true"/"false" text in any case converts.
    pytest.param(True, BOOLEAN, True, id="bool-true"),
    pytest.param(False, BOOLEAN, False, id="bool-false"),
    pytest.param("TRUE", BOOLEAN, True, id="bool-text-upper"),
    pytest.param(" false ", BOOLEAN, False, id="bool-text-padded"),
]


@pytest.mark.parametrize(("value", "kind", "expected"), CONVERSION_CASES)
def test_conversion(value, kind, expected):
    converted = convert_mapped_value(value, kind)

    assert converted == expected
    assert type(converted) is type(expected)


INCOMPATIBLE_CASES = [
    pytest.param(True, INTEGER, "expected a whole number, got `true`", id="int-bool"),
    pytest.param(2.5, INTEGER, "expected a whole number, got the number `2.5`", id="int-fraction"),
    pytest.param("abc", INTEGER, "expected a whole number, got text `abc`", id="int-text"),
    pytest.param("2.5", INTEGER, "expected a whole number, got text `2.5`", id="int-fraction-text"),
    pytest.param("", INTEGER, "expected a whole number, got empty text", id="int-empty"),
    pytest.param("1_000", INTEGER, "expected a whole number, got text `1_000`", id="int-underscore"),
    pytest.param(None, INTEGER, "expected a whole number, got null", id="int-null"),
    pytest.param({"a": 1}, INTEGER, "expected a whole number, got an object", id="int-object"),
    pytest.param(False, NUMBER, "expected a number, got `false`", id="number-bool"),
    pytest.param("nan", NUMBER, "expected a number, got text `nan`", id="number-nan-text"),
    pytest.param("1e999", NUMBER, "expected a number, got text `1e999`", id="number-overflow-text"),
    pytest.param(float("inf"), NUMBER, "expected a number, got null", id="number-infinity"),
    pytest.param([1], NUMBER, "expected a number, got a list of 1 item", id="number-list"),
    pytest.param("yes", BOOLEAN, "expected true or false, got text `yes`", id="bool-yes"),
    pytest.param(1, BOOLEAN, "expected true or false, got the number `1`", id="bool-one"),
    pytest.param(None, BOOLEAN, "expected true or false, got null", id="bool-null"),
    pytest.param({"a": 1}, TABLE, "expected a list of objects, got an object", id="table-object"),
    pytest.param([1, 2], TABLE, "expected a list of objects, got a list of 2 items", id="table-scalars"),
    pytest.param("x" * 60, TABLE, "got text `" + "x" * 37 + "...`", id="long-text-is-shortened"),
]


@pytest.mark.parametrize(("value", "kind", "message"), INCOMPATIBLE_CASES)
def test_incompatible_values(value, kind, message):
    with pytest.raises(IncompatibleValueError) as excinfo:
        convert_mapped_value(value, kind)

    assert message in str(excinfo.value)


# --- Choosing a kind by the value's shape ----------------------------------------------------
# (kinds the input accepts, value read from the path, kind the value becomes)
SHAPE_CASES = [
    # A list of objects becomes a Table when the input takes one.
    pytest.param((JSON_KIND, TABLE), [{"n": "a"}, {"n": "b"}], TABLE, id="parser-rows"),
    pytest.param((JSON_KIND, TABLE, MESSAGE), [{"n": "a"}], TABLE, id="loop-rows"),
    pytest.param((JSON_KIND, TABLE, MESSAGE), [], TABLE, id="empty-list-is-an-empty-table"),
    pytest.param((JSON_KIND, MESSAGE), [{"n": "a"}], JSON_KIND, id="rows-without-a-table-are-wrapped"),
    # An object becomes JSON.
    pytest.param((JSON_KIND, TABLE, MESSAGE), {"a": 1}, JSON_KIND, id="object"),
    # Text, a number, true or false, and null become a Message when the input takes one.
    pytest.param((JSON_KIND, TABLE, MESSAGE), "hello", MESSAGE, id="text-to-message"),
    pytest.param((JSON_KIND, TABLE, MESSAGE), 3, MESSAGE, id="number-to-message"),
    pytest.param((JSON_KIND, TABLE, MESSAGE), True, MESSAGE, id="bool-to-message"),
    pytest.param((JSON_KIND, TABLE, MESSAGE), None, MESSAGE, id="null-to-message"),
    # Anything else falls back to JSON as {"result": value}, or else to Message text.
    pytest.param((JSON_KIND, TABLE), "hello", JSON_KIND, id="text-without-a-message-is-wrapped"),
    pytest.param((JSON_KIND, TABLE, MESSAGE), [1, 2], JSON_KIND, id="scalar-list-is-wrapped"),
    pytest.param((TABLE, MESSAGE), {"a": 1}, MESSAGE, id="object-without-json-is-text"),
    # A field with one kind always gets it.
    pytest.param((TABLE,), "hello", TABLE, id="table-only"),
    pytest.param((JSON_KIND,), [{"n": "a"}], JSON_KIND, id="json-only"),
    pytest.param((TEXT,), {"a": 1}, TEXT, id="text-field"),
]


@pytest.mark.parametrize(("kinds", "value", "kind"), SHAPE_CASES)
def test_choose_target_kind_by_shape(kinds, value, kind):
    assert choose_target_kind(value, kinds) is kind


def test_choose_target_kind_reads_models_by_their_shape():
    kinds = (JSON_KIND, TABLE, MESSAGE)

    assert choose_target_kind(DataFrame([{"n": "a"}]), kinds) is TABLE
    assert choose_target_kind(Data(data={"n": "a"}), kinds) is JSON_KIND


def test_choose_target_kind_needs_a_kind():
    with pytest.raises(ValueError, match="accepts no mapped value"):
        choose_target_kind("x", ())


class TestStructuredConversion:
    def test_message_input_gets_a_message(self):
        converted = convert_mapped_value(12, TEXT, input_type="MessageInput")

        assert isinstance(converted, Message)
        assert converted.text == "12"

    @pytest.mark.parametrize(
        ("value", "text"),
        [("hello", "hello"), (3, "3"), (False, "false"), (None, ""), ({"a": 1}, '{"a":1}')],
    )
    def test_message_kind_gets_a_message_with_the_text(self, value, text):
        converted = convert_mapped_value(value, MESSAGE)

        assert isinstance(converted, Message)
        assert converted.text == text

    def test_object_into_json_input_becomes_data(self):
        converted = convert_mapped_value({"id": 1}, JSON_KIND)

        assert isinstance(converted, Data)
        assert converted.data == {"id": 1}

    @pytest.mark.parametrize("value", ["text", 3, None, [1, 2]])
    def test_non_object_into_json_input_is_wrapped_as_result(self, value):
        assert convert_mapped_value(value, JSON_KIND).data == {"result": value}

    def test_list_of_objects_into_table_input_becomes_a_dataframe(self):
        converted = convert_mapped_value([{"id": 1}, Data(data={"id": 2})], TABLE)

        assert isinstance(converted, DataFrame)
        assert converted.to_dict(orient="records") == [{"id": 1}, {"id": 2}]

    def test_empty_list_into_table_input_is_an_empty_table(self):
        converted = convert_mapped_value([], TABLE)

        assert isinstance(converted, DataFrame)
        assert converted.empty

    def test_nested_models_and_non_json_values_become_plain_json(self):
        when = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        value = {"inner": Data(data={"n": np.int64(3)}), "when": when, "score": float("nan")}

        text = convert_mapped_value(value, TEXT)
        data = convert_mapped_value(value, JSON_KIND)

        assert text.startswith('{"inner":{"n":3},"when":"2026-01-02')
        assert text.endswith(',"score":null}')
        assert data.data["inner"] == {"n": 3}
        assert data.data["score"] is None

    def test_numpy_numbers_from_a_table_convert(self):
        frame = pd.DataFrame([{"count": np.int64(5), "ratio": np.float64(0.25)}])
        row = lookup_field(DataFrame(frame), [0]).value

        assert convert_mapped_value(row["count"], INTEGER) == 5
        assert math.isclose(convert_mapped_value(row["ratio"], NUMBER), 0.25)
