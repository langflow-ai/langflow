"""Platform tools for the general Langflow chat (the "New chat" agent).

The assistant's own toolkit edits one canvas. In the general chat it also needs
to act on the platform -- list the user's flows and agents, give an agent a
persona, schedule runs -- which is exactly what the Langflow MCP toolkit does.
These tools wrap those MCP tool functions so the assistant and external MCP
clients share one implementation.

Each call goes through the REST API on a loopback client that carries the
*caller's own* credentials (the same client the HTTP MCP transport builds), so
authorization is enforced by the API on every operation and no tool touches the
database directly. Without a bound client the tools are simply not offered:
falling back to lfx's shared client would act as whoever the process is.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from langchain_core.tools import StructuredTool
from langchain_core.tools.base import create_schema_from_function
from lfx.mcp import server as lfx_mcp_server

if TYPE_CHECKING:
    from collections.abc import Callable

    from lfx.mcp.client import LangflowClient

#: MCP tools the general chat may call. Canvas editing stays with the
#: assistant's own tools; flow deletion and raw component edits are left out on
#: purpose so a chat turn cannot silently destroy work.
PLATFORM_TOOL_NAMES: tuple[str, ...] = (
    "list_flows",
    "list_agents",
    "set_agent_profile",
    "list_schedules",
    "create_schedule",
    "update_schedule",
    "delete_schedule",
    "run_schedule_now",
)

current_platform_client: ContextVar[LangflowClient | None] = ContextVar("current_platform_client", default=None)


def _wrap(name: str, fn: Callable[..., Any], client: LangflowClient) -> StructuredTool:
    async def call(**kwargs: Any) -> Any:
        async with lfx_mcp_server.client_scope(client):
            return await fn(**kwargs)

    return StructuredTool.from_function(
        coroutine=call,
        name=name,
        description=(fn.__doc__ or name).strip(),
        args_schema=create_schema_from_function(f"{name}_args", fn),
    )


def build_platform_tools(*, exclude: set[str] | None = None) -> list[StructuredTool]:
    """Platform tools bound to the current caller, or ``[]`` when none is bound."""
    client = current_platform_client.get()
    if client is None:
        return []
    tool_map = lfx_mcp_server._get_tool_map()  # noqa: SLF001 - the batch map is the toolkit's registry
    taken = exclude or set()
    return [_wrap(name, tool_map[name], client) for name in PLATFORM_TOOL_NAMES if name not in taken]
