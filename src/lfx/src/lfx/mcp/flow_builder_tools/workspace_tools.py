"""Read-only workspace tools for the assistant: run traces, versions, models, files, knowledge bases.

Each tool calls the same function the MCP server exposes, through the REST API
with the requesting user's own credentials (the route binds a loopback client
for the run). The open flow is the one the assistant was invoked on.
"""

from __future__ import annotations

from typing import Any

from lfx.custom import Component
from lfx.io import DropdownInput, MessageTextInput, Output
from lfx.log.logger import logger
from lfx.schema import Data

from ._state import _current_flow_id_var

_UNAVAILABLE = "This tool needs the Langflow server; it is not available in this context."


def _error(message: str) -> Data:
    return Data(data={"error": message, "text": message})


async def _call(name: str, coroutine_factory) -> Data:
    from lfx.mcp.server import in_http_request
    from lfx.mcp.tools._common import ToolCallError, ToolInputError

    if not in_http_request():
        return _error(_UNAVAILABLE)
    try:
        result: dict[str, Any] = await coroutine_factory()
    except (ToolInputError, ToolCallError) as exc:
        return _error(str(exc))
    except RuntimeError as exc:
        logger.warning("assistant %s failed: %s", name, type(exc).__name__)
        return _error(f"{name} failed: {exc}")
    return Data(data=result)


def _open_flow_id() -> str | None:
    return _current_flow_id_var.get()


class GetFlowTrace(Component):
    display_name = "Get Flow Trace"
    description = (
        "Debug the open flow's runs: each step's status, timing, and error. Defaults to the latest run. "
        "Use when the user asks why a run failed or what a run did."
    )
    icon = "Activity"
    name = "GetFlowTrace"

    inputs = [
        MessageTextInput(
            name="trace_id",
            display_name="Trace ID",
            info="A specific run's trace id; empty for the latest.",
            tool_mode=True,
        ),
        DropdownInput(
            name="detail",
            display_name="Detail",
            options=["concise", "detailed"],
            value="concise",
            info="'detailed' adds clipped inputs and outputs per step.",
            tool_mode=True,
        ),
    ]
    outputs = [Output(name="trace", display_name="Trace", method="get_flow_trace")]

    async def get_flow_trace(self) -> Data:
        flow_id = _open_flow_id()
        if not flow_id:
            return _error("Save the flow first: a run trace belongs to a saved flow.")
        from lfx.mcp.tools.traces import get_flow_trace

        detail = self.detail if self.detail in ("concise", "detailed") else "concise"
        return await _call(
            "get_flow_trace", lambda: get_flow_trace(flow_id, trace_id=self.trace_id or "", detail=detail)
        )


class ListFlowVersions(Component):
    display_name = "List Flow Versions"
    description = "List the open flow's saved versions (checkpoints), newest first."
    icon = "History"
    name = "ListFlowVersions"

    inputs = []
    outputs = [Output(name="versions", display_name="Versions", method="list_flow_versions")]

    async def list_flow_versions(self) -> Data:
        flow_id = _open_flow_id()
        if not flow_id:
            return _error("Save the flow first: versions belong to a saved flow.")
        from lfx.mcp.tools.versions import list_flow_versions

        return await _call("list_flow_versions", lambda: list_flow_versions(flow_id))


class ListModels(Component):
    display_name = "List Models"
    description = (
        "List the language or embedding models the user has configured, grouped by provider. "
        "Use to pick a valid model for a model field or a knowledge base."
    )
    icon = "Bot"
    name = "ListModels"

    inputs = [
        DropdownInput(
            name="model_type",
            display_name="Model Type",
            options=["llm", "embeddings"],
            value="llm",
            info="'llm' for language models, 'embeddings' for embedding models.",
            tool_mode=True,
        ),
    ]
    outputs = [Output(name="models", display_name="Models", method="list_models")]

    async def list_models(self) -> Data:
        from lfx.mcp.tools.catalog import list_models

        model_type = self.model_type if self.model_type in ("llm", "embeddings") else "llm"
        return await _call("list_models", lambda: list_models(model_type=model_type))


class ListFiles(Component):
    display_name = "List Files"
    description = "List files the user uploaded to Langflow (the Files page), newest first."
    icon = "File"
    name = "ListFiles"

    inputs = [
        MessageTextInput(
            name="query", display_name="Query", info="Text the file name must contain; empty for all.", tool_mode=True
        ),
    ]
    outputs = [Output(name="files", display_name="Files", method="list_files")]

    async def list_files(self) -> Data:
        from lfx.mcp.tools.files import list_files

        return await _call("list_files", lambda: list_files(query=self.query or ""))


class GetKnowledgeBase(Component):
    display_name = "Get Knowledge Base"
    description = "Get a knowledge base's status, size, embedding model, and latest ingestion run."
    icon = "Database"
    name = "GetKnowledgeBase"

    inputs = [
        MessageTextInput(
            name="kb_name",
            display_name="Knowledge Base",
            info="The knowledge base name, as set on a Knowledge component.",
            required=True,
            tool_mode=True,
        ),
    ]
    outputs = [Output(name="knowledge_base", display_name="Knowledge Base", method="get_knowledge_base")]

    async def get_knowledge_base(self) -> Data:
        from lfx.mcp.tools.knowledge import get_knowledge_base

        return await _call("get_knowledge_base", lambda: get_knowledge_base(self.kb_name or ""))
