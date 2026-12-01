"""Real components and flow payloads for pause tests: Run Flow, an asking Agent, and Loop body steps.

The module is the components' code, so everything they need is defined here.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from lfx.base.tools.run_flow import RunFlowBaseComponent
from lfx.components.flow_controls.human_input import HumanInput
from lfx.components.flow_controls.loop import LoopComponent
from lfx.components.flow_controls.pass_message import PassMessageComponent
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.custom import Component
from lfx.graph.graph.base import Graph
from lfx.inputs.inputs import HandleInput, MessageTextInput, StrInput
from lfx.run.hitl import run_graph_with_human_input
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message
from lfx.template.field.base import Output

CHILD_ID = "00000000-0000-0000-0000-0000000000c1"
PARENT_ID = "00000000-0000-0000-0000-0000000000a1"


def node(component) -> dict:
    frontend = component.to_frontend_node()
    return {"id": frontend["id"], "data": frontend["data"]}


def edge(source: str, target: str, handle: str, field: str = "input_value", types: tuple = ("Message",)) -> dict:
    return {
        "source": source,
        "target": target,
        "id": f"{source}-{handle}-{target}",
        "data": {
            "sourceHandle": {"dataType": "x", "id": source, "name": handle, "output_types": list(types)},
            "targetHandle": {"fieldName": field, "id": target, "inputTypes": list(types), "type": "str"},
        },
    }


def payload(nodes: list[dict], edges: list[dict]) -> dict:
    return {"nodes": nodes, "edges": edges}


def graph_from(flow: dict) -> Graph:
    graph = Graph.from_payload(flow, flow_id=PARENT_ID)
    graph.prepare()
    return graph


def write_flow(flows_dir: Path, name: str, flow: dict) -> None:
    (flows_dir / f"{name}.json").write_text(json.dumps({"data": flow}))


async def drive(graph: Graph, store, action_id: str = "approve", on_pause=None) -> tuple[list[dict], dict]:
    """Run ``graph`` as job-1 with the CLI HITL driver, deciding ``action_id`` at every pause.

    ``on_pause`` is awaited with each request before its decision. Returns the requests and each built
    vertex's outputs by vertex id.
    """
    requests: list[dict] = []

    async def provider(request: dict) -> dict:
        requests.append(request)
        if on_pause is not None:
            await on_pause(request)
        return {"action_id": action_id, "values": {}}

    graph.user_id, graph.session_id, graph.job_id = "u1", "sess", "job-1"
    graph.set_run_id("job-1")
    results = await run_graph_with_human_input(graph, decision_provider=provider, store=store, input_value="hello")
    return requests, {r.vertex.id: r.vertex.built_object for r in results}


def hitl_payload(*, early: bool = False) -> dict:
    """Chat Input -> Human Input -> one Chat Output per branch.

    ``early`` adds a Chat Output fed by the Chat Input, which is built before the pause.
    """
    nodes = [
        node(ChatInput(_id="c_in", should_store_message=False)),
        node(HumanInput(_id="hitl")),
        node(ChatOutput(_id="out_approve", should_store_message=False)),
        node(ChatOutput(_id="out_reject", should_store_message=False)),
    ]
    edges = [
        edge("c_in", "hitl", "message", field="prompt"),
        edge("hitl", "out_approve", "branch_approve"),
        edge("hitl", "out_reject", "branch_reject"),
    ]
    if early:
        nodes.append(node(ChatOutput(_id="out_early", should_store_message=False)))
        edges.append(edge("c_in", "out_early", "message"))
    return payload(nodes, edges)


def chat_outputs_payload(where: str) -> dict:
    """Two Chat Outputs at different positions relative to the pause.

    before: Chat Input -> out_a -> out_b -> Human Input -> out_approve, both built before the pause.
    after: Chat Input -> Human Input -> out_a -> out_b, both built after the decision.
    beside: Chat Input -> out_a, out_b and Human Input -> out_approve, both built with the Human Input.
    parallel: a_pass queues out_b before z_pass queues out_a, in the same layer after the decision.
    """
    pass_ids = ("a_pass", "z_pass") if where == "parallel" else ()
    links = {
        "before": [("c_in", "out_a"), ("out_a", "out_b"), ("out_b", "hitl"), ("hitl", "out_approve")],
        "after": [("c_in", "hitl"), ("hitl", "out_a"), ("out_a", "out_b")],
        "beside": [("c_in", "out_a"), ("c_in", "out_b"), ("c_in", "hitl"), ("hitl", "out_approve")],
        "parallel": [
            ("c_in", "hitl"),
            ("hitl", "a_pass"),
            ("hitl", "z_pass"),
            ("a_pass", "out_b"),
            ("z_pass", "out_a"),
        ],
    }[where]
    outputs = [name for name in ("out_b", "out_a", "out_approve") if any(name in link for link in links)]
    nodes = [node(ChatInput(_id="c_in", should_store_message=False)), node(HumanInput(_id="hitl"))]
    nodes += [node(ChatOutput(_id=name, should_store_message=False)) for name in outputs]
    nodes += [node(PassMessageComponent(_id=name)) for name in pass_ids]
    source_handles = {"hitl": "branch_approve", **dict.fromkeys(pass_ids, "output_message")}
    target_fields = {"hitl": "prompt", **dict.fromkeys(pass_ids, "input_message")}
    edges = [
        edge(
            source,
            target,
            source_handles.get(source, "message"),
            target_fields.get(target, "input_value"),
        )
        for source, target in links
    ]
    return payload(nodes, edges)


def two_decisions_payload() -> dict:
    """Chat Input -> two Human Inputs side by side, each -> its Chat Output. Both ask in the same layer."""
    nodes = [node(ChatInput(_id="c_in", should_store_message=False))]
    edges = []
    for name in ("a", "b"):
        nodes += [node(HumanInput(_id=f"hitl_{name}")), node(ChatOutput(_id=f"out_{name}", should_store_message=False))]
        edges += [
            edge("c_in", f"hitl_{name}", "message", field="prompt"),
            edge(f"hitl_{name}", f"out_{name}", "branch_approve"),
        ]
    return payload(nodes, edges)


def wrapper_payload(child: str, flows_dir: Path) -> dict:
    """Chat Input -> Run Flow (running ``child``) -> Chat Output."""
    runner = NestedRunFlow(_id="runner", flow_name_selected=child, flow_id_selected=CHILD_ID, flows_dir=str(flows_dir))
    return payload(
        [
            node(ChatInput(_id="w_in", should_store_message=False)),
            node(runner),
            node(ChatOutput(_id="w_out", should_store_message=False)),
        ],
        [edge("w_in", "runner", "message"), edge("runner", "w_out", "text")],
    )


def loop_body_payload(asking: Component, marker: Path, *, into: str, out: str) -> dict:
    """Chat Input -> one row -> Loop, whose body asks for a decision with ``asking``.

    ``asking`` takes the row's message on its ``into`` input and passes it on from its ``out`` output. The
    body is To Message -> ``asking`` -> Marker -> back to the Loop, and the Loop's done output feeds a second
    Marker. Each Marker appends its tag to ``marker`` when it runs.
    """
    feedback = {
        "source": "after",
        "target": "loop",
        "id": "after-out-loop",
        "data": {
            "sourceHandle": {"dataType": "Marker", "id": "after", "name": "out", "output_types": ["Data"]},
            "targetHandle": {"dataType": "LoopComponent", "id": "loop", "name": "item", "output_types": ["Data"]},
        },
    }
    return payload(
        [
            node(ChatInput(_id="c_in", should_store_message=False)),
            node(Rows(_id="rows")),
            node(LoopComponent(_id="loop")),
            node(ToMessage(_id="to_message")),
            node(asking),
            node(Marker(_id="after", path=str(marker), tag="after-step")),
            node(Marker(_id="done", path=str(marker), tag="loop-done")),
        ],
        [
            edge("c_in", "rows", "message"),
            edge("rows", "loop", "rows", field="data", types=("DataFrame",)),
            edge("loop", "to_message", "item", types=("Data",)),
            edge("to_message", asking._id, "message", field=into),
            edge(asking._id, "after", out),
            feedback,
            edge("loop", "done", "done", types=("DataFrame",)),
        ],
    )


class NestedRunFlow(RunFlowBaseComponent):
    """Run Flow over a flow saved as JSON under ``flows_dir``."""

    display_name = "Nested Run Flow"
    name = "NestedRunFlow"
    inputs = [
        *RunFlowBaseComponent.get_base_inputs(),
        MessageTextInput(name="input_value", display_name="In"),
        StrInput(name="flows_dir", advanced=True),
    ]
    outputs = [Output(display_name="Text", name="text", method="run_text")]

    async def get_graph(self, *_args, **_kwargs) -> Graph:
        flow = json.loads((Path(self.flows_dir) / f"{self.flow_name_selected}.json").read_text())["data"]
        return Graph.from_payload(flow, flow_id=self.flow_id_selected)

    def _build_flow_tweak_data(self) -> dict:
        return {}

    def _build_inputs(self, _tweaks) -> dict:
        return {"input_value": self.input_value}

    async def run_text(self) -> Message:
        run_outputs = await self._run_flow_with_cached_graph(user_id=str(self.user_id))
        if not run_outputs:
            return Message(text="")
        results = [r for r in run_outputs[0].outputs if r]
        return Message(text="|".join(f"{r.component_id}:{r.results['message'].get_text()}" for r in results))


class Marker(Component):
    """Appends ``tag`` to the file at ``path`` when it runs."""

    display_name = "Marker"
    name = "Marker"
    inputs = [
        HandleInput(name="input_value", display_name="In", input_types=["Message", "Data", "DataFrame"]),
        StrInput(name="path", display_name="Path"),
        StrInput(name="tag", display_name="Tag"),
    ]
    outputs = [Output(display_name="Out", name="out", method="mark")]

    def mark(self) -> Data:
        with Path(self.path).open("a") as handle:
            handle.write(self.tag + "\n")
        return Data(text=self.tag)


class Rows(Component):
    display_name = "Rows"
    name = "Rows"
    inputs = [HandleInput(name="input_value", display_name="In", input_types=["Message"], required=False)]
    outputs = [Output(display_name="Rows", name="rows", method="rows")]

    def rows(self) -> DataFrame:
        return DataFrame([Data(text="row0")])


class ToMessage(Component):
    display_name = "To Message"
    name = "ToMessage"
    inputs = [HandleInput(name="input_value", display_name="In", input_types=["Message", "Data", "DataFrame"])]
    outputs = [Output(display_name="Message", name="message", method="convert")]

    def convert(self) -> Message:
        return Message(text=str(getattr(self.input_value, "text", None) or self.input_value))


class ScriptedModel(BaseChatModel):
    """Calls ``record`` once, then answers with what the tool returned."""

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):  # noqa: ARG002
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
        results = [m for m in messages if isinstance(m, ToolMessage)]
        if results:
            message = AIMessage(content=f"done:{results[-1].content}")
        else:
            call = {"name": "record", "args": {"value": "effect"}, "id": "call-1", "type": "tool_call"}
            message = AIMessage(content="", tool_calls=[call])
        return ChatResult(generations=[ChatGeneration(message=message)])


class ScriptedAgent(AgentComponent):
    """A real Agent that asks before each tool call, with a scripted model and tool."""

    display_name = "Scripted Agent"
    name = "ScriptedAgent"

    def _get_llm(self):
        return ScriptedModel()

    async def get_agent_requirements(self):
        @tool
        def record(value: str) -> str:
            """Record a value."""
            return value

        record.metadata = {}
        return ScriptedModel(), [], [record]


class QuietModel(ScriptedModel):
    """Answers without calling a tool, slowly enough that an Agent running beside it pauses first."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="answered"))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        await asyncio.sleep(0.5)
        return self._generate(messages, stop, run_manager, **kwargs)


class QuietAgent(ScriptedAgent):
    """An Agent that asks before each tool call, with a model that never calls one."""

    display_name = "Quiet Agent"
    name = "QuietAgent"

    def _get_llm(self):
        return QuietModel()

    async def get_agent_requirements(self):
        _, prompt_tools, tools = await super().get_agent_requirements()
        return QuietModel(), prompt_tools, tools
