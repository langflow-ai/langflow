"""Entry point for the Langflow MCP server.

Usage:
    python -m lfx.mcp
    # or via console script:
    lfx-mcp

Environment variables:
    LANGFLOW_SERVER_URL: Langflow server URL (default: http://localhost:7860)
    LANGFLOW_API_KEY: API key for authentication; when set, the server does not serve login
    LANGFLOW_MCP_TOOLSETS: Tool groups to serve: default (builder, core), all, read (the
        tools of every group that only read), or a comma-separated list of builder, core,
        data, automation, evals, access, read
"""

import os

from lfx.mcp.server import mcp
from lfx.mcp.startup import hidden_tools, remove_tools
from lfx.mcp.toolsets import TOOLSETS_ENV_VAR, ToolsetError


def main():
    try:
        hidden = hidden_tools(os.environ.get(TOOLSETS_ENV_VAR), api_key=os.environ.get("LANGFLOW_API_KEY"))
    except ToolsetError as exc:
        raise SystemExit(str(exc)) from exc
    remove_tools(mcp, hidden)
    mcp.run()


if __name__ == "__main__":
    main()
