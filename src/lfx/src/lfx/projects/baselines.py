"""Executable starting points for supported, reusable slot contracts."""

from __future__ import annotations

from lfx.projects.builtin_slots import INSTRUCTIONS


def instructions_baseline(initial_value: str | None = None) -> dict:
    """Build a runnable Instructions flow without loading any saved component code."""
    from lfx.base.agents.default_system_prompt import DEFAULT_SYSTEM_PROMPT_TEMPLATE
    from lfx.components.models_and_agents.prompt import PromptComponent
    from lfx.graph.flow_builder import add_component, empty_flow

    component = PromptComponent()
    text = initial_value if initial_value and initial_value.strip() else DEFAULT_SYSTEM_PROMPT_TEMPLATE
    # The form value is literal text. Preserve JSON braces and Agent placeholders
    # through Prompt Template's rendering; users can then add normal prompt variables.
    component.set(template=text.replace("{", "{{").replace("}", "}}"))
    data = component.to_frontend_node()["data"]
    node = data["node"]
    node["template"]["template"]["required"] = True
    flow = empty_flow("Instructions", "Build the instructions the agent receives before each run.")
    add_component(flow, data["type"], {data["type"]: node})
    flow["data"]["nodes"][0]["position"] = {"x": 300, "y": 150}
    flow["data"]["harness_contract"] = {
        "slot": INSTRUCTIONS.name,
        "field_name": "system_prompt",
    }
    return flow


def build_slot_baseline(
    reference: str, initial_value: str | None = None, *, initial_config: dict | None = None
) -> dict:
    """Resolve registered factories only. A reference never imports arbitrary code."""
    from lfx.projects.registry import all_slots

    matches = [slot for slot in all_slots() if slot.default_flow_ref == reference]
    if len(matches) != 1:
        msg = "This contract does not yet provide a working baseline."
        raise ValueError(msg)
    return matches[0].build_baseline(initial_value, initial_config=initial_config)


def hook_baseline() -> dict:
    from lfx.components.models_and_agents.hook import HookComponent
    from lfx.components.models_and_agents.hook_event import HookEventComponent
    from lfx.graph.flow_builder import add_component, add_connection, empty_flow

    flow = empty_flow("Hook", "Observe an invocation, then return a decision to the agent harness.")
    event, hook = HookEventComponent(), HookComponent()
    for component in (event, hook):
        data = component.to_frontend_node()["data"]
        add_component(flow, data["type"], {data["type"]: data["node"]})
    source, target = flow["data"]["nodes"]
    source["position"], target["position"] = {"x": 150, "y": 150}, {"x": 600, "y": 150}
    add_connection(flow, source["id"], "event", target["id"], "event")
    flow["data"]["harness_contract"] = {"slot": "Hook", "field_name": "hooks"}
    return flow


def permission_baseline(initial_config: dict | None = None) -> dict:
    from lfx.base.agents.harness import HarnessRuntimeConfig
    from lfx.components.models_and_agents.permission_gate import PermissionGateComponent
    from lfx.components.models_and_agents.permission_request import PermissionRequestComponent
    from lfx.graph.flow_builder import add_component, add_connection, empty_flow

    policy = HarnessRuntimeConfig.model_validate(initial_config or {})
    gate = PermissionGateComponent()
    gate.set(action={"tool_defaults": "approve", "ask": "ask", "deny": "reject"}[policy.tool_policy])
    flow = empty_flow("Permissions", "Decide whether a tool call proceeds or needs human review.")
    for component in (PermissionRequestComponent(), gate):
        data = component.to_frontend_node()["data"]
        add_component(flow, data["type"], {data["type"]: data["node"]})
    source, target = flow["data"]["nodes"]
    source["position"], target["position"] = {"x": 150, "y": 150}, {"x": 650, "y": 150}
    add_connection(flow, source["id"], "request", target["id"], "request")
    flow["data"]["harness_contract"] = {"slot": "PermissionGate", "field_name": "tool_policy"}
    return flow


