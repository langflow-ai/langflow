"""The middleware the Agent puts at the model boundary, for every loop that calls a model the way the Agent does."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.components.langchain_utilities.ibm_granite_handler import is_watsonx_model
from lfx.components.models_and_agents.agent_helpers.placeholder_corrective_middleware import (
    WatsonXPlaceholderMiddleware,
)
from lfx.components.models_and_agents.agent_helpers.single_tool_call_middleware import SingleToolCallMiddleware
from lfx.components.models_and_agents.agent_helpers.tool_call_id_middleware import ToolCallIDMiddleware

if TYPE_CHECKING:
    from langchain.agents.middleware import AgentMiddleware


def model_boundary_middleware(llm: Any, *, has_tools: bool) -> list[AgentMiddleware]:
    """The fixes for what `llm` returns, outermost first. They only wrap the model call.

    LangChain accepts missing IDs on AIMessage.tool_calls, but LangGraph's invalid-call path and
    ToolRetryMiddleware both require a string when they construct an error ToolMessage. Normalizing
    them lets either recovery path return the error to the model instead of crashing the flow.

    WatsonX models have two known platform quirks; both still reproduce on the current API, so the
    protections from the legacy `create_granite_agent` path stay:
    1. Multi-tool-call assistant turns are rejected ("This model only supports single tool-calls at
       once!"). Clamp to one per turn.
    2. Tool args occasionally come back as literal placeholder strings (e.g. `<result-from-search>`).
       Re-invoke once with a corrective SystemMessage.
    SingleToolCallMiddleware comes first (outermost) so the clamp is applied to the final response,
    including any corrective re-invoke produced by WatsonXPlaceholderMiddleware.
    """
    middleware: list[AgentMiddleware] = [ToolCallIDMiddleware()] if has_tools else []
    if is_watsonx_model(llm):
        middleware += [SingleToolCallMiddleware(), WatsonXPlaceholderMiddleware()]
    return middleware
