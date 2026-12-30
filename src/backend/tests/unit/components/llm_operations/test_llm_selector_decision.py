"""LLM Selector in Decision Model mode: candidate identity, eligibility, selection policy, and generation.

The decision call runs through the real runtime and provider adapters; only the HTTP transport is
replaced, so every error and answer below is the one a provider's response would really produce.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from lfx.base.models.decisions import providers
from lfx.base.models.decisions.schema import DecisionConfigurationError, DecisionEvaluationError
from lfx.base.models.model import LCModelComponent
from lfx.base.models.provider_registry import resolve_provider_id
from lfx.components.llm_operations.llm_selector import (
    LLMSelectorComponent,
    ModelSelectionGenerationError,
    ModelSelectionUncertainError,
    _policy_identity,
)
from lfx.components.models_and_agents.language_model import LanguageModelComponent
from lfx.inputs.inputs import StrInput
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.services.model_provider_policy import BaseModelProviderPolicyService, ModelProviderPolicyError
from pydantic import Field

from tests.base import ComponentTestBaseWithoutClient

TYPESAFE = [{"provider": "TypeSafe", "name": "jev-latest"}]
OPENROUTER = [{"provider": "OpenRouter", "name": "openrouter/decider"}]
USER_ID = "00000000-0000-0000-0000-000000000001"
JUDGE_USAGE = {"input_tokens": 120, "output_tokens": 1, "total_tokens": 121}
GENERATION_USAGE = {"input_tokens": 5, "output_tokens": 7, "total_tokens": 12}


class _Model(FakeListChatModel):
    """A chat model that records its calls, reports token usage, and can fail."""

    model_name: str = "fake-model"
    calls: list = Field(default_factory=list)
    fail: bool = False

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls.append(messages)
        if self.fail:
            msg = "the provider is down"
            raise RuntimeError(msg)
        text = super()._call(messages, stop, run_manager, **kwargs)
        message = AIMessage(content=text, usage_metadata=GENERATION_USAGE)
        return ChatResult(generations=[ChatGeneration(message=message)])


def _model(name: str, *, fail: bool = False) -> _Model:
    return _Model(model_name=name, responses=[f"answer from {name}"], fail=fail)


class _Policy(BaseModelProviderPolicyService):
    """A policy that allows everything but the listed providers and model keys."""

    def __init__(self):
        super().__init__()
        self.blocked: set[str] = set()
        self.blocked_providers: set[str] = set()

    def get_allowed_provider_ids(self, *, context, candidate_provider_ids, purpose):
        _ = context, purpose
        return frozenset(candidate_provider_ids) - self.blocked_providers

    def get_blocked_model_keys(self, *, context, purpose):
        _ = context, purpose
        return frozenset(self.blocked)

    def block(self, provider: str, model_type: str, name: str) -> None:
        self.blocked.add(f"{resolve_provider_id(provider)}::{model_type}::{name}")
        # A real policy change drops cached snapshots too.
        self.invalidate()

    def block_provider(self, provider: str) -> None:
        self.blocked_providers.add(resolve_provider_id(provider))
        self.invalidate()


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    """Test keys only: the transport is always replaced, so no request leaves the machine."""
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(LLMSelectorComponent, "get_langchain_callbacks", lambda _self: [])


@pytest.fixture
def policy(monkeypatch):
    service = _Policy()
    monkeypatch.setattr("lfx.services.deps.get_model_provider_policy_service", lambda: service)
    return service


class _Judge:
    """The decision provider's HTTP endpoint. ``outcome`` is probabilities in option order, a body, or an error."""

    def __init__(self, monkeypatch, outcome, *, on_call=None):
        self.outcome = outcome
        self.on_call = on_call
        self.payloads: list[dict] = []
        monkeypatch.setattr(providers, "provider_safe_httpx_post", self)

    @property
    def calls(self) -> int:
        return len(self.payloads)

    def option_ids(self, index: int = 0) -> list[str]:
        return list(self.payloads[index]["questions"]["decision"]["criteria"])

    def __call__(self, _url, *, json, **_kwargs):
        self.payloads.append(json)
        if self.on_call is not None:
            self.on_call()
        outcome = self.outcome(json) if callable(self.outcome) else self.outcome
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, httpx.Response):
            return outcome
        if isinstance(outcome, tuple):
            ids = list(json["questions"]["decision"]["criteria"])
            outcome = _answer(dict(zip(ids, outcome, strict=True)))
        return httpx.Response(200, json=outcome, request=httpx.Request("POST", "https://decisions.test"))


def _answer(probabilities: dict, **fields) -> dict:
    decision = {"type": "choice", "probabilities": probabilities, **fields}
    return {"model": "jev-1.13.0", "answers": {"decision": decision}, "usage": JUDGE_USAGE}


def _selector(
    models,
    *,
    action="Stop with error",
    fallback=None,
    minimum_probability=0.5,
    decision_model=None,
    use_openrouter_specs=False,
    **fields,
) -> LLMSelectorComponent:
    selector = LLMSelectorComponent(_user_id=USER_ID)
    selector.set(
        judge_mode="Decision Model",
        input_value="Summarize the attached contract in two sentences.",
        decision_model=decision_model or TYPESAFE,
        minimum_probability=minimum_probability,
        selection_failure_action=action,
        use_openrouter_specs=use_openrouter_specs,
        **fields,
    )
    selector.models = models
    selector.fallback_model = fallback
    selector.logged = []
    selector.log = lambda message, name=None: selector.logged.append((name, message))
    selector._pre_run_setup()
    return selector


def _node(node_id, model=None, *, component=None, display_name="Language Model", built=True, params=None):
    return SimpleNamespace(
        id=node_id,
        built=built,
        display_name=display_name,
        custom_component=component,
        results={"model_output": model} if built else {},
        params=params or {},
    )


