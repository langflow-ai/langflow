"""Unit tests for MCP argument normalization with Literal enum schemas."""

from typing import Literal

import pytest
from lfx.base.mcp import util
from lfx.schema.json_schema import create_input_schema_from_json_schema
from pydantic import BaseModel, ValidationError


def test_normalize_integer_enum_converts_string_and_rejects_bool():
    class Schema(BaseModel):
        retries: Literal[1, 2, 3]

    normalized = util._normalize_arguments_for_mcp({"retries": "2"}, Schema, "test_tool")
    assert normalized["retries"] == 2
    assert Schema.model_validate(normalized).retries == 2

    with pytest.raises(ValueError, match="expects integer"):
        util._normalize_arguments_for_mcp({"retries": True}, Schema, "test_tool")

    with pytest.raises(ValueError, match="expects integer"):
        util._normalize_arguments_for_mcp({"retries": False}, Schema, "test_tool")

    out_of_range = util._normalize_arguments_for_mcp({"retries": "9"}, Schema, "test_tool")
    with pytest.raises(ValidationError):
        Schema.model_validate(out_of_range)


def test_normalize_boolean_enum_converts_string():
    class Schema(BaseModel):
        flag: Literal[True, False]

    normalized_true = util._normalize_arguments_for_mcp({"flag": "true"}, Schema, "test_tool")
    assert normalized_true["flag"] is True
    assert Schema.model_validate(normalized_true).flag is True

    normalized_false = util._normalize_arguments_for_mcp({"flag": "false"}, Schema, "test_tool")
    assert normalized_false["flag"] is False
    assert Schema.model_validate(normalized_false).flag is False


def test_normalize_nullable_literal_preserves_none():
    class Schema(BaseModel):
        status: Literal["open", None]  # noqa: PYI061

    normalized = util._normalize_arguments_for_mcp({"status": None}, Schema, "test_tool")
    assert normalized["status"] is None
    assert Schema.model_validate(normalized).status is None


def test_normalize_required_nullable_str_still_maps_none_to_empty():
    class Schema(BaseModel):
        name: str | None

    normalized = util._normalize_arguments_for_mcp({"name": None}, Schema, "test_tool")
    assert normalized["name"] == ""


NULLABLE_ENUM_SCHEMA = {
    "type": "object",
    "properties": {"status": {"anyOf": [{"type": "string", "enum": ["open", "closed"]}, {"type": "null"}]}},
    "required": ["status"],
}


def test_normalize_nullable_literal_union_preserves_none():
    schema = create_input_schema_from_json_schema(NULLABLE_ENUM_SCHEMA)

    normalized = util._normalize_arguments_for_mcp({"status": None}, schema, "test_tool")
    assert normalized["status"] is None
    assert schema.model_validate(normalized).status is None


class _RecordingClient:
    def __init__(self):
        self.calls: list[dict] = []

    async def run_tool(self, tool_name, arguments):  # noqa: ARG002
        self.calls.append(arguments)


async def _call(tool, use_async, **kwargs):
    if use_async:
        await tool(**kwargs)
    else:
        tool(**kwargs)


@pytest.mark.parametrize("use_async", [True, False])
async def test_tool_wrappers_send_explicit_null_for_nullable_enum(use_async):
    schema = create_input_schema_from_json_schema(NULLABLE_ENUM_SCHEMA)
    client = _RecordingClient()
    factory = util.create_tool_coroutine if use_async else util.create_tool_func
    tool = factory("set_status", schema, client)

    await _call(tool, use_async, status=None)

    # The explicit null reaches the server as a present key, not omitted and not rewritten to "".
    assert client.calls == [{"status": None}]


@pytest.mark.parametrize("use_async", [True, False])
async def test_tool_wrappers_still_omit_unset_optional_fields(use_async):
    schema = create_input_schema_from_json_schema(
        {
            "type": "object",
            "properties": {
                "status": {"anyOf": [{"type": "string", "enum": ["open", "closed"]}, {"type": "null"}]},
                "note": {"type": "string"},
            },
            "required": [],
        }
    )
    client = _RecordingClient()
    factory = util.create_tool_coroutine if use_async else util.create_tool_func
    tool = factory("set_status", schema, client)

    await _call(tool, use_async)

    assert client.calls == [{}]


@pytest.mark.parametrize("use_async", [True, False])
async def test_tool_wrappers_convert_numeric_strings_in_enum_arrays(use_async):
    schema = create_input_schema_from_json_schema(
        {
            "type": "object",
            "properties": {"values": {"type": "array", "items": {"type": "integer", "enum": [1, 2]}}},
            "required": ["values"],
        }
    )
    client = _RecordingClient()
    factory = util.create_tool_coroutine if use_async else util.create_tool_func
    tool = factory("pick", schema, client)

    await _call(tool, use_async, values='["2"]')
    assert client.calls == [{"values": [2]}]

    with pytest.raises(ValueError, match="Invalid input"):
        await _call(tool, use_async, values='["3"]')
