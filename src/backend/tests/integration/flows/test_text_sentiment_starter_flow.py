import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langflow.initial_setup.setup import load_starter_projects
from langflow.memory import aget_messages
from lfx.graph import Graph
from lfx.graph.graph.dag_scheduler import inspect_dag_candidate
from lfx.schema.message import Message
from pydantic import PrivateAttr


@pytest.mark.integration
@pytest.mark.parametrize("completion_order", ["classification-first", "summary-first"])
async def test_text_sentiment_starter_flow_excludes_classifier_history(completion_order, active_user, monkeypatch):
    """Run the starter graph with both branch orders and inspect persisted history and the insights prompt."""
    starter_projects = await load_starter_projects()
    project = next(
        (project for _, project in starter_projects if project.get("name") == "Text Sentiment Analysis"), None
    )
    assert project is not None

    flow_id = uuid4()
    session_id = f"sentiment-history-{uuid4()}"
    user_id = str(active_user.id)
    graph_data = deepcopy(project["data"])
    # RecordingModel is deliberately non-streaming. Disable the Agent UI stream
    # inputs in this test copy so the graph is eligible for dependency-ready
    # scheduling; the production template keeps its streaming settings unchanged.
    for node in graph_data["nodes"]:
        if node["id"] in {"Agent-tsa-a", "Agent-tsa-b", "Agent-tsa-c"}:
            node["data"]["node"]["template"]["stream"]["value"] = False

    graph = Graph.from_payload(graph_data, flow_id=str(flow_id), user_id=user_id)
    graph.session_id = session_id
    await asyncio.to_thread(graph.prepare)
    file_component = graph.get_vertex("File-a3YoT").custom_component

    async def load_test_message():
        return Message(text="A user reports that the latest release crashes during startup.")

    monkeypatch.setattr(file_component, "load_files_message", load_test_message)

    # This regression test intentionally uses the dependency-ready scheduler so
    # the two Agent branches can be released in either order without serial-run
    # deadlocks. The graph components are safe for this isolated test fixture:
    # all model calls are replaced and the File loader is deterministic.
    component_types = {type(vertex.custom_component) for vertex in graph.vertices}
    for component_type in component_types:
        monkeypatch.setattr(component_type, "supports_dependency_ready_scheduling", True, raising=False)

    candidate = inspect_dag_candidate(graph)
    assert not isinstance(candidate, str), f"Expected a concurrent DAG candidate, got: {candidate}"

    captured_inputs: dict[str, list[BaseMessage]] = {}

    class RecordingModel(BaseChatModel):
        _node_id: str = PrivateAttr()
        _response: str = PrivateAttr()
        _captured: dict = PrivateAttr()

        def __init__(self, *, node_id: str, response: str, captured: dict):
            super().__init__()
            self._node_id = node_id
            self._response = response
            self._captured = captured

        @property
        def _llm_type(self) -> str:
            return "sentiment-history-test"

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
            self._captured[self._node_id] = list(messages)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self._response))])

    responses = {
        "Agent-tsa-a": "SUMMARY_BRANCH_RESULT",
        "Agent-tsa-b": "INSIGHTS_BRANCH_RESULT",
        "Agent-tsa-c": "CLASSIFICATION_BRANCH_RESULT",
    }
    models = {
        node_id: RecordingModel(node_id=node_id, response=response, captured=captured_inputs)
        for node_id, response in responses.items()
    }
    classification_done = asyncio.Event()
    summary_done = asyncio.Event()
    agent_components = {
        node_id: graph.get_vertex(node_id).custom_component
        for node_id in ("Agent-tsa-a", "Agent-tsa-b", "Agent-tsa-c")
    }
    original_run_agents = {node_id: component.run_agent for node_id, component in agent_components.items()}

    async def controlled_requirements(component):
        node_id = component._vertex.id
        if node_id == "Agent-tsa-a" and completion_order == "classification-first":
            await classification_done.wait()
        if node_id == "Agent-tsa-c" and completion_order == "summary-first":
            await summary_done.wait()
        if node_id == "Agent-tsa-b":
            await classification_done.wait()
            shared_history = await aget_messages(
                session_id=session_id,
                flow_id=flow_id,
                user_id=active_user.id,
                order="ASC",
            )
            assert any("CLASSIFICATION_BRANCH_RESULT" in message.text for message in shared_history)

        component.chat_history = await component.get_memory_data()
        return models[node_id], component.chat_history, []

    async def tracked_run_agent(component, agent):
        node_id = component._vertex.id
        result = await original_run_agents[node_id](agent)
        if node_id == "Agent-tsa-c":
            classification_done.set()
        elif node_id == "Agent-tsa-a":
            summary_done.set()
        return result

    agent_component_types = {type(component) for component in agent_components.values()}
    for component_type in agent_component_types:
        monkeypatch.setattr(component_type, "get_agent_requirements", controlled_requirements)
        monkeypatch.setattr(component_type, "_get_llm", lambda component: models[component._vertex.id])
        monkeypatch.setattr(component_type, "run_agent", tracked_run_agent)

    await graph.process(fallback_to_env_vars=False, dag_max_concurrency=len(graph.vertices))

    stored_messages = await aget_messages(
        session_id=session_id,
        flow_id=flow_id,
        user_id=active_user.id,
        order="ASC",
    )
    assert any("CLASSIFICATION_BRANCH_RESULT" in message.text for message in stored_messages)
    assert "Agent-tsa-b" in captured_inputs

    insights_prompt = "\n".join(str(message.content) for message in captured_inputs["Agent-tsa-b"])
    assert "CLASSIFICATION_BRANCH_RESULT" not in insights_prompt
    assert "INSIGHTS_BRANCH_RESULT" not in insights_prompt
