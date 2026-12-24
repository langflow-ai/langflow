"""Unit tests for MCP argument normalization with Literal enum schemas."""

from typing import Literal

import pytest
from lfx.base.mcp import util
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
