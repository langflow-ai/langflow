"""The assistant toolkit exposes the read-only workspace tools."""

from __future__ import annotations

from langflow.agentic.flows.flow_builder_assistant import build_toolkit


async def test_toolkit_includes_the_workspace_read_tools():
    names = {tool.name for tool in await build_toolkit()}

    assert {"get_flow_trace", "list_flow_versions", "list_models", "list_files", "get_knowledge_base"} <= names
