"""Tool groups an operator turns on with ``LANGFLOW_MCP_TOOLSETS``.

The value is a comma-separated list of group names, ``default`` (builder and
core), ``all``, or ``read``: every tool of any group that only reads. Each tool's
group lives in ``TOOL_META``. Groups are fixed when the server starts, so the tool
list never changes during a session.
"""

from __future__ import annotations

from lfx.mcp.tool_meta import TOOL_META

TOOLSETS_ENV_VAR = "LANGFLOW_MCP_TOOLSETS"
TOOLSETS = ("builder", "core", "data", "automation", "evals", "access")
DEFAULT_TOOLSETS = frozenset({"builder", "core"})
# Not a group of its own: it serves the tools of every group that change nothing.
READ_ONLY = "read"
# Without an API key, a session needs login whatever groups it serves.
ALWAYS_SERVED = frozenset({"login"})


class ToolsetError(ValueError):
    """``LANGFLOW_MCP_TOOLSETS`` names a group that does not exist."""


def parse_toolsets(raw: str | None) -> frozenset[str]:
    """Return the selected groups; an empty value means ``default``."""
    names = [name.strip().lower() for name in (raw or "").split(",") if name.strip()]
    if not names:
        return DEFAULT_TOOLSETS
    selected: set[str] = set()
    unknown: list[str] = []
    for name in names:
        if name == "all":
            selected.update(TOOLSETS)
        elif name == "default":
            selected.update(DEFAULT_TOOLSETS)
        elif name in TOOLSETS or name == READ_ONLY:
            selected.add(name)
        else:
            unknown.append(name)
    if unknown:
        msg = (
            f"{TOOLSETS_ENV_VAR}: unknown toolset(s) {unknown}. Valid: default, all, {READ_ONLY}, {', '.join(TOOLSETS)}"
        )
        raise ToolsetError(msg)
    return frozenset(selected)


def tools_outside(selected: frozenset[str]) -> set[str]:
    """Names of the tools whose group is not selected, unless ``read`` serves them; ``login`` is always served."""
    reads = READ_ONLY in selected
    return {
        name
        for name, meta in TOOL_META.items()
        if meta.toolset not in selected and not (reads and meta.read_only) and name not in ALWAYS_SERVED
    }
