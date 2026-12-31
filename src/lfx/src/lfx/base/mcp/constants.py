import re

MAX_MCP_SERVER_NAME_LENGTH = 30
MAX_MCP_TOOL_NAME_LENGTH = 30

GLOBAL_VARIABLE_PLACEHOLDER_PATTERN = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_\-]*)\s*\}\}")

# Set on an MCP server value that a tweak supplied, in place of the one stored in the flow.
# An approved deploy activates variables for the stored server only.
MCP_SERVER_SET_BY_TWEAK = "__set_by_tweak"
