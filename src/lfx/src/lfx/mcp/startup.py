"""Decide once, before the stdio server starts, which tools it lists.

The tool list must not change during a session, so features the Langflow server
has turned off are removed up front. When the server cannot be reached, every
tool stays listed and a call to a disabled feature fails with a clear message.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import httpx

from lfx.log.logger import logger
from lfx.mcp.tools.evals import EVAL_TOOLS
from lfx.mcp.toolsets import parse_toolsets, tools_outside

if TYPE_CHECKING:
    from collections.abc import Callable

    from mcp.server.fastmcp import FastMCP

_CONFIG_TIMEOUT_SECONDS = 5.0


def fetch_server_config() -> dict[str, Any] | None:
    """Read ``GET /api/v1/config`` from the configured server, or None when it is unreachable."""
    server_url = os.environ.get("LANGFLOW_SERVER_URL", "http://localhost:7860").rstrip("/")
    headers = {"x-api-key": key} if (key := os.environ.get("LANGFLOW_API_KEY")) else {}
    try:
        response = httpx.get(f"{server_url}/api/v1/config", headers=headers, timeout=_CONFIG_TIMEOUT_SECONDS)
        response.raise_for_status()
        config = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("lfx-mcp: server config unavailable at startup: %s", type(exc).__name__)
        return None
    return config if isinstance(config, dict) else None


def disabled_feature_tools(config: dict[str, Any] | None) -> set[str]:
    """Tools whose server feature is off; nothing when the config is unknown."""
    flags = (config or {}).get("feature_flags") or {}
    return set(EVAL_TOOLS) if flags.get("evals") is False else set()


def remove_tools(server: FastMCP, names: set[str]) -> None:
    for name in sorted(names):
        server.remove_tool(name)


def hidden_tools(
    raw_toolsets: str | None,
    fetch_config: Callable[[], dict[str, Any] | None] = fetch_server_config,
    *,
    api_key: str | None = None,
) -> set[str]:
    """Tools to remove: those outside the selected toolsets, and eval tools when evals are off.

    ``login`` is removed too when an API key signs in. Raises ``ToolsetError`` for an
    unknown toolset name. The server is only asked for its config when an eval tool
    would otherwise be served.
    """
    hidden = tools_outside(parse_toolsets(raw_toolsets))
    if api_key and api_key.strip():
        # The key already signs in; a served login would let the agent swap it for guessed credentials.
        hidden.add("login")
    if not set(EVAL_TOOLS) <= hidden:
        hidden |= disabled_feature_tools(fetch_config())
    return hidden
