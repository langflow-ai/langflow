"""Graph-level tests for LLM Selector candidate identity in Decision Model mode.

The selector names each candidate by the node that built it, matching the models the list input
received to their source vertices by object identity. These tests run the real graph engine, so
they prove the list input hands over the very objects the model nodes built, that a model node an
If-Else excluded is reported as unavailable and never offered to the decision model, and that each
output of a node with several models is its own candidate.

Only the decision provider's HTTP transport is replaced; the decision runtime and adapter are real.
"""

import httpx
import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from lfx.base.models.decisions import providers
from lfx.components.flow_controls.conditional_router import ConditionalRouterComponent
from lfx.components.llm_operations.llm_selector import LLMSelectorComponent
from lfx.components.models_and_agents.language_model import LanguageModelComponent
from lfx.custom.custom_component.component import Component
from lfx.field_typing import LanguageModel
from lfx.graph.graph.base import Graph
from lfx.io import MessageTextInput, Output, StrInput
from lfx.services.model_provider_policy import BaseModelProviderPolicyService
from pydantic import Field


class _Model(FakeListChatModel):
    model_name: str = "fake-model"
    calls: list = Field(default_factory=list)

    def _call(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls.append(messages)
        return super()._call(messages, stop, run_manager, **kwargs)


class FakeModelComponent(Component):
    """A model node that builds a fake chat model, so no provider is called."""

    display_name = "Fake Model"
    name = "FakeModel"

    inputs = [
        MessageTextInput(name="trigger", display_name="Trigger", required=False),
        StrInput(name="model_label", display_name="Model", value="fake-model"),
    ]
    outputs = [Output(display_name="Language Model", name="model_output", method="build_model")]

    def build_model(self) -> LanguageModel:
        self.built_model = _Model(model_name=self.model_label, responses=[f"answer from {self.model_label}"])
        return self.built_model


class _RecordingCallback(BaseCallbackHandler):
    def __init__(self):
        self.model_runs = []

    def on_chat_model_start(self, _serialized, _messages, *, run_id, **_kwargs):
        self.model_runs.append(run_id)


@pytest.fixture
def judge(monkeypatch):
    """TypeSafe's endpoint, preferring the Claude node; records every request it receives."""
    payloads = []

    def post(_url, *, json, **_kwargs):
        payloads.append(json)
        ids = list(json["questions"]["decision"]["criteria"])
        probabilities = {node_id: 0.9 if node_id == "FakeModel-claude" else 0.1 / (len(ids) - 1) for node_id in ids}
        body = {"model": "jev-1.13.0", "answers": {"decision": {"type": "choice", "probabilities": probabilities}}}
        return httpx.Response(200, json=body, request=httpx.Request("POST", "https://decisions.test"))

    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    monkeypatch.setattr(providers, "provider_safe_httpx_post", post)
    return payloads


async def test_candidates_are_named_by_their_nodes_and_an_excluded_model_is_never_offered(monkeypatch, judge):
    callback = _RecordingCallback()
    monkeypatch.setattr(LLMSelectorComponent, "get_langchain_callbacks", lambda _self: [callback])

    # The condition is true, so the If-Else excludes everything only its false branch reaches.
    router = ConditionalRouterComponent(_id="router")
    router.set(input_text="go", match_text="go", operator="equals")
    gpt = FakeModelComponent(_id="FakeModel-gpt").set(model_label="gpt-4o-mini")
    claude = FakeModelComponent(_id="FakeModel-claude").set(model_label="claude-sonnet-4")
    llama = FakeModelComponent(_id="FakeModel-llama").set(model_label="llama3")
    selector = LLMSelectorComponent(_id="selector")
    selector.set(
        judge_mode="Decision Model",
        input_value="Summarize the attached contract.",
        decision_model=[{"provider": "TypeSafe", "name": "jev-latest"}],
        minimum_probability=0.6,
        use_openrouter_specs=False,
    )

    graph = Graph()
    for component in (router, gpt, claude, llama, selector):
        graph.add_component(component, component._id)
    graph.add_component_edge("router", ("true_result", "trigger"), "FakeModel-gpt")
    graph.add_component_edge("router", ("false_result", "trigger"), "FakeModel-llama")
    for model_node in ("FakeModel-gpt", "FakeModel-claude", "FakeModel-llama"):
        graph.add_component_edge(model_node, ("model_output", "models"), "selector")
    graph.prepare()
    yielded = [result.vertex.id async for result in graph.async_start() if hasattr(result, "vertex")]

    assert "selector" in yielded
    assert "FakeModel-llama" not in yielded
    # Only the models that ran are offered, by node ID, and only the chosen one answers.
    assert len(judge) == 1
    assert list(judge[0]["questions"]["decision"]["criteria"]) == ["FakeModel-gpt", "FakeModel-claude"]
    assert len(claude.built_model.calls) == 1
    assert len(gpt.built_model.calls) == 0
    assert not hasattr(llama, "built_model")
    # The workflow's tracing callbacks see the generation, which runs off the event loop.
    assert len(callback.model_runs) == 1

    evidence = selector._decision_evidence
    assert evidence["reason"] == "accepted"
    assert evidence["activated_branch"] == "FakeModel-claude"
    assert [(c["id"], c["label"], c["status"], c["status_reason"]) for c in evidence["candidates"]] == [
        ("FakeModel-gpt", "gpt-4o-mini", "eligible", None),
        ("FakeModel-claude", "claude-sonnet-4", "eligible", None),
        ("FakeModel-llama", "Fake Model", "unavailable", "excluded"),
    ]
    assert evidence["generation"]["status"] == "success"
    assert evidence["generation"]["candidate_id"] == "FakeModel-claude"


@pytest.mark.parametrize("judge_mode", ["Decision Model", "Language Model"])
async def test_the_selector_runs_when_only_one_model_is_on_the_branch_not_taken(monkeypatch, judge, judge_mode):
    """The If-Else reaches the selector only through the model it skipped, and the other models still feed it."""
    monkeypatch.setattr(LLMSelectorComponent, "get_langchain_callbacks", lambda _self: [])
    router = ConditionalRouterComponent(_id="router")
    router.set(input_text="go", match_text="stop", operator="equals")
    gpt = FakeModelComponent(_id="FakeModel-gpt").set(model_label="gpt-4o-mini")
    claude = FakeModelComponent(_id="FakeModel-claude").set(model_label="claude-sonnet-4")
    llama = LanguageModelComponent(_id="LanguageModelComponent-llama")
    llama.set(model=[{"provider": "Ollama", "name": "llama3"}])
    selector = LLMSelectorComponent(_id="selector")
    settings = {"judge_mode": judge_mode, "input_value": "Summarize the contract.", "use_openrouter_specs": False}
    if judge_mode == "Decision Model":
        settings["decision_model"] = [{"provider": "TypeSafe", "name": "jev-latest"}]
    else:
        settings["judge_llm"] = _Model(responses=["1"])
    selector.set(**settings)

    graph = Graph()
    for component in (router, gpt, claude, llama, selector):
        graph.add_component(component, component._id)
    graph.add_component_edge("router", ("true_result", "input_value"), "LanguageModelComponent-llama")
    for model_node in ("FakeModel-gpt", "FakeModel-claude", "LanguageModelComponent-llama"):
        graph.add_component_edge(model_node, ("model_output", "models"), "selector")
    graph.prepare()
    yielded = [result.vertex.id async for result in graph.async_start() if hasattr(result, "vertex")]

    assert "selector" in yielded
    assert "LanguageModelComponent-llama" not in yielded
    assert (len(gpt.built_model.calls), len(claude.built_model.calls)) == (0, 1)
    if judge_mode == "Decision Model":
        assert list(judge[0]["questions"]["decision"]["criteria"]) == ["FakeModel-gpt", "FakeModel-claude"]
        assert selector._decision_evidence["candidates"][2] == {
            "id": "LanguageModelComponent-llama",
            "label": "llama3",
            "provider": "ollama",
            "model": "llama3",
            "status": "unavailable",
            "status_reason": "excluded",
        }


async def test_a_blocked_decision_provider_is_recorded_as_evidence(monkeypatch, judge):
    """The engine checks provider policy before a component starts, so the selector has to make this check itself."""

    class _BlocksTypeSafe(BaseModelProviderPolicyService):
        def get_allowed_provider_ids(self, *, context, candidate_provider_ids, purpose):
            _ = context, purpose
            return frozenset(candidate_provider_ids) - {"typesafe"}

    service = _BlocksTypeSafe()
    monkeypatch.setattr("lfx.services.deps.get_model_provider_policy_service", lambda: service)
    gpt = FakeModelComponent(_id="FakeModel-gpt").set(model_label="gpt-4o-mini")
    claude = FakeModelComponent(_id="FakeModel-claude").set(model_label="claude-sonnet-4")
    selector = LLMSelectorComponent(_id="selector")
    selector.set(
        judge_mode="Decision Model",
        input_value="Summarize the attached contract.",
        decision_model=[{"provider": "TypeSafe", "name": "jev-latest"}],
        use_openrouter_specs=False,
    )
    graph = Graph()
    for component in (gpt, claude, selector):
        graph.add_component(component, component._id)
    for model_node in ("FakeModel-gpt", "FakeModel-claude"):
        graph.add_component_edge(model_node, ("model_output", "models"), "selector")
    graph.prepare()

    with pytest.raises(Exception, match="TypeSafe is blocked by the current model provider policy"):
        _ = [result async for result in graph.async_start()]

    assert judge == []
    assert (len(gpt.built_model.calls), len(claude.built_model.calls)) == (0, 0)
    evidence = selector._decision_evidence
    assert evidence["reason"] == "permission_denied"
    assert evidence["error"]["stage"] == "judgment"
    assert [candidate["status"] for candidate in evidence["candidates"]] == ["eligible", "eligible"]


async def test_edge_order_does_not_change_the_selected_node(monkeypatch, judge):
    monkeypatch.setattr(LLMSelectorComponent, "get_langchain_callbacks", lambda _self: [])
    selected = []
    for order in (("FakeModel-gpt", "FakeModel-claude"), ("FakeModel-claude", "FakeModel-gpt")):
        models = {
            "FakeModel-gpt": FakeModelComponent(_id="FakeModel-gpt").set(model_label="gpt-4o-mini"),
            "FakeModel-claude": FakeModelComponent(_id="FakeModel-claude").set(model_label="claude-sonnet-4"),
        }
        selector = LLMSelectorComponent(_id="selector")
        selector.set(
            judge_mode="Decision Model",
            input_value="Summarize the attached contract.",
            decision_model=[{"provider": "TypeSafe", "name": "jev-latest"}],
            use_openrouter_specs=False,
        )
        graph = Graph()
        for node_id in order:
            graph.add_component(models[node_id], node_id)
        graph.add_component(selector, "selector")
        for node_id in order:
            graph.add_component_edge(node_id, ("model_output", "models"), "selector")
        graph.prepare()
        _ = [result async for result in graph.async_start()]
        selected.append(selector._decision_evidence["activated_branch"])
        assert len(models["FakeModel-claude"].built_model.calls) == 1
        assert len(models["FakeModel-gpt"].built_model.calls) == 0
    assert selected == ["FakeModel-claude", "FakeModel-claude"]
    assert [list(payload["questions"]["decision"]["criteria"]) for payload in judge] == [
        ["FakeModel-gpt", "FakeModel-claude"],
        ["FakeModel-claude", "FakeModel-gpt"],
    ]


class FakeDualModelComponent(Component):
    """A model node with two model outputs, both connected to Language Models."""

    display_name = "Fake Dual Model"
    name = "FakeDualModel"

    outputs = [
        Output(display_name="Fast Model", name="fast_model", method="build_fast", group_outputs=True),
        Output(display_name="Careful Model", name="careful_model", method="build_careful", group_outputs=True),
    ]

    def build_fast(self) -> LanguageModel:
        self.fast = _Model(model_name="gpt-4o-mini", responses=["answer from gpt-4o-mini"])
        return self.fast

    def build_careful(self) -> LanguageModel:
        self.careful = _Model(model_name="claude-sonnet-4", responses=["answer from claude-sonnet-4"])
        return self.careful


async def test_each_output_of_one_node_is_its_own_candidate(monkeypatch):
    monkeypatch.setattr(LLMSelectorComponent, "get_langchain_callbacks", lambda _self: [])
    payloads = []

    def post(_url, *, json, **_kwargs):
        payloads.append(json)
        ids = list(json["questions"]["decision"]["criteria"])
        probabilities = {node_id: 0.8 if node_id.endswith(":careful_model") else 0.1 for node_id in ids}
        body = {"model": "jev-1.13.0", "answers": {"decision": {"type": "choice", "probabilities": probabilities}}}
        return httpx.Response(200, json=body, request=httpx.Request("POST", "https://decisions.test"))

    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    monkeypatch.setattr(providers, "provider_safe_httpx_post", post)

    dual = FakeDualModelComponent(_id="FakeDualModel-1")
    llama = FakeModelComponent(_id="FakeModel-llama").set(model_label="llama3")
    selector = LLMSelectorComponent(_id="selector")
    selector.set(
        judge_mode="Decision Model",
        input_value="Summarize the attached contract.",
        decision_model=[{"provider": "TypeSafe", "name": "jev-latest"}],
        use_openrouter_specs=False,
    )
    graph = Graph()
    for component in (dual, llama, selector):
        graph.add_component(component, component._id)
    graph.add_component_edge("FakeDualModel-1", ("fast_model", "models"), "selector")
    graph.add_component_edge("FakeDualModel-1", ("careful_model", "models"), "selector")
    graph.add_component_edge("FakeModel-llama", ("model_output", "models"), "selector")
    graph.prepare()
    _ = [result async for result in graph.async_start()]

    # The engine hands over both models of the dual node, and each keeps its own ID.
    assert [list(payload["questions"]["decision"]["criteria"]) for payload in payloads] == [
        ["FakeDualModel-1:fast_model", "FakeDualModel-1:careful_model", "FakeModel-llama"]
    ]
    assert selector._decision_evidence["activated_branch"] == "FakeDualModel-1:careful_model"
    assert (len(dual.fast.calls), len(dual.careful.calls), len(llama.built_model.calls)) == (0, 1, 0)
