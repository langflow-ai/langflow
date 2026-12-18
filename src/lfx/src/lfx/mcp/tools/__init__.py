"""Workflow tools around flows: projects, versions, traces, models, variables, files, schedules, evals, access.

``lfx.mcp.server`` imports these modules after it creates the server, so each
module's decorators register its tools on the same FastMCP instance.
"""

# Importing one tool module first must still load the server before the module's
# decorators run: the server imports every tool module itself, in a fixed order.
import lfx.mcp.server  # noqa: F401