def _wire(selector, nodes, *, fallback_node=None, excluded=(), others=()):
    """Connect ``nodes`` to Language Models and ``fallback_node`` to Fallback Model, as a graph would.

    ``others`` are nodes in the flow that aren't connected to Language Models.
    """
    vertices = {node.id: node for node in [*nodes, *others]}

    def get_vertex(vertex_id):
        if vertex_id not in vertices:
            msg = f"Vertex {vertex_id} not found"
            raise ValueError(msg)
        return vertices[vertex_id]

    def edge(source_id, param):
        return SimpleNamespace(
            source_id=source_id, target_param=param, source_handle=SimpleNamespace(name="model_output")
        )

    edges = [edge(node.id, "models") for node in nodes]
    if fallback_node is not None:
        edges.append(edge(fallback_node, "fallback_model"))
    graph = SimpleNamespace(
        get_vertex=get_vertex, conditionally_excluded_vertices=set(excluded), context={}, user_id=USER_ID
    )
    selector._vertex = SimpleNamespace(incoming_edges=edges, graph=graph)
    # The engine's list input (Vertex._build_list_of_vertices_and_update_params) skips an excluded node only
    # when it never built. A built node passes its result on, even when it is excluded now and holds a result
    # from an earlier run, such as an earlier loop pass. A node that never built sends no model here.
    selector.models = [node.results["model_output"] for node in nodes if node.built]
    return selector


def _language_model_node(node_id, provider, name):
    """A unified Language Model node, built, whose model is the fake ``name``."""
    component = LanguageModelComponent(_id=node_id)
    component.set(model=[{"provider": provider, "name": name}])
    return _node(node_id, _model(name), component=component)


class _LegacyCohereModel(LCModelComponent):
    """A legacy provider node: its provider comes from the component itself, not a unified model selection."""

    display_name = "Cohere Language Models"
    model_provider_id = "Cohere"
    inputs = [*LCModelComponent.get_base_inputs(), StrInput(name="model_name", value="command-r")]

    def build_model(self):
        return _model(self.model_name)


def _legacy_model_node(node_id, name):
    """A built legacy Cohere node whose model is the fake ``name``."""
    component = _LegacyCohereModel(_id=node_id)
    component.set(model_name=name)
    return _node(node_id, _model(name), component=component, display_name="Cohere")


def _evidence(selector) -> dict:
    return selector._decision_evidence


def _ran(*models) -> list[int]:
    return [len(model.calls) for model in models]


class TestLLMSelectorComponent(ComponentTestBaseWithoutClient):
    """The shared component checks, in Language Model mode with offline fake models."""

    @pytest.fixture
    def component_class(self):
        return LLMSelectorComponent

    @pytest.fixture
    def default_kwargs(self):
        return {
            "models": [_model("gpt-4o-mini"), _model("claude-sonnet-4")],
            "input_value": "Summarize the attached contract in two sentences.",
            "judge_llm": FakeListChatModel(responses=["1"]),
            "use_openrouter_specs": False,
        }

    @pytest.fixture
    def file_names_mapping(self):
        """Return an empty list since this component doesn't have version-specific files."""
        return []


