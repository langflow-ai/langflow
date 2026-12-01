"""The legacy Google Serper API component builds its tool from the module-level query schema."""

from __future__ import annotations

import pytest
from langchain_core.tools import StructuredTool
from lfx.components.tools.google_serper_api import GoogleSerperAPIComponent, QuerySchema
from pydantic import ValidationError


def test_should_build_tool_with_query_schema():
    tool = GoogleSerperAPIComponent(serper_api_key="k", query="q").build_tool()

    assert isinstance(tool, StructuredTool)
    assert tool.args_schema is QuerySchema
    assert set(tool.args) == {"query", "query_type", "k", "query_params"}


def test_should_reject_tool_call_without_query():
    tool = GoogleSerperAPIComponent(serper_api_key="k", query="q").build_tool()

    with pytest.raises(ValidationError):
        tool.invoke({"k": 2})
