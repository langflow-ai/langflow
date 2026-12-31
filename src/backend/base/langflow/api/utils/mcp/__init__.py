"""MCP utilities for Langflow."""

from langflow.api.utils.mcp.config_utils import (
    auto_configure_starter_projects_mcp,
    communicate_or_kill,
    get_composer_streamable_http_url,
    get_project_local_sse_url,
    get_project_local_streamable_http_url,
    get_project_sse_url,
    get_project_streamable_http_url,
    get_url_by_os,
    project_mcp_server_name_candidates,
)

__all__ = [
    "auto_configure_starter_projects_mcp",
    "communicate_or_kill",
    "get_composer_streamable_http_url",
    "get_project_local_sse_url",
    "get_project_local_streamable_http_url",
    "get_project_sse_url",
    "get_project_streamable_http_url",
    "get_url_by_os",
    "project_mcp_server_name_candidates",
]