class TestSelection:
    async def test_accepted_winner_answers_and_every_output_shares_one_judgment(self, monkeypatch):
        fast, careful = _model("gpt-4o-mini"), _model("claude-sonnet-4")
        judge = _Judge(monkeypatch, (0.2, 0.8))
        selector = _selector([fast, careful])

        answer = await selector.route_to_model()
        [info] = await selector.get_selected_model_info()
        decision = await selector.get_routing_decision()

        assert answer.text == "answer from claude-sonnet-4"
        assert _ran(fast, careful) == [0, 1]
        assert judge.calls == 1
        assert judge.payloads[0]["state"] == "Summarize the attached contract in two sentences."
        assert judge.payloads[0]["questions"]["decision"]["criteria"] == {
            "model_1": "gpt-4o-mini",
            "model_2": "claude-sonnet-4",
        }
        evidence = _evidence(selector)
        assert evidence["reason"] == "accepted"
        assert evidence["selection_source"] == "decision"
        assert evidence["activated_branch"] == evidence["top_outcome"] == "model_2"
        assert evidence["applied_threshold"] == 0.5
        assert evidence["route_thresholds"] == {"model_1": 0.5, "model_2": 0.5}
        assert evidence["result"]["probabilities"] == {"model_1": 0.2, "model_2": 0.8}
        assert evidence["error"] is None
        assert evidence["judgment"]["usage"] == JUDGE_USAGE
        assert isinstance(evidence["judgment"]["duration_ms"], int)
        assert evidence["judgment"]["error"] is None
        assert evidence["generation"]["status"] == "success"
        assert evidence["generation"]["candidate_id"] == "model_2"
        assert evidence["generation"]["usage"] == GENERATION_USAGE
        assert evidence["generation"]["error"] is None
        # Judgment and generation are separate calls, so the node's badge shows both.
        assert selector._token_usage.total_tokens == 121 + 12
        assert isinstance(info, Data)
        assert info.data["candidate_id"] == "model_2"
        assert info.data["selection_source"] == "decision"
        assert info.data["reason"] == "accepted"
        assert info.data["decision"]["producer"] == "llm_selector"
        assert "- Selection Source: decision" in decision.text
        assert "- Selected Model Probability: 0.80" in decision.text
        assert "- Generation: success" in decision.text
        assert [name for name, _ in selector.logged] == ["Decision evidence"]

    async def test_the_question_follows_the_optimization_preference(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        selector = _selector([_model("a"), _model("b")], optimization="cost")
        await selector.route_to_model()
        assert judge.payloads[0]["questions"]["decision"]["instructions"] == (
            "Which model should answer this input? Prefer the lowest cost."
        )

    async def test_openrouter_specs_describe_each_option_sent_to_the_decision_model(self, monkeypatch):
        """Use OpenRouter Specs is on by default: the cached specs become each option's description."""
        catalog = {
            "openai/gpt-4o-mini": {
                "id": "openai/gpt-4o-mini",
                "name": "OpenAI: GPT-4o-mini",
                "top_provider": {"context_length": 128000},
                "pricing": {"prompt": "0.00000015", "completion": "0.0000006"},
                "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
            },
            "acme/wide": {"id": "acme/wide", "name": "Acme: Wide", "architecture": {"input_modalities": ["x" * 600]}},
        }
        fetches = []

        async def fetch(selector):
            fetches.append(selector)
            selector._models_api_cache = catalog
            selector._model_name_to_api_id = {"gpt-4o-mini": "openai/gpt-4o-mini", "wide": "acme/wide"}

        monkeypatch.setattr(LLMSelectorComponent, "_fetch_openrouter_models_data", fetch)
        judge = _Judge(monkeypatch, (0.8, 0.1, 0.1))
        selector = _selector([_model("gpt-4o-mini"), _model("unlisted"), _model("wide")], use_openrouter_specs=True)

        await selector.route_to_model()
        [info] = await selector.get_selected_model_info()

        assert len(fetches) == 1
        summary = (
            "Context 128000 tokens; $0.15 per 1M prompt tokens; $0.6 per 1M completion tokens; "
            "Input: text, image; Output: text"
        )
        descriptions = [option["description"] for option in _evidence(selector)["options"]]
        assert descriptions[:2] == [summary, ""]
        # A long summary is capped at 500 characters.
        assert len(descriptions[2]) == 500
        assert descriptions[2].startswith("Input: xxx")
        assert descriptions[2].endswith("...")
        # The TypeSafe adapter sends "label: description", or the label alone when there is no description.
        assert judge.payloads[0]["questions"]["decision"]["criteria"] == {
            "model_1": f"gpt-4o-mini: {summary}",
            "model_2": "unlisted",
            "model_3": f"wide: {descriptions[2]}",
        }
        assert info.data["id"] == "openai/gpt-4o-mini"
        assert "- Specifications Source: OpenRouter API" in (await selector.get_routing_decision()).text

    async def test_evidence_is_a_superset_of_the_smart_router_evidence_and_rides_on_the_artifact(self, monkeypatch):
        _Judge(monkeypatch, (0.9, 0.1))
        selector = _selector([_model("a"), _model("b")])
        answer = await selector.route_to_model()

        artifact = selector._build_artifact(answer)
        decision = artifact["raw"]["decision"]
        assert artifact["type"] == "object"
        assert artifact["raw"]["message"] == "answer from a"
        for key in ("kind", "question", "options", "route_thresholds", "error_action", "reason", "result", "error"):
            assert key in decision, key
        for key in ("producer", "candidates", "fallback_candidate", "selection_source", "judgment", "generation"):
            assert key in decision, key
        assert decision["error_action"] == "Stop with error"


class TestCandidateIdentity:
    async def test_ids_are_node_ids_and_reordering_selects_the_same_model(self, monkeypatch):
        def answer(payload):
            ids = payload["questions"]["decision"]["criteria"]
            return _answer({node_id: 0.9 if node_id.endswith("d3E4f") else 0.1 for node_id in ids})

        judge = _Judge(monkeypatch, answer)
        for order in ((0, 1), (1, 0)):
            fast, careful = _model("gpt-4o-mini"), _model("claude-sonnet-4")
            nodes = [_node("LanguageModelComponent-a1B2c", fast), _node("LanguageModelComponent-d3E4f", careful)]
            selector = _wire(_selector([]), [nodes[i] for i in order])
            await selector.route_to_model()
            assert _ran(fast, careful) == [0, 1]
            assert _evidence(selector)["activated_branch"] == "LanguageModelComponent-d3E4f"
        assert judge.option_ids(0) == ["LanguageModelComponent-a1B2c", "LanguageModelComponent-d3E4f"]
        assert judge.option_ids(1) == ["LanguageModelComponent-d3E4f", "LanguageModelComponent-a1B2c"]

    async def test_same_model_names_get_labels_unique_ignoring_case(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.7, 0.1, 0.1, 0.1))
        nodes = [
            _node("LanguageModelComponent-a1B2c", _model("gpt-4o-mini"), display_name="Drafts"),
            _node("LanguageModelComponent-d3E4f", _model("GPT-4o-mini"), display_name="Reviews"),
            _node("LanguageModelComponent-g5H6i", _model("claude"), display_name="Language Model"),
            _node("LanguageModelComponent-j7K8l", _model("claude"), display_name="Language Model"),
        ]
        selector = _wire(_selector([]), nodes)
        await selector.route_to_model()
        labels = list(judge.payloads[0]["questions"]["decision"]["criteria"].values())
        assert labels == [
            "gpt-4o-mini (Drafts)",
            "GPT-4o-mini (Reviews)",
            "claude (g5H6i)",
            "claude (j7K8l)",
        ]

    async def test_the_same_node_twice_is_one_candidate(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        first, second = _model("a"), _model("b")
        nodes = [_node("Model-1", first), _node("Model-2", second)]
        selector = _wire(_selector([]), nodes)
        selector.models = [first, first, second]
        await selector.route_to_model()
        assert judge.option_ids() == ["Model-1", "Model-2"]

    async def test_each_output_of_a_node_with_several_models_is_its_own_candidate(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.1, 0.2, 0.7))
        fast, smart, other = _model("fast"), _model("smart"), _model("other")
        dual = SimpleNamespace(
            id="DualModel-1",
            built=True,
            display_name="Dual",
            custom_component=None,
            results={"fast": fast, "smart": smart},
        )
        single = _node("Model-2", other)
        selector = _wire(_selector([]), [single])
        edges = [
            SimpleNamespace(source_id="DualModel-1", target_param="models", source_handle=SimpleNamespace(name=name))
            for name in ("fast", "smart")
        ]
        fallback_edge = SimpleNamespace(
            source_id="DualModel-1", target_param="fallback_model", source_handle=SimpleNamespace(name="smart")
        )
        selector._vertex.incoming_edges = [*edges, *selector._vertex.incoming_edges, fallback_edge]
        vertices = {"DualModel-1": dual, "Model-2": single}
        selector._vertex.graph.get_vertex = vertices.__getitem__
        selector.models = [fast, smart, other]
        selector.set(selection_failure_action="Use fallback model", minimum_probability=0.8)

        await selector.route_to_model()

        assert judge.option_ids() == ["DualModel-1:fast", "DualModel-1:smart", "Model-2"]
        evidence = _evidence(selector)
        # The fallback edge comes from the smart output, so the smart model answers, not the fast one.
        assert (evidence["fallback_candidate"], evidence["activated_branch"]) == ("DualModel-1:smart",) * 2
        assert _ran(fast, smart, other) == [0, 1, 0]


