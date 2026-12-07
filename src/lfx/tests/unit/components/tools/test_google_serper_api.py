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


@pytest.mark.parametrize("tool_input", ["q", {"query": "q"}], ids=["string", "dict"])
def test_should_request_schema_default_result_count_when_tool_call_omits_k(monkeypatch, tool_input):
    component = GoogleSerperAPIComponent(serper_api_key="k", query="q")
    requested_k = []

    class _Wrapper:
        def results(self, query):
            return {"organic": [], "query": query}

    monkeypatch.setattr(component, "_build_wrapper", lambda k, *_args: requested_k.append(k) or _Wrapper())

    component.build_tool().invoke(tool_input)

    assert requested_k == [QuerySchema.model_fields["k"].default]
