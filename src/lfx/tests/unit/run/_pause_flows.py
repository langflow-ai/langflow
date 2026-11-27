"""Real components and flow payloads for pause tests: Run Flow, an asking Agent, and Loop and While Loop bodies.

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
from lfx.base.agents.loop_rows import messages_to_rows
from lfx.base.tools.run_flow import RunFlowBaseComponent
from lfx.components.flow_controls.human_input import HumanInput
from lfx.components.flow_controls.loop import LoopComponent
from lfx.components.flow_controls.pass_message import PassMessageComponent
from lfx.components.flow_controls.run_flow import RunFlowComponent
from lfx.components.flow_controls.while_loop import WhileLoopComponent
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.custom import Component
from lfx.graph.graph.base import Graph
from lfx.inputs.inputs import HandleInput, IntInput, MessageTextInput, StrInput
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


def hitl_payload(*, approved=None, early: bool = False) -> dict:
    """Chat Input -> Human Input -> one Chat Output per branch, through ``approved`` on the approve branch.

    ``early`` adds a Chat Output fed by the Chat Input, which is built before the pause.
    """
    chat_input = node(ChatInput(_id="c_in", should_store_message=False))
    # Run Flow exposes this field to an Agent that calls the flow as a tool.
    chat_input["data"]["node"]["field_order"] = ["input_value"]
    nodes = [
        chat_input,
        node(HumanInput(_id="hitl")),
        node(ChatOutput(_id="out_approve", should_store_message=False)),
        node(ChatOutput(_id="out_reject", should_store_message=False)),
    ]
    edges = [edge("c_in", "hitl", "message", field="prompt"), edge("hitl", "out_reject", "branch_reject")]
    if approved is None:
        edges.append(edge("hitl", "out_approve", "branch_approve"))
    else:
        nodes.append(node(approved))
        edges += [edge("hitl", approved._id, "branch_approve"), edge(approved._id, "out_approve", "message")]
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


def agent_payload(*, terminal: bool = False) -> dict:
    """Chat Input -> an Agent that asks before each tool call [-> Chat Output]."""
    nodes = [
        node(ChatInput(_id="c_in", should_store_message=False)),
        node(ScriptedAgent(_id="agent", tool_policy="ask")),
    ]
    edges = [edge("c_in", "agent", "message")]
    if not terminal:
        nodes.append(node(ChatOutput(_id="c_out", should_store_message=False)))
        edges.append(edge("agent", "c_out", "response"))
    return payload(nodes, edges)


def wrapper_payload(child: str, flows_dir: Path, *, runner: type | None = None, terminal: bool = False) -> dict:
    """Chat Input -> Run Flow (running ``child``) [-> Chat Output]."""
    runner = (runner or NestedRunFlow)(
        _id="runner", flow_name_selected=child, flow_id_selected=CHILD_ID, flows_dir=str(flows_dir)
    )
    nodes = [node(ChatInput(_id="w_in", should_store_message=False)), node(runner)]
    edges = [edge("w_in", "runner", "message")]
    if not terminal:
        nodes.append(node(ChatOutput(_id="w_out", should_store_message=False)))
        edges.append(edge("runner", "w_out", "text"))
    return payload(nodes, edges)


def parent_graph(flows_dir: Path, levels: int) -> Graph:
    """A parent whose Run Flow nests ``levels`` deep above the Human Input flow (written under ``flows_dir``)."""
    write_flow(flows_dir, "level0", hitl_payload())
    for level in range(1, levels):
        write_flow(flows_dir, f"level{level}", wrapper_payload(f"level{level - 1}", flows_dir))
    return graph_from(wrapper_payload(f"level{levels - 1}", flows_dir))


def tool_payload(child: str, flows_dir: Path) -> dict:
    """Run Flow (running ``child``) as the tool of a Tool Caller -> Chat Output."""
    runner = NestedRunFlow(_id="runner", flow_name_selected=child, flow_id_selected=CHILD_ID, flows_dir=str(flows_dir))
    runner_node = node(runner)
    runner_node["data"]["node"]["outputs"].append(runner._build_tool_output().model_dump())
    runner_node["data"]["node"]["tool_mode"] = True
    return payload(
        [runner_node, node(ToolCaller(_id="caller")), node(ChatOutput(_id="w_out", should_store_message=False))],
        [
            edge("runner", "caller", "component_as_tool", field="tools", types=("Tool",)),
            edge("caller", "w_out", "text"),
        ],
    )


def candidate_runner_node(child_id: str) -> dict:
    """The real Run Flow running ``child_id``, with the output and input the Human Input flow exposes."""
    runner = node(RunFlowComponent(_id="runner", flow_id_selected=child_id, flow_name_selected="child"))
    runner["data"]["node"]["outputs"] = [
        {
            "name": "out_approve~message",
            "display_name": "Message",
            "method": "_resolve_flow_output__out_approve__message",
            "types": ["Message"],
            "selected": "Message",
            "allows_loop": False,
            "cache": True,
            "tool_mode": True,
        }
    ]
    runner["data"]["node"]["template"]["c_in~input_value"] = {
        "name": "c_in~input_value",
        "value": "hello",
        "type": "str",
        "_input_type": "MessageTextInput",
        "show": True,
        "tool_mode": True,
    }
    return runner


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


def while_body_payload(asking: Component, marker: Path, *, into: str, out: str) -> dict:
    """Chat Input -> While Loop, whose body asks for a decision with ``asking`` before the vertex that feeds back.

    ``asking`` takes the last row's message on its ``into`` input and passes it on from its ``out`` output. The
    body is Last Row -> ``asking`` -> Marker -> back to the While Loop, and its Done output feeds a second
    Marker. Each Marker appends its tag to ``marker`` when it runs.
    """
    feedback = {
        "source": "after",
        "target": "loop",
        "id": "after-out-loop",
        "data": {
            "sourceHandle": {"dataType": "Marker", "id": "after", "name": "out", "output_types": ["Data"]},
            "targetHandle": {"dataType": "WhileLoopComponent", "id": "loop", "name": "loop", "output_types": ["Data"]},
        },
    }
    return payload(
        [
            node(ChatInput(_id="c_in", should_store_message=False)),
            node(WhileLoopComponent(_id="loop", max_iterations=3)),
            node(LastRow(_id="to_message")),
            node(asking),
            node(Marker(_id="after", path=str(marker), tag="after-step")),
            node(Marker(_id="done", path=str(marker), tag="loop-done")),
        ],
        [
            edge("c_in", "loop", "message"),
            edge("loop", "to_message", "loop", types=("DataFrame",)),
            edge("to_message", asking._id, "message", field=into),
            edge(asking._id, "after", out),
            feedback,
            edge("loop", "done", "done", types=("DataFrame",)),
        ],
    )


def asking_while_loop_payload(
    marker: Path, *, answer_at: int = 1, max_iterations: int = 5, stamp: bool = False
) -> dict:
    """Chat Input -> While Loop, whose feedback vertex Asks, and its Last Message -> Chat Output.

    Beside Asks the body has Last Row -> Marker ("sibling"), so the Marker runs one layer after Asks. ``stamp`` puts
    Stamp before Asks, so what Asks feeds back differs from the While Loop's own state.
    """
    chat_input = ChatInput(_id="c_in", should_store_message=False)
    loop = WhileLoopComponent(_id="wl")
    loop.set(input_value=chat_input.message_response, max_iterations=max_iterations)
    asks = Asks(_id="asks", path=str(marker), answer_at=answer_at)
    if stamp:
        stamper = Stamp(_id="stamp")
        stamper.set(messages=loop.loop_output)
        asks.set(messages=stamper.stamp)
    else:
        asks.set(messages=loop.loop_output)
    loop.set(loop=asks.feed)
    beside = LastRow(_id="beside")
    beside.set(input_value=loop.loop_output)
    sibling = Marker(_id="sibling", path=str(marker), tag="sibling")
    sibling.set(input_value=beside.convert)
    chat_output = ChatOutput(_id="c_out", should_store_message=False)
    chat_output.set(input_value=loop.last_message_output)
    graph = Graph(chat_input, chat_output)
    graph.add_component(sibling)
    graph.prepare()
    return graph.dump()["data"]


def nested_while_loop_payload(marker: Path) -> dict:
    """Chat Input -> an outer While Loop whose feedback vertex is an inner While Loop, whose feedback vertex Asks.

    The outer loop's state goes to the inner loop's Input, and the inner loop's Done feeds the outer loop back. The
    outer Last Message -> Chat Output.
    """
    chat_input = ChatInput(_id="c_in", should_store_message=False)
    outer = WhileLoopComponent(_id="outer")
    outer.set(input_value=chat_input.message_response, max_iterations=3)
    inner = WhileLoopComponent(_id="inner")
    inner.set(input_value=outer.loop_output, max_iterations=3)
    asks = Asks(_id="asks", path=str(marker))
    asks.set(messages=inner.loop_output)
    inner.set(loop=asks.feed)
    outer.set(loop=inner.done_output)
    chat_output = ChatOutput(_id="c_out", should_store_message=False)
    chat_output.set(input_value=outer.last_message_output)
    return Graph(chat_input, chat_output).dump()["data"]


def run_flow_feedback_payload(child: str, flows_dir: Path) -> dict:
    """Chat Input -> While Loop, whose feedback vertex is a Run Flow running ``child`` (written under ``flows_dir``).

    The loop's state reaches the Run Flow through Last Row. The While Loop's Last Message -> Chat Output.
    """
    chat_input = ChatInput(_id="c_in", should_store_message=False)
    loop = WhileLoopComponent(_id="wl")
    loop.set(input_value=chat_input.message_response, max_iterations=2)
    last = LastRow(_id="last")
    last.set(input_value=loop.loop_output)
    runner = StateRunFlow(_id="runner", flow_name_selected=child, flow_id_selected=CHILD_ID, flows_dir=str(flows_dir))
    runner.set(input_value=last.convert)
    loop.set(loop=runner.run_state)
    chat_output = ChatOutput(_id="c_out", should_store_message=False)
    chat_output.set(input_value=loop.last_message_output)
    return Graph(chat_input, chat_output).dump()["data"]


class Stamp(Component):
    """Adds a "stamped" row to a While Loop state."""

    display_name = "Stamp"
    name = "Stamp"
    inputs = [HandleInput(name="messages", display_name="Messages", input_types=["DataFrame"])]
    outputs = [Output(display_name="Rows", name="rows", method="stamp")]

    def stamp(self) -> DataFrame:
        return DataFrame([*self.messages.to_dict(orient="records"), {"text": "stamped", "sender": "Tool"}])


class Asks(Component):
    """A While Loop's feedback vertex that asks for a decision in each iteration.

    Asking, it feeds back its input, the state its iteration resumes from. With the decision it feeds back that
    state plus an answer once the state holds ``answer_at`` rows, else plus a step row, so the loop goes on. It
    appends "asks" to ``path`` on every run.
    """

    display_name = "Asks"
    name = "Asks"
    inputs = [
        HandleInput(name="messages", display_name="Messages", input_types=["DataFrame"]),
        StrInput(name="path", display_name="Path"),
        IntInput(name="answer_at", display_name="Answer At", value=1),
    ]
    outputs = [Output(display_name="Rows", name="rows", method="feed")]

    def feed(self) -> DataFrame:
        with Path(self.path).open("a") as handle:
            handle.write("asks\n")
        request_id = f"{self._id}:{self.graph.run_id}"
        decision = getattr(self.graph, "human_input_decisions", {}).get(request_id)
        if decision is None:
            options = [{"action_id": "approve", "label": "Approve"}, {"action_id": "reject", "label": "Reject"}]
            self.graph.request_pause(
                reason="human_input_required",
                data={"request_id": request_id, "kind": "node_input", "prompt": "Go on?", "options": options},
            )
            return self.messages
        rows = self.messages.to_dict(orient="records")
        if len(rows) >= self.answer_at:
            return DataFrame([*rows, *messages_to_rows([AIMessage(content=f"answer {decision['action_id']}")])])
        return DataFrame([*rows, {"text": f"step {decision['action_id']}", "sender": "Tool"}])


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


class StateRunFlow(NestedRunFlow):
    """Feeds a While Loop back: the child's text as the model's answer, a one-row loop state."""

    display_name = "State Run Flow"
    name = "StateRunFlow"
    outputs = [Output(display_name="Rows", name="rows", method="run_state")]

    async def run_state(self) -> DataFrame:
        text = (await self.run_text()).text
        return DataFrame(messages_to_rows([AIMessage(content=text)]))


class StatefulRunFlow(NestedRunFlow):
    """Attaches caller state to the fresh child graph, as RunFlowBaseComponent.get_graph does."""

    display_name = "Stateful Run Flow"
    name = "StatefulRunFlow"

    async def get_graph(self, *args, **kwargs) -> Graph:
        graph = await super().get_graph(*args, **kwargs)
        graph.flow_name = self.flow_name_selected
        graph.context["caller"] = "run-flow"
        graph.frozen_tool_flows = {CHILD_ID: {}}
        graph.authorized_extra_file_scopes = frozenset({"extra-scope"})
        return graph


class CallerState(Component):
    """Shows the caller state of the graph it runs in."""

    display_name = "Caller State"
    name = "CallerState"
    inputs = [MessageTextInput(name="input_value", display_name="In")]
    outputs = [Output(display_name="Message", name="message", method="show")]

    def show(self) -> Message:
        graph = self.graph
        frozen = sorted(graph.frozen_tool_flows or {})
        scopes = sorted(graph.authorized_extra_file_scopes)
        return Message(text=f"{graph.context.get('caller')}|{frozen}|{scopes}|{graph.flow_name}")


class ToolCaller(Component):
    """Stands in for an Agent: calls its first tool once and shows what the tool returned."""

    display_name = "Tool Caller"
    name = "ToolCaller"
    inputs = [HandleInput(name="tools", display_name="Tools", input_types=["Tool"], is_list=True)]
    outputs = [Output(display_name="Text", name="text", method="call_tool")]

    async def call_tool(self) -> Message:
        result = await self.tools[0].ainvoke({"flow_tweak_data": {"c_in~input_value": "hello"}})
        return Message(text=str(result))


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


class LastRow(Component):
    """The last row of a While Loop state as a Message."""

    display_name = "Last Row"
    name = "LastRow"
    inputs = [HandleInput(name="input_value", display_name="In", input_types=["DataFrame"])]
    outputs = [Output(display_name="Message", name="message", method="convert")]

    def convert(self) -> Message:
        return Message(text=str(self.input_value.to_dict(orient="records")[-1]["text"]))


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