class TestUncertainty:
    @pytest.mark.parametrize(
        ("probabilities", "reason", "lower_threshold_helps"),
        [((0.55, 0.45), "below_minimum_probability", True), ((0.5, 0.5), "tied_top_probability", False)],
    )
    async def test_stop_raises_and_no_model_answers(self, monkeypatch, probabilities, reason, lower_threshold_helps):
        _Judge(monkeypatch, probabilities)
        first, second = _model("a"), _model("b")
        selector = _selector([first, second], minimum_probability=0.6)
        with pytest.raises(ModelSelectionUncertainError) as raised:
            await selector.route_to_model()
        assert raised.value.reason == reason
        # A tie fails at every threshold, so only the below-threshold message suggests lowering it.
        assert ("Lower Minimum Probability" in str(raised.value)) is lower_threshold_helps
        assert "Selection Failure Action to Use fallback model" in str(raised.value)
        assert _ran(first, second) == [0, 0]
        evidence = _evidence(selector)
        assert evidence["reason"] == reason
        assert evidence["error"]["stage"] == "judgment"
        assert evidence["error"]["category"] == "uncertain"
        assert evidence["generation"] is None
        # The run stopped, and the evidence still reached the logs.
        assert [name for name, _ in selector.logged] == ["Decision evidence"]

    @pytest.mark.parametrize(
        ("probabilities", "reason"),
        [((0.55, 0.45), "below_minimum_probability"), ((0.5, 0.5), "tied_top_probability")],
    )
    async def test_fallback_answers_and_keeps_the_reason(self, monkeypatch, probabilities, reason):
        _Judge(monkeypatch, probabilities)
        first, second = _model("a"), _model("b")
        selector = _selector([first, second], minimum_probability=0.6, action="Use fallback model", fallback=second)
        answer = await selector.route_to_model()
        assert answer.text == "answer from b"
        assert _ran(first, second) == [0, 1]
        evidence = _evidence(selector)
        assert evidence["reason"] == reason
        assert evidence["selection_source"] == "fallback"
        assert evidence["fallback_candidate"] == evidence["activated_branch"] == "model_2"


_INVALID_ANSWERS = {
    "missing_id": lambda ids: _answer({ids[0]: 1.0}),
    "extra_id": lambda ids: _answer({ids[0]: 0.5, ids[1]: 0.25, "model_9": 0.25}),
    "choice_is_not_the_top": lambda ids: _answer({ids[0]: 0.7, ids[1]: 0.3}, choice=ids[1]),
    "probabilities_do_not_sum_to_one": lambda ids: _answer({ids[0]: 0.7, ids[1]: 0.7}),
}


def _invalid(name):
    return lambda payload: _INVALID_ANSWERS[name](list(payload["questions"]["decision"]["criteria"]))


class TestInvalidAnswers:
    @pytest.mark.parametrize("name", list(_INVALID_ANSWERS))
    async def test_stop_raises_invalid_response_and_no_model_answers(self, monkeypatch, name):
        _Judge(monkeypatch, _invalid(name))
        first, second = _model("a"), _model("b")
        selector = _selector([first, second])
        with pytest.raises(DecisionEvaluationError) as raised:
            await selector.route_to_model()
        assert raised.value.category == "invalid_response"
        assert _ran(first, second) == [0, 0]
        assert _evidence(selector)["reason"] == "evaluation_error"
        assert _evidence(selector)["error"]["category"] == "invalid_response"

    @pytest.mark.parametrize("name", list(_INVALID_ANSWERS))
    async def test_fallback_on_the_second_model_proves_there_is_no_first_model_default(self, monkeypatch, name):
        _Judge(monkeypatch, _invalid(name))
        first, second = _model("a"), _model("b")
        selector = _selector([first, second], action="Use fallback model", fallback=second)
        answer = await selector.route_to_model()
        assert answer.text == "answer from b"
        assert _ran(first, second) == [0, 1]
        evidence = _evidence(selector)
        assert evidence["reason"] == "evaluation_error"
        assert evidence["selection_source"] == "fallback"
        assert evidence["error"] == {
            "stage": "judgment",
            "category": "invalid_response",
            "message": evidence["error"]["message"],
        }
        assert evidence["result"] is None


def _request():
    return httpx.Request("POST", "https://decisions.test")


_EVALUATOR_FAILURES = {
    "timeout": (httpx.ReadTimeout("timed out", request=_request()), "timeout"),
    "transport": (httpx.ConnectError("connection refused", request=_request()), "transport"),
    "http_error": (httpx.Response(503, json={}, request=_request()), "http_error"),
    "input_too_large": (httpx.Response(413, json={}, request=_request()), "input_too_large"),
}


