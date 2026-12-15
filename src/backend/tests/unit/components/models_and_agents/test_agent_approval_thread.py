"""An Agent with a tool that requires approval starts each run fresh and reads its saved state only to resume.

A tool that requires approval gives the Agent a saver keyed by the run id. A Loop body runs every iteration
under that run id, so the saved state of one iteration must not reach the next.
"""

from __future__ import annotations

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from lfx.components.flow_controls.loop import LoopComponent
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.components.processing.parser import ParserComponent
from lfx.graph import Graph
from lfx.run.hitl import run_graph_with_human_input
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

ROWS = ["row0", "row1", "row2"]


class EchoModel(BaseChatModel):
    """Answers with every human message in its context, so each answer shows what the Agent was given."""

    @property
    def _llm_type(self) -> str:
        return "echo"

    def bind_tools(self, tools, **kwargs):  # noqa: ARG002
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
        humans = [message.content for message in messages if isinstance(message, HumanMessage)]
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=f"saw {humans}"))])


class ScriptedModel(BaseChatModel):
    """Calls the tool that requires approval until its result is in the context, then answers with it."""

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):  # noqa: ARG002
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
        results = [message.content for message in messages if isinstance(message, ToolMessage)]
        if results:
            reply = AIMessage(content=f"done:{results[-1]}")
        else:
            call = {"name": "record_after_approval", "args": {"value": "effect"}, "id": "call_1"}
            reply = AIMessage(content="", tool_calls=[call])
        return ChatResult(generations=[ChatGeneration(message=reply)])


@tool
def record(value: str) -> str:
    """Record a value."""
    return value


@tool
def record_after_approval(value: str) -> str:
    """Record a value once a person approves it."""
    return value


# A tool that requires approval gives the Agent its saver.
record_after_approval.metadata = {"approval_actions": ["approve"]}


class EchoAgent(AgentComponent):
    display_name = "Echo Agent"
    name = "EchoAgent"

    def _get_llm(self):
        return EchoModel()

    async def get_agent_requirements(self):
        return EchoModel(), [], [record]


class GatedEchoAgent(EchoAgent):
    display_name = "Gated Echo Agent"
    name = "GatedEchoAgent"

    async def get_agent_requirements(self):
        return EchoModel(), [], [record_after_approval]


class ScriptedAgent(AgentComponent):
    display_name = "Scripted Agent"
    name = "ScriptedAgent"

    def _get_llm(self):
        return ScriptedModel()

    async def get_agent_requirements(self):
        return ScriptedModel(), [], [record_after_approval]


def _feed_back_to_loop(loop: LoopComponent, agent: EchoAgent) -> None:
    """Connect the Agent's response to the Loop's Item input, the way the canvas saves that edge."""
    loop._edges.append(
        {
            "source": agent.get_id(),
            "target": loop.get_id(),
            "data": {
                "sourceHandle": {
                    "dataType": type(agent).__name__,
                    "id": agent.get_id(),
                    "name": "response",
                    "output_types": ["Message"],
                },
                "targetHandle": {
                    "dataType": "LoopComponent",
                    "id": loop.get_id(),
                    "name": "item",
                    "output_types": ["Data", "Message"],
                },
            },
        }
    )
    loop._components.append(agent)


def _loop_graph(agent: EchoAgent) -> Graph:
    """Loop over ROWS -> Parser -> Agent -> back to the Loop; the Loop's Done output collects every answer."""
    loop = LoopComponent(_id="loop")
    loop.set(data=DataFrame([Data(text=row) for row in ROWS]))
    parser = ParserComponent(_id="parser")
    parser.set(input_data=loop.item_output, mode="Parser", pattern="{text}")
    agent.set(input_value=parser.parse_combined_text, n_messages=0)
    _feed_back_to_loop(loop, agent)
    chat_output = ChatOutput(_id="chat_output")
    chat_output.set(input_value=loop.done_output, should_store_message=False)
    graph = Graph(loop, chat_output)
    graph.set_run_id("loop-run")
    return graph


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_class", [GatedEchoAgent, EchoAgent], ids=["tool_requires_approval", "no_approval"])
async def test_should_give_each_loop_iteration_only_its_own_row_when_the_agent_runs_in_the_body(agent_class):
    graph = _loop_graph(agent_class(_id="agent"))

    async for _ in graph.async_start():
        pass

    answers = [row["text"] for row in graph.get_vertex("loop").results["done"].to_dict(orient="records")]
    assert answers == [f"saw {[row]}" for row in ROWS]


@pytest.mark.asyncio
async def test_should_resume_the_paused_tool_call_from_the_saved_state_when_a_person_approves_it():
    chat_input = ChatInput(_id="chat_input", input_value="record it")
    chat_input.set(should_store_message=False)
    agent = ScriptedAgent(_id="agent")
    agent.set(input_value=chat_input.message_response, n_messages=0)
    chat_output = ChatOutput(_id="chat_output")
    chat_output.set(input_value=agent.message_response, should_store_message=False)
    graph = Graph(chat_input, chat_output)
    graph.session_id = "session-1"
    graph.set_run_id("approval-run")
    graph.job_id = "approval-run"
    requests: list[dict] = []

    def approve(request: dict) -> dict:
        requests.append(request)
        return {"action_id": "approve", "values": {}}

    results = await run_graph_with_human_input(graph, decision_provider=approve)

    # A resume that started over would call the tool again and ask a second time.
    assert len(requests) == 1
    answer = next(result for result in results if result.vertex.id == "chat_output").vertex.built_result
    assert answer["message"].get_text() == "done:effect"
