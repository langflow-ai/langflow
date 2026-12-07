"""A reviewed loop flow on disk: Agent Context -> While Loop <-> Agent Step and Execute Tool -> Chat Output."""

import json
from uuid import uuid4

from lfx.components.flow_controls.human_input import HumanInput
from lfx.components.flow_controls.while_loop import WhileLoopComponent
from lfx.components.input_output import ChatOutput
from lfx.components.models_and_agents import AgentContextComponent, AgentStepComponent, ExecuteToolComponent
from lfx.custom.custom_component.component import Component
from lfx.custom.utils import build_custom_component_template
from lfx.graph import Graph
from lfx.graph.flow_builder import add_component, add_connection
from lfx.projects.bindings import FlowBinding, flow_revision

PROBE_SOURCE = """
from pathlib import Path

from lfx.custom.custom_component.component import Component
from lfx.io import HandleInput, Output
from lfx.schema.dataframe import DataFrame


class RunProbe(Component):
    display_name = "Run Probe"
    inputs = [HandleInput(name="rows", display_name="Rows", input_types=["DataFrame"])]
    outputs = [Output(display_name="Out", name="out", method="run")]

    def run(self) -> DataFrame:
        # Records that the loop flow ran, in a file a test can read from outside it.
        with Path(self.ctx["project_dir"], "run_probe.txt").open("a") as probe:
            probe.write("ran\\n")
        return self.rows
"""

ASKS_SOURCE = """
from lfx.custom.custom_component.component import Component
from lfx.io import HandleInput, Output
from lfx.schema.dataframe import DataFrame


class AsksBeside(Component):
    display_name = "Asks Beside"
    inputs = [HandleInput(name="rows", display_name="Rows", input_types=["DataFrame"])]
    outputs = [Output(display_name="Out", name="out", method="run")]

    def run(self) -> DataFrame:
        # What Human Input does when undecided, from a component nothing can see asks before it runs.
        request_id = f"{self._id}:{self.graph.run_id}"
        self.graph.request_pause(reason="human_input_required", data={"request_id": request_id, "kind": "node_input"})
        return self.rows
"""


def loop_flow(tmp_path, *, max_iterations=5, probe=False, human_input=False, asks=False) -> tuple[FlowBinding, dict]:
    """Write the loop flow next to `tmp_path` and return its reviewed binding.

    `max_iterations=None` keeps While Loop's default. `probe` adds a custom component that records that the flow ran,
    which a regular user may only run when custom components are not admin-only. `human_input` puts a Human Input
    between Last Message and the Chat Output, a decision the flow would ask for after its While Loop. `asks` adds a
    custom component beside the While Loop that asks for a decision when it runs.
    """
    context = AgentContextComponent(_id="AgentContext-ac001")
    loop = WhileLoopComponent(_id="WhileLoop-wl001")
    loop.set(input_value=context.build_messages)
    if max_iterations is not None:
        loop.set(max_iterations=max_iterations)
    step = AgentStepComponent(_id="AgentStep-as001")
    step.set(messages=loop.loop_output)
    execute = ExecuteToolComponent(_id="ExecuteTool-et001")
    execute.set(messages=step.get_history)
    loop.set(loop=execute.execute_tools)
    chat_output = ChatOutput(_id="ChatOutput-co001")
    chat_output.set(input_value=loop.last_message_output)
    flow = {"id": str(uuid4()), "name": "Loop", **Graph(context, chat_output).dump()}
    if probe:
        node, _ = build_custom_component_template(Component(_code=PROBE_SOURCE))
        added = add_component(flow, "RunProbe", {"RunProbe": node})
        add_connection(flow, "AgentContext-ac001", "messages", added["id"], "rows")
    if asks:
        node, _ = build_custom_component_template(Component(_code=ASKS_SOURCE))
        added = add_component(flow, "AsksBeside", {"AsksBeside": node})
        add_connection(flow, "AgentContext-ac001", "messages", added["id"], "rows")
    if human_input:
        _ask_after_the_loop(flow["data"])
    (tmp_path / f"{flow['id']}.json").write_text(json.dumps(flow))
    binding = FlowBinding(
        flow_id=flow["id"],
        node_id="WhileLoop-wl001",
        output_name="last_message",
        revision=flow_revision(flow["data"]),
        version_id="reviewed-version",
    )
    return binding, flow


def _ask_after_the_loop(data: dict) -> None:
    human = HumanInput(_id="HumanInput-hi001").to_frontend_node()
    data["nodes"].append({"id": human["id"], "data": human["data"]})
    data["edges"] = [e for e in data["edges"] if e["target"] != "ChatOutput-co001"]

    def edge(source, output, types, target, field):
        return {
            "id": f"{source}-{output}-{target}",
            "source": source,
            "target": target,
            "data": {
                "sourceHandle": {"dataType": "x", "id": source, "name": output, "output_types": types},
                "targetHandle": {"fieldName": field, "id": target, "inputTypes": types, "type": "str"},
            },
        }

    data["edges"] += [
        edge("WhileLoop-wl001", "last_message", ["Message"], "HumanInput-hi001", "prompt"),
        edge("HumanInput-hi001", "branch_approve", ["Message"], "ChatOutput-co001", "input_value"),
    ]