class TestEvaluatorFailures:
    @pytest.mark.parametrize("name", list(_EVALUATOR_FAILURES))
    async def test_stop_re_raises_the_adapter_error(self, monkeypatch, name):
        outcome, category = _EVALUATOR_FAILURES[name]
        _Judge(monkeypatch, outcome)
        first, second = _model("a"), _model("b")
        selector = _selector([first, second])
        with pytest.raises(DecisionEvaluationError) as raised:
            await selector.route_to_model()
        assert raised.value.category == category
        assert _ran(first, second) == [0, 0]
        evidence = _evidence(selector)
        assert evidence["reason"] == "evaluation_error"
        assert evidence["error"]["stage"] == "judgment"
        assert evidence["error"]["category"] == category
        assert evidence["judgment"]["error"] == evidence["error"]

    @pytest.mark.parametrize("name", list(_EVALUATOR_FAILURES))
    async def test_fallback_answers(self, monkeypatch, name):
        outcome, category = _EVALUATOR_FAILURES[name]
        _Judge(monkeypatch, outcome)
        first, second = _model("a"), _model("b")
        selector = _selector([first, second], action="Use fallback model", fallback=second)
        assert (await selector.route_to_model()).text == "answer from b"
        assert _ran(first, second) == [0, 1]
        evidence = _evidence(selector)
        assert (evidence["reason"], evidence["selection_source"]) == ("evaluation_error", "fallback")
        assert evidence["error"]["category"] == category
        assert evidence["judgment"]["error"] == evidence["error"]
        assert evidence["generation"]["error"] is None
        # No answer came back, so no judge tokens were counted.
        assert selector._token_usage.total_tokens == 12
        # The decision model was called and failed; Routing Decision says so rather than "Not called".
        assert f"- Decision Model: Failed ({category})" in (await selector.get_routing_decision()).text

    async def test_a_failing_fallback_keeps_the_judgment_error(self, monkeypatch):
        _Judge(monkeypatch, httpx.ReadTimeout("timed out", request=_request()))
        first, broken = _model("a"), _model("b", fail=True)
        selector = _selector([first, broken], action="Use fallback model", fallback=broken)
        with pytest.raises(ModelSelectionGenerationError, match="It was used because the decision model failed"):
            await selector.route_to_model()
        evidence = _evidence(selector)
        # The run stopped at generation, and the judgment still says why the fallback ran.
        assert evidence["reason"] == "evaluation_error"
        assert (evidence["error"]["stage"], evidence["error"]["category"]) == ("generation", "generation_error")
        assert evidence["generation"]["error"] == evidence["error"]
        assert evidence["judgment"]["error"]["stage"] == "judgment"
        assert evidence["judgment"]["error"]["category"] == "timeout"
        assert evidence["result"] is None
        assert "- Decision Model: Failed (timeout)" in (await selector.get_routing_decision()).text

    @pytest.mark.parametrize("action", ["Stop with error", "Use fallback model"])
    async def test_refusal(self, monkeypatch, action):
        _Judge(monkeypatch, {"model": "decider", "answers": {"decision": {"type": "refusal"}}, "usage": JUDGE_USAGE})
        first, second = _model("a"), _model("b")
        selector = _selector([first, second], decision_model=OPENROUTER, action=action, fallback=second)
        if action == "Stop with error":
            with pytest.raises(DecisionEvaluationError) as raised:
                await selector.route_to_model()
            assert raised.value.category == "refusal"
            assert "declined to choose a model" in str(raised.value)
            assert _ran(first, second) == [0, 0]
            assert selector._token_usage.total_tokens == 121
        else:
            assert (await selector.route_to_model()).text == "answer from b"
            assert _evidence(selector)["selection_source"] == "fallback"
            # A refusal is billed too.
            assert selector._token_usage.total_tokens == 121 + 12
        assert _evidence(selector)["reason"] == "refusal"
        assert _evidence(selector)["result"]["status"] == "refusal"


class TestHardFailuresIgnoreTheFallback:
    """A missing or rejected key, a blocked model, or invalid settings stop the run whatever the action says."""

    @staticmethod
    def _fallback_selector(**fields):
        first, second = _model("a"), _model("b")
        return _selector([first, second], action="Use fallback model", fallback=second, **fields), first, second

    async def test_policy_blocked_decision_model(self, monkeypatch, policy):
        policy.block("TypeSafe", "decision", "jev-latest")
        judge = _Judge(monkeypatch, (0.9, 0.1))
        selector, first, second = self._fallback_selector()
        with pytest.raises(ModelProviderPolicyError):
            await selector.route_to_model()
        assert judge.calls == 0
        assert _ran(first, second) == [0, 0]
        assert _evidence(selector)["reason"] == "permission_denied"
        assert _evidence(selector)["error"]["stage"] == "judgment"

    @pytest.mark.parametrize("candidates", [2, 1])
    async def test_policy_blocked_decision_provider(self, monkeypatch, policy, candidates):
        """The run stops even with one candidate, which needs no decision, because the settings aren't allowed."""
        policy.block_provider("TypeSafe")
        judge = _Judge(monkeypatch, (0.9, 0.1))
        models = [_model("a"), _model("b")][:candidates]
        selector = _selector(models, action="Use fallback model", fallback=models[0])
        with pytest.raises(ModelProviderPolicyError, match="TypeSafe is blocked by the current model provider policy"):
            await selector.route_to_model()
        assert judge.calls == 0
        assert _ran(*models) == [0] * candidates
        evidence = _evidence(selector)
        assert evidence["reason"] == "permission_denied"
        assert evidence["error"]["stage"] == "judgment"
        assert [candidate["status"] for candidate in evidence["candidates"]] == ["eligible"] * candidates

    async def test_missing_key(self, monkeypatch):
        monkeypatch.delenv("TYPESAFE_API_KEY")
        monkeypatch.delenv("LANGFLOW_TYPESAFE_API_KEY", raising=False)
        judge = _Judge(monkeypatch, (0.9, 0.1))
        selector, first, second = self._fallback_selector()
        with pytest.raises(DecisionConfigurationError, match="TypeSafe API key"):
            await selector.route_to_model()
        assert judge.calls == 0
        assert _ran(first, second) == [0, 0]
        assert _evidence(selector)["reason"] == "configuration_error"

    @pytest.mark.parametrize("status", [401, 402, 403])
    async def test_rejected_key(self, monkeypatch, status):
        _Judge(monkeypatch, httpx.Response(status, json={}, request=_request()))
        selector, first, second = self._fallback_selector()
        with pytest.raises(PermissionError):
            await selector.route_to_model()
        assert _ran(first, second) == [0, 0]
        assert _evidence(selector)["reason"] == "permission_denied"

    async def test_switched_off_decision_model(self, monkeypatch):
        from lfx.base.models import unified_models

        monkeypatch.setattr(unified_models, "is_decision_model_switched_off", lambda *_args: True)
        judge = _Judge(monkeypatch, (0.9, 0.1))
        selector, first, second = self._fallback_selector()
        with pytest.raises(DecisionConfigurationError, match="switched off"):
            await selector.route_to_model()
        assert judge.calls == 0
        assert _ran(first, second) == [0, 0]

    @pytest.mark.parametrize(
        ("fields", "match"),
        [
            ({"minimum_probability": 1.5}, "Minimum Probability must be a number from 0 to 1"),
            ({"minimum_probability": None}, "Enter a Minimum Probability"),
            ({"decision_timeout": 0}, "Decision Timeout must be more than 0"),
            ({"decision_timeout": 301}, "Decision Timeout must be more than 0"),
            ({"selection_failure_action": "Pick the first model"}, "Unknown Selection Failure Action"),
            ({"optimization": "vibes"}, "Unknown Optimization"),
            ({"input_value": "   "}, "Enter an Input"),
            ({"decision_model": [{"provider": "TypeSafe"}]}, "Pick a Decision Model"),
        ],
    )
    async def test_invalid_settings(self, monkeypatch, fields, match):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        selector, first, second = self._fallback_selector()
        selector.set(**fields)
        with pytest.raises(DecisionConfigurationError, match=match):
            await selector.route_to_model()
        assert judge.calls == 0
        assert _ran(first, second) == [0, 0]
        assert _evidence(selector)["reason"] == "configuration_error"


