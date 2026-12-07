"""The reviewed AgenticLoop flow: a While Loop whose Last Message is the Agent's answer, run as the Agent's loop."""

from langchain_core.runnables import RunnableLambda

from lfx.base.agents.context_messages import messages_to_table
from lfx.base.agents.events import AgentPausedError
from lfx.base.agents.loop_rows import HARNESS_LOOP_KEY, LC_MESSAGE, row_to_message
from lfx.base.agents.loop_runtime import LOOP_APPROVAL_UNSUPPORTED, HarnessLoopRuntime
from lfx.graph.checkpoint.nested import NestedRunPaused, pausable_parent
from lfx.graph.exceptions import NestedHITLUnsupportedError
from lfx.projects.bindings import FlowBinding, FlowSourceChangedError, check_required_inputs, flow_revision
from lfx.projects.context import AGENT_CONTEXT
from lfx.projects.invocation import ReviewedFlowRunner

LOOP_OUTPUT = "last_message"


def loop_outputs(data: dict) -> list[dict]:
    """The Last Message outputs of the While Loops the flow's one Agent Context reaches, when they feed a node.

    Agent Context brings the Agent's turn, so a loop it does not reach would run without the user's input. An output
    nothing reads is never built.
    """
    sources = [node for node in data.get("nodes", []) if node.get("data", {}).get("type") == "AgentContext"]
    if len(sources) != 1:
        msg = "A loop flow needs one Agent Context connected to a While Loop whose Last Message feeds a node."
        raise ValueError(msg)
    check_required_inputs(data)
    reachable = {sources[0]["id"]}
    for _ in data.get("nodes", []):
        reachable.update(edge["target"] for edge in data.get("edges", []) if edge.get("source") in reachable)
    fed = {
        (edge.get("source"), edge.get("data", {}).get("sourceHandle", {}).get("name")) for edge in data.get("edges", [])
    }
    return [
        {
            "node_id": node["id"],
            "output_name": LOOP_OUTPUT,
            "display_name": f"{node['data'].get('node', {}).get('display_name', node['id'])} · Last Message",
        }
        for node in data.get("nodes", [])
        if node.get("data", {}).get("type") == "WhileLoopComponent"
        and node["id"] in reachable
        and (node["id"], LOOP_OUTPUT) in fed
    ]


def validate_loop_binding(data: dict, binding: FlowBinding) -> None:
    if not any(
        output["node_id"] == binding.node_id and output["output_name"] == binding.output_name
        for output in loop_outputs(data)
    ):
        msg = "Connect Agent Context to a While Loop, its Last Message output to a Chat Output, and bind it."
        raise ValueError(msg)
    if flow_revision(data) != binding.revision:
        msg = "The loop flow changed. Review it and update its binding before running."
        raise FlowSourceChangedError(msg)


def loop_flow_runnable(
    component, binding: FlowBinding, *, llm, tools: list, system_prompt: str, middleware: list
) -> RunnableLambda:
    """The Agent's loop as a runnable for `run_agent` to stream: the reviewed loop flow, run quiet.

    The flow gets the turn `run_agent` built (`state["messages"]`) through Agent Context. Its blocks make their calls
    through a HarnessLoopRuntime built here from the Agent's middleware. It is built inside the streamed run and makes
    its calls in that context, so every harness control applies, the tools run under the Agent's scopes, and the chat
    shows one Agent message. The flow's Last Message is the answer, and `finish()` then runs the after-agent hooks.

    The flow runs nested, and its While Loop is the one vertex whose decision it carries: a tool approval that
    Execute Tool asks for pauses the Agent's run, and any other decision in the flow is refused. The pause raises
    AgentPausedError, so neither `finish()` nor the complete message runs, and on resume the flow continues where
    it paused. When the Agent's run cannot pause, the "ask" policy, which asks before every tool call, is refused
    here, before any model call.
    """
    from lfx.components.models_and_agents.agent_helpers.permission_middleware import ToolApprovalMiddleware

    runner = ReviewedFlowRunner(component, validate=validate_loop_binding, label="loop", field_name="agentic_loop")
    if pausable_parent(component) is None and any(
        isinstance(m, ToolApprovalMiddleware) and m.policy == "ask" for m in middleware
    ):
        raise NestedHITLUnsupportedError(LOOP_APPROVAL_UNSUPPORTED)
    savers = component._loop_batch_savers()  # noqa: SLF001

    async def run(state: dict) -> dict:
        runtime = HarnessLoopRuntime(
            model=llm, tools=tools, system_prompt=system_prompt, middleware=middleware, savers=savers
        )
        turn = {"messages": messages_to_table(state["messages"]).to_dict(orient="records")}
        try:
            answer = await runner(
                binding,
                {AGENT_CONTEXT: turn},
                live={HARNESS_LOOP_KEY: runtime},
                quiet=True,
                pausing_vertex=binding.node_id,
            )
        except NestedRunPaused as paused:
            raise AgentPausedError(paused.request) from None
        await runtime.finish()
        # The runtime state carries source evidence and run configurations, as a create_agent result does.
        return {"messages": [row_to_message(answer.data[LC_MESSAGE])], **runtime.state}

    return RunnableLambda(run, name="harness_loop_flow")