def compaction_baseline(initial_config: dict | None = None) -> dict:
    from lfx.base.agents.harness import HarnessRuntimeConfig
    from lfx.components.models_and_agents.compaction_input import CompactionInputComponent
    from lfx.components.models_and_agents.compactor import CompactorComponent
    from lfx.graph.flow_builder import add_component, add_connection, empty_flow

    policy = HarnessRuntimeConfig.model_validate(initial_config or {})
    flow = empty_flow(
        "Compaction", "Summarize older conversation messages while preserving recent messages and sources."
    )
    compactor = CompactorComponent()
    compactor.set(keep_messages=policy.compaction_keep_messages)
    for component in (CompactionInputComponent(), compactor):
        data = component.to_frontend_node()["data"]
        add_component(flow, data["type"], {data["type"]: data["node"]})
    source, target = flow["data"]["nodes"]
    source["position"], target["position"] = {"x": 150, "y": 150}, {"x": 650, "y": 150}
    add_connection(flow, source["id"], "messages", target["id"], "messages")
    add_connection(flow, source["id"], "model", target["id"], "model")
    flow["data"]["harness_contract"] = {"slot": "Compactor", "field_name": "compaction"}
    return flow


def context_baseline(initial_config: dict | None = None) -> dict:
    from lfx.base.agents.harness import HarnessRuntimeConfig
    from lfx.components.models_and_agents.agent_context import AgentContextComponent
    from lfx.components.models_and_agents.context_manager import ContextManagerComponent
    from lfx.graph.flow_builder import add_component, add_connection, empty_flow

    flow = empty_flow("Context", "Prepare the messages the agent receives before each model call.")
    policy = HarnessRuntimeConfig.model_validate(initial_config or {})
    context = ContextManagerComponent()
    context.set(strategy=policy.context_strategy, turns=policy.context_turns)
    for component in (AgentContextComponent(), context):
        data = component.to_frontend_node()["data"]
        add_component(flow, data["type"], {data["type"]: data["node"]})
    source, target = flow["data"]["nodes"]
    source["position"], target["position"] = {"x": 150, "y": 150}, {"x": 600, "y": 150}
    add_connection(flow, source["id"], "messages", target["id"], "messages")
    flow["data"]["harness_contract"] = {"slot": "ContextManager", "field_name": "context_strategy"}
    return flow


def loop_baseline(initial_config: dict | None = None) -> dict:
    """The packaged Agent's loop as blocks: the model and the tools take turns until Last Message is the answer.

    The While Loop's cap stays above the Agent's Max Iterations, so the Agent's own limit ends a long run.
    """
    from lfx.base.agents.harness import HarnessRuntimeConfig
    from lfx.components.flow_controls.while_loop import WhileLoopComponent
    from lfx.components.input_output import ChatOutput
    from lfx.components.models_and_agents.agent_context import AgentContextComponent
    from lfx.components.models_and_agents.agent_step import AgentStepComponent
    from lfx.components.models_and_agents.execute_tool import ExecuteToolComponent
    from lfx.graph.flow_builder import add_component, add_connection, empty_flow

    policy = HarnessRuntimeConfig.model_validate(initial_config or {})
    while_loop = WhileLoopComponent()
    while_loop.set(max_iterations=max(while_loop.max_iterations, policy.max_iterations + 1))
    flow = empty_flow("Loop", "Call the model and run the tools it asks for until it answers.")
    for component in (
        AgentContextComponent(),
        while_loop,
        AgentStepComponent(),
        ExecuteToolComponent(),
        ChatOutput(),
    ):
        data = component.to_frontend_node()["data"]
        add_component(flow, data["type"], {data["type"]: data["node"]})
    context, loop, step, execute, output = flow["data"]["nodes"]
    for node, (x, y) in zip(
        flow["data"]["nodes"], [(0, 200), (450, 200), (900, 0), (1350, 0), (900, 600)], strict=True
    ):
        node["position"] = {"x": x, "y": y}
    add_connection(flow, context["id"], "messages", loop["id"], "input_value")
    add_connection(flow, loop["id"], "loop", step["id"], "messages")
    add_connection(flow, step["id"], "history", execute["id"], "messages")
    add_connection(flow, execute["id"], "new_messages", loop["id"], "loop")
    add_connection(flow, loop["id"], "last_message", output["id"], "input_value")
    return flow