class TestEligibility:
    async def test_a_value_that_is_not_a_model_names_its_node(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        model = _model("a")
        nodes = [
            _node("LanguageModelComponent-a1B2c", model),
            _node("TextInput-x1Y2z", "plain text", display_name="Notes"),
        ]
        selector = _wire(_selector([]), nodes)
        with pytest.raises(DecisionConfigurationError, match="Notes isn't a language model"):
            await selector.route_to_model()
        assert judge.calls == 0
        assert _ran(model) == [0]

    @pytest.mark.parametrize(
        ("excluded", "built", "status_reason"),
        [(True, False, "excluded"), (True, True, "excluded"), (False, False, "not_built")],
        ids=["excluded", "excluded_with_an_earlier_result", "not_built"],
    )
    async def test_an_unavailable_model_is_recorded_and_never_offered(
        self, monkeypatch, excluded, built, status_reason
    ):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        first, second, stale = _model("a"), _model("b"), _model("llama3")
        nodes = [
            _node("Model-1", first),
            _node("Model-2", second),
            _node("Model-3", stale if built else None, built=built, display_name="Ollama"),
        ]
        selector = _wire(_selector([]), nodes, excluded={"Model-3"} if excluded else ())
        await selector.route_to_model()
        assert judge.option_ids() == ["Model-1", "Model-2"]
        assert _ran(first, second, stale) == [1, 0, 0]
        # The stale model from an earlier run gets no made-up ID: its node is recorded once, as unavailable.
        assert [c["id"] for c in _evidence(selector)["candidates"]] == ["Model-1", "Model-2", "Model-3"]
        assert _evidence(selector)["candidates"][2] == {
            "id": "Model-3",
            "label": "Ollama",
            "provider": None,
            "model": None,
            "status": "unavailable",
            "status_reason": status_reason,
        }

    @pytest.mark.parametrize(
        ("component", "params", "expected"),
        [
            (
                LanguageModelComponent(_id="Model-3"),
                {"model": [{"provider": "Ollama", "name": "llama3"}]},
                ("llama3", "ollama", "llama3"),
            ),
            (_LegacyCohereModel(_id="Model-3"), {"model_name": "command-a"}, ("command-a", "cohere", "command-a")),
        ],
        ids=["language_model", "legacy_provider"],
    )
    async def test_an_unavailable_model_keeps_its_provider_and_name(self, monkeypatch, component, params, expected):
        """A node that never ran still holds its settings, but its component was never given them."""
        _Judge(monkeypatch, (0.9, 0.1))
        nodes = [
            _node("Model-1", _model("a")),
            _node("Model-2", _model("b")),
            _node("Model-3", component=component, built=False, params=params),
        ]
        selector = _wire(_selector([]), nodes, excluded={"Model-3"})
        await selector.route_to_model()
        unavailable = _evidence(selector)["candidates"][2]
        assert (unavailable["label"], unavailable["provider"], unavailable["model"]) == expected

    async def test_a_policy_blocked_candidate_stops_before_the_judge(self, monkeypatch, policy):
        policy.block("OpenAI", "llm", "gpt-4o-mini")
        judge = _Judge(monkeypatch, (0.1, 0.9))
        nodes = [
            _language_model_node("LanguageModelComponent-a1B2c", "OpenAI", "gpt-4o-mini"),
            _language_model_node("LanguageModelComponent-d3E4f", "Anthropic", "claude-sonnet-4"),
        ]
        selector = _wire(_selector([]), nodes, fallback_node="LanguageModelComponent-d3E4f")
        selector.set(selection_failure_action="Use fallback model")
        with pytest.raises(ModelProviderPolicyError):
            await selector.route_to_model()
        assert judge.calls == 0
        evidence = _evidence(selector)
        assert evidence["reason"] == "permission_denied"
        assert [(c["id"], c["provider"], c["status"]) for c in evidence["candidates"]] == [
            ("LanguageModelComponent-a1B2c", "openai", "blocked"),
            ("LanguageModelComponent-d3E4f", "anthropic", "eligible"),
        ]

    async def test_a_legacy_provider_node_is_checked_by_its_own_provider_and_model(self, monkeypatch, policy):
        legacy = _legacy_model_node("CohereModel-a1B2c", "command-r")
        assert _policy_identity(legacy.custom_component, None) == ("cohere", ("command-r",))
        policy.block("Cohere", "llm", "command-r")
        judge = _Judge(monkeypatch, (0.1, 0.9))
        nodes = [legacy, _language_model_node("LanguageModelComponent-d3E4f", "Anthropic", "claude-sonnet-4")]
        selector = _wire(_selector([]), nodes)
        with pytest.raises(ModelProviderPolicyError):
            await selector.route_to_model()
        assert judge.calls == 0
        assert [(c["id"], c["provider"], c["model"], c["status"]) for c in _evidence(selector)["candidates"]] == [
            ("CohereModel-a1B2c", "cohere", "command-r", "blocked"),
            ("LanguageModelComponent-d3E4f", "anthropic", "claude-sonnet-4", "eligible"),
        ]

    async def test_no_model_ran(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        nodes = [_node("Model-1", None, built=False), _node("Model-2", None, built=False)]
        selector = _wire(_selector([]), nodes, excluded={"Model-1", "Model-2"})
        with pytest.raises(DecisionConfigurationError, match="None of the models connected"):
            await selector.route_to_model()
        assert judge.calls == 0

    async def test_no_model_connected(self, monkeypatch):
        _Judge(monkeypatch, (0.9, 0.1))
        with pytest.raises(DecisionConfigurationError, match="Connect at least one language model"):
            await _selector([]).route_to_model()

    async def test_one_eligible_model_answers_without_a_judge_call(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        only = _model("a")
        nodes = [_node("Model-1", only), _node("Model-2", None, built=False)]
        selector = _wire(_selector([]), nodes, excluded={"Model-2"})
        assert (await selector.route_to_model()).text == "answer from a"
        assert judge.calls == 0
        evidence = _evidence(selector)
        assert (evidence["reason"], evidence["selection_source"]) == ("only_eligible_candidate", "only_candidate")
        assert evidence["judgment"] is None
        assert selector._token_usage.total_tokens == 12
        assert "- Decision Model: Not called" in (await selector.get_routing_decision()).text


class TestFallbackValidation:
    """Every check runs before the judge, so a broken fallback never costs a decision call."""

    async def test_no_fallback_connected(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        selector = _selector([_model("a"), _model("b")], action="Use fallback model")
        with pytest.raises(DecisionConfigurationError, match="Connect a Fallback Model"):
            await selector.route_to_model()
        assert judge.calls == 0

    async def test_a_fallback_that_is_not_a_candidate(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        selector = _selector([_model("a"), _model("b")], action="Use fallback model", fallback=_model("c"))
        with pytest.raises(DecisionConfigurationError, match="Language Models too"):
            await selector.route_to_model()
        assert judge.calls == 0

    async def test_a_fallback_node_not_connected_to_language_models(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        nodes = [_node("Model-1", _model("a")), _node("Model-2", _model("b"))]
        selector = _wire(_selector([]), nodes, fallback_node="Model-3", others=[_node("Model-3", _model("c"))])
        selector.set(selection_failure_action="Use fallback model")
        with pytest.raises(DecisionConfigurationError, match="Language Models too"):
            await selector.route_to_model()
        assert judge.calls == 0

    @pytest.mark.parametrize("built", [False, True], ids=["never_built", "excluded_with_an_earlier_result"])
    async def test_an_unavailable_fallback(self, monkeypatch, built):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        nodes = [
            _node("Model-1", _model("a")),
            _node("Model-2", _model("b")),
            _node("Model-3", _model("c") if built else None, built=built, display_name="Backup"),
        ]
        selector = _wire(_selector([]), nodes, fallback_node="Model-3", excluded={"Model-3"})
        selector.set(selection_failure_action="Use fallback model")
        with pytest.raises(DecisionConfigurationError, match="Backup, didn't run"):
            await selector.route_to_model()
        assert judge.calls == 0


class TestGeneration:
    async def test_a_failing_selected_model_is_a_generation_error_and_nothing_else_runs(self, monkeypatch):
        _Judge(monkeypatch, (0.1, 0.9))
        first, broken = _model("a"), _model("b", fail=True)
        selector = _selector([first, broken], action="Use fallback model", fallback=first)
        with pytest.raises(ModelSelectionGenerationError) as raised:
            await selector.route_to_model()
        error = raised.value
        assert (error.candidate_id, error.selection_source) == ("model_2", "decision")
        assert isinstance(error.__cause__, RuntimeError)
        assert "The selected model b failed to answer: the provider is down" in str(error)
        assert "probability 0.90" in str(error)
        # One attempt only, and never the fallback.
        assert _ran(first, broken) == [0, 1]
        evidence = _evidence(selector)
        assert evidence["reason"] == "accepted"
        assert evidence["result"]["probabilities"] == {"model_1": 0.1, "model_2": 0.9}
        assert evidence["generation"]["status"] == "error"
        assert evidence["error"]["stage"] == "generation"
        # The judge's tokens were spent even though the answer failed.
        assert selector._token_usage.total_tokens == 121

    async def test_a_failing_fallback_is_not_retried(self, monkeypatch):
        _Judge(monkeypatch, (0.55, 0.45))
        first, broken = _model("a"), _model("b", fail=True)
        selector = _selector([first, broken], minimum_probability=0.6, action="Use fallback model", fallback=broken)
        with pytest.raises(ModelSelectionGenerationError, match="fallback model b failed") as raised:
            await selector.route_to_model()
        assert raised.value.selection_source == "fallback"
        assert "wasn't sure enough" in str(raised.value)
        assert _ran(first, broken) == [0, 1]

    async def test_a_block_after_judgment_stops_at_generation(self, monkeypatch, policy):
        nodes = [
            _language_model_node("LanguageModelComponent-a1B2c", "OpenAI", "gpt-4o-mini"),
            _language_model_node("LanguageModelComponent-d3E4f", "Anthropic", "claude-sonnet-4"),
        ]
        # The policy changes while the decision model is answering.
        _Judge(monkeypatch, (0.1, 0.9), on_call=lambda: policy.block("Anthropic", "llm", "claude-sonnet-4"))
        selector = _wire(_selector([]), nodes)
        with pytest.raises(ModelProviderPolicyError):
            await selector.route_to_model()
        assert [len(node.results["model_output"].calls) for node in nodes] == [0, 0]
        evidence = _evidence(selector)
        assert evidence["reason"] == "accepted"
        assert evidence["error"]["stage"] == "generation"
        assert evidence["error"]["category"] == "permission_denied"
        assert evidence["generation"]["status"] == "error"
        assert evidence["generation"]["error"] == evidence["error"]
        assert evidence["candidates"][1]["status"] == "blocked"


class TestInfoOutputs:
    async def test_info_outputs_alone_select_once_and_never_generate(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        first, second = _model("gpt-4o-mini"), _model("b")
        selector = _selector([first, second])
        [info] = await selector.get_selected_model_info()
        decision = await selector.get_routing_decision()
        assert judge.calls == 1
        assert _ran(first, second) == [0, 0]
        assert info.data["candidate_id"] == "model_1"
        assert info.data["langflow_model_name_used_for_lookup"] == "gpt-4o-mini"
        assert info.data["decision"]["generation"] is None
        assert "- Generation: Not run" in decision.text
        assert [name for name, _ in selector.logged] == ["Decision evidence"]

    async def test_a_stopped_selection_stops_every_output_without_judging_again(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.5, 0.5))
        selector = _selector([_model("a"), _model("b")])
        for output in (selector.route_to_model, selector.get_selected_model_info, selector.get_routing_decision):
            with pytest.raises(ModelSelectionUncertainError):
                await output()
        assert judge.calls == 1
        assert len(selector.logged) == 1

    async def test_a_new_build_judges_again(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        selector = _selector([_model("a"), _model("b")])
        await selector.route_to_model()
        selector._pre_run_setup()
        await selector.route_to_model()
        assert judge.calls == 2


class TestLanguageModelMode:
    async def test_a_saved_decision_model_is_never_called(self, monkeypatch):
        judge = _Judge(monkeypatch, (0.9, 0.1))
        selector = LLMSelectorComponent()
        selector.set(input_value="Hi", decision_model=TYPESAFE, use_openrouter_specs=False)
        selector.models = [_model("a"), _model("b")]
        selector.judge_llm = FakeListChatModel(responses=["1"])
        selector.log = lambda *_args, **_kwargs: None
        selector._pre_run_setup()
        assert (await selector.route_to_model()).text == "answer from b"
        assert judge.calls == 0
        assert selector._decision_evidence is None
        assert selector._build_artifact(Message(text="x"))["raw"] == "x"


class TestBuildConfig:
    @staticmethod
    def _config(monkeypatch):
        monkeypatch.setattr(
            "lfx.components.llm_operations.llm_selector.handle_model_input_update",
            lambda _component, build_config, *_args, **_kwargs: build_config,
        )
        selector = LLMSelectorComponent()
        return selector, {name: input_.model_dump() for name, input_ in selector._inputs.items()}

    def test_new_fields_default_to_language_model_mode(self):
        template = LLMSelectorComponent().to_frontend_node()["data"]["node"]["template"]
        assert template["judge_mode"]["value"] == "Language Model"
        assert template["minimum_probability"]["value"] == 0.5
        assert template["selection_failure_action"]["value"] == "Stop with error"
        assert template["decision_timeout"]["value"] == 60
        for name in ("decision_model", "minimum_probability", "selection_failure_action", "fallback_model"):
            assert template[name]["show"] is False, name
        assert template["judge_llm"]["show"] is True
        assert template["judge_llm"]["required"] is True

    def test_switching_modes_shows_each_modes_fields(self, monkeypatch):
        selector, config = self._config(monkeypatch)
        config = selector.update_build_config(config, "Decision Model", "judge_mode")
        for name in ("decision_model", "minimum_probability", "selection_failure_action"):
            assert (config[name]["show"], config[name]["required"]) == (True, True), name
        assert (config["decision_timeout"]["show"], config["decision_timeout"]["advanced"]) == (True, True)
        assert (config["judge_llm"]["show"], config["judge_llm"]["required"]) == (False, False)
        assert config["fallback_to_first"]["show"] is False
        assert (config["fallback_model"]["show"], config["fallback_model"]["required"]) == (False, False)

        config["judge_mode"]["value"] = "Decision Model"
        config = selector.update_build_config(config, "Use fallback model", "selection_failure_action")
        assert (config["fallback_model"]["show"], config["fallback_model"]["required"]) == (True, True)

        config = selector.update_build_config(config, "Language Model", "judge_mode")
        for name in ("decision_model", "minimum_probability", "selection_failure_action", "fallback_model"):
            assert (config[name]["show"], config[name]["required"]) == (False, False), name
        assert (config["judge_llm"]["show"], config["judge_llm"]["required"]) == (True, True)
        assert config["fallback_to_first"]["show"] is True

    def test_decision_mode_refreshes_the_decision_model_options(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            "lfx.components.llm_operations.llm_selector.handle_model_input_update",
            lambda _component, build_config, *_args, **kwargs: calls.append(kwargs) or build_config,
        )
        selector = LLMSelectorComponent()
        config = {name: input_.model_dump() for name, input_ in selector._inputs.items()}
        selector.update_build_config(config, "Decision Model", "judge_mode")
        selector.update_build_config(config, "Language Model", "judge_mode")
        assert calls == [{"model_field_name": "decision_model"}]

    def test_an_unknown_mode_is_a_configuration_error(self, monkeypatch):
        selector, config = self._config(monkeypatch)
        with pytest.raises(DecisionConfigurationError, match="Unknown judge mode"):
            selector.update_build_config(config, "Coin Flip", "judge_mode")

    async def test_update_keeps_a_decision_selectors_fields(self):
        selector = LLMSelectorComponent()
        fresh = selector.to_frontend_node()["data"]["node"]
        saved_template = {
            "judge_mode": {"type": "str", "value": "Decision Model"},
            "selection_failure_action": {"type": "str", "value": "Use fallback model"},
        }
        saved = {**fresh, "template": {**fresh["template"], **saved_template}}
        node = await selector.update_frontend_node(selector.to_frontend_node()["data"]["node"], saved)
        template = node["template"]
        for name in ("decision_model", "minimum_probability", "selection_failure_action", "fallback_model"):
            assert template[name]["show"] is True, name
        assert template["judge_llm"]["show"] is False
        assert template["judge_llm"]["required"] is False

    @pytest.mark.parametrize(
        ("mode", "frozen", "expected"),
        [
            # A frozen selector can answer from cache without selecting, so the check stays before the build.
            ("Decision Model", True, ("typesafe",)),
            # Otherwise the selection makes the check, so the evidence can record a block.
            ("Decision Model", False, ()),
            ("Language Model", True, ()),
            ("Language Model", False, ()),
        ],
    )
    def test_provider_policy_only_checks_the_active_judge(self, mode, frozen, expected):
        selector = LLMSelectorComponent()
        selector._vertex = SimpleNamespace(frozen=frozen)
        parameters = {"judge_mode": mode, "decision_model": TYPESAFE}
        assert selector._selected_model_provider_policy_ids(parameters) == expected
        assert "decision_model" in parameters
