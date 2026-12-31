"""LLM Selector evidence fixtures for the inspection UI, regenerated from the real selector.

llm_selector_evidence_fixtures.json holds the evidence the LLM Selector logs as "Decision evidence" in
Decision Model mode, one entry for each outcome the inspection view shows: an accepted choice, an unsure
or failed selection under each Selection Failure Action, the hard failures that ignore the fallback,
eligibility problems, and a generation failure after a decision and after the fallback.

The decision call runs through the real runtime and provider adapters with only the HTTP transport
replaced, so every error message is the one a provider's response really produces. Durations vary from
run to run, so each one is checked and then pinned to a fixed value. Set UPDATE_DECISION_FIXTURES=1 to
rewrite the file after an intended change.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest
from lfx.base.models.decisions.schema import DecisionConfigurationError, DecisionEvaluationError
from lfx.components.llm_operations.llm_selector import (
    LLMSelectorComponent,
    ModelSelectionGenerationError,
    ModelSelectionUncertainError,
)
from lfx.components.models_and_agents.language_model import LanguageModelComponent

from tests.unit.components.llm_operations.test_llm_selector_decision import (
    _answer,
    _Judge,
    _model,
    _node,
    _Policy,
    _request,
    _selector,
    _wire,
)

FIXTURES = Path(__file__).with_name("llm_selector_evidence_fixtures.json")
GPT, CLAUDE, LLAMA = "LanguageModelComponent-a1B2c", "LanguageModelComponent-d3E4f", "LanguageModelComponent-x9Y8z"
STOP, USE_FALLBACK = "Stop with error", "Use fallback model"
OPENAI_DECISION_MODEL = [{"provider": "OpenAI", "name": "gpt-6-luna"}]
# Durations are real measurements, so they change on every run. The fixtures pin them after checking them.
JUDGMENT_MS, GENERATION_MS, TIMEOUT_MS = 412, 1830, 60000
# The errors a stopped run raises; the fixture records the evidence it leaves behind.
STOPPED = (
    DecisionConfigurationError,
    DecisionEvaluationError,
    ModelSelectionGenerationError,
    ModelSelectionUncertainError,
    PermissionError,
)
# Mirrors REASONS in src/frontend/src/components/core/decisionInspection/decision-evidence.ts, which shows any
# other reason as no reason. Update both together.
FRONTEND_REASONS = {
    "accepted",
    "below_minimum_probability",
    "tied_top_probability",
    "refusal",
    "evaluation_error",
    "configuration_error",
    "permission_denied",
}
# Reasons only the LLM Selector produces. The frontend must add these to REASONS before it can show them.
SELECTOR_ONLY_REASONS = {"only_eligible_candidate"}


class Scenario(NamedTuple):
    """One flow: the decision provider's answer, the selector's settings, and what else goes wrong."""

    outcome: Any  # probabilities in option order, a response body, a callable, or a transport error
    action: str = STOP
    fallback: str | None = None
    failing: tuple[str, ...] = ()
    unavailable: tuple[str, ...] = ()
    blocked: tuple[tuple[str, str], ...] = ()
    decision_model: list[dict] | None = None
    judgment_ms: int = JUDGMENT_MS
    openrouter_specs: bool = False


def _not_the_top(payload: dict) -> dict:
    """An answer whose chosen option isn't the most likely one, which the adapter must reject."""
    first, second = payload["questions"]["decision"]["criteria"]
    return _answer({first: 0.7, second: 0.3}, choice=second)


OPENAI_REFUSAL = {
    "model": "gpt-6-luna",
    "answers": [{"name": "decision", "type": "refusal", "refusal": "I can't evaluate this request."}],
    "usage": {"input_tokens": 118, "output_tokens": 0, "total_tokens": 118},
}
TIMEOUT = httpx.ReadTimeout("timed out", request=_request())
# OpenRouter's catalog entries for the two models, which become each option's description.
OPENROUTER_CATALOG = {
    "openai/gpt-4o-mini": {
        "id": "openai/gpt-4o-mini",
        "name": "OpenAI: GPT-4o-mini",
        "top_provider": {"context_length": 128000},
        "pricing": {"prompt": "0.00000015", "completion": "0.0000006"},
        "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
    },
    "anthropic/claude-sonnet-4": {
        "id": "anthropic/claude-sonnet-4",
        "name": "Anthropic: Claude Sonnet 4",
        "top_provider": {"context_length": 200000},
        "pricing": {"prompt": "0.000003", "completion": "0.000015"},
        "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
    },
}

SCENARIOS = {
    "accepted": Scenario((0.18, 0.82), openrouter_specs=True),
    "below_minimum_probability_stopped": Scenario((0.45, 0.55)),
    "below_minimum_probability_used_fallback": Scenario((0.45, 0.55), action=USE_FALLBACK, fallback=GPT),
    "tied_top_probability_stopped": Scenario((0.5, 0.5)),
    "refusal_used_fallback": Scenario(
        OPENAI_REFUSAL, action=USE_FALLBACK, fallback=GPT, decision_model=OPENAI_DECISION_MODEL
    ),
    "invalid_response_stopped": Scenario(_not_the_top),
    "timeout_used_fallback": Scenario(TIMEOUT, action=USE_FALLBACK, fallback=GPT, judgment_ms=TIMEOUT_MS),
    # A rejected key stops the run even with a fallback set.
    "permission_denied": Scenario(httpx.Response(401, json={}, request=_request()), action=USE_FALLBACK, fallback=GPT),
    "candidate_blocked_by_policy": Scenario((0.18, 0.82), blocked=(("Anthropic", "claude-sonnet-4"),)),
    "fallback_not_connected": Scenario((0.18, 0.82), action=USE_FALLBACK),
    "unavailable_candidate": Scenario((0.18, 0.82), unavailable=(LLAMA,)),
    "only_eligible_candidate": Scenario((0.18, 0.82), unavailable=(CLAUDE,)),
    "generation_error_after_accepted": Scenario((0.18, 0.82), failing=(CLAUDE,)),
    # The decision call times out, the fallback runs and fails: each stage keeps its own error.
    "generation_error_after_fallback": Scenario(
        TIMEOUT, action=USE_FALLBACK, fallback=GPT, failing=(GPT,), judgment_ms=TIMEOUT_MS
    ),
}
MODELS = {GPT: ("OpenAI", "gpt-4o-mini"), CLAUDE: ("Anthropic", "claude-sonnet-4"), LLAMA: ("Ollama", "llama3")}


def _candidate(node_id: str, *, fail: bool, built: bool):
    """A unified Language Model node, so the evidence names a real provider and model."""
    provider, name = MODELS[node_id]
    component = LanguageModelComponent(_id=node_id)
    component.set(model=[{"provider": provider, "name": name}])
    return _node(node_id, _model(name, fail=fail) if built else None, component=component, built=built)


async def _cached_catalog(selector: LLMSelectorComponent) -> None:
    """OpenRouter's catalog, as the selector caches it, without a request."""
    selector._models_api_cache = OPENROUTER_CATALOG
    selector._model_name_to_api_id = {entry.split("/", 1)[1]: entry for entry in OPENROUTER_CATALOG}


def _pin_durations(evidence: dict, judgment_ms: int) -> dict:
    for stage, pinned in (("judgment", judgment_ms), ("generation", GENERATION_MS)):
        if evidence[stage] is not None:
            measured = evidence[stage]["duration_ms"]
            assert isinstance(measured, int), (stage, measured)
            assert measured >= 0, (stage, measured)
            evidence[stage]["duration_ms"] = pinned
    return evidence


async def _logged_evidence(monkeypatch, scenario: Scenario) -> dict:
    policy = _Policy()
    monkeypatch.setattr("lfx.services.deps.get_model_provider_policy_service", lambda: policy)
    for provider, name in scenario.blocked:
        policy.block(provider, "llm", name)
    _Judge(monkeypatch, scenario.outcome)
    if scenario.openrouter_specs:
        monkeypatch.setattr(LLMSelectorComponent, "_fetch_openrouter_models_data", _cached_catalog)
    node_ids = [GPT, CLAUDE, *([LLAMA] if LLAMA in scenario.unavailable else [])]
    nodes = [
        _candidate(node_id, fail=node_id in scenario.failing, built=node_id not in scenario.unavailable)
        for node_id in node_ids
    ]
    selector = _selector(
        [],
        action=scenario.action,
        minimum_probability=0.6,
        decision_model=scenario.decision_model,
        use_openrouter_specs=scenario.openrouter_specs,
    )
    _wire(selector, nodes, fallback_node=scenario.fallback, excluded=set(scenario.unavailable))
    with contextlib.suppress(*STOPPED):
        await selector.route_to_model()
    [(name, evidence)] = selector.logged
    assert name == "Decision evidence"
    return _pin_durations(evidence, scenario.judgment_ms)


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    """Test keys only: the transport is always replaced, so no request leaves the machine."""
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")  # pragma: allowlist secret
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")  # pragma: allowlist secret
    # OpenAI decision models refuse a custom base URL, which a developer's shell may set.
    for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE", "LANGFLOW_OPENAI_BASE_URL", "LANGFLOW_OPENAI_API_BASE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(LLMSelectorComponent, "get_langchain_callbacks", lambda _self: [])


def _saved() -> dict[str, dict]:
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


class TestLLMSelectorEvidenceFixtures:
    """Fixtures for the inspection UI match what the real selector logs."""

    async def test_fixtures_match_the_selector(self, monkeypatch):
        produced = {}
        for name, scenario in SCENARIOS.items():
            with monkeypatch.context() as scoped:
                produced[name] = await _logged_evidence(scoped, scenario)
        if os.environ.get("UPDATE_DECISION_FIXTURES") == "1":
            FIXTURES.write_text(json.dumps(produced, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        assert produced == _saved()

    def test_every_fixture_has_the_router_evidence_shape(self):
        fixtures = _saved()
        # decision-evidence.ts reads router evidence by its kind, an options list, and an error_action key.
        for name, evidence in fixtures.items():
            assert evidence["kind"] == "choice", name
            assert isinstance(evidence["options"], list), name
            assert "error_action" in evidence, name
            assert evidence["producer"] == "llm_selector", name
            assert evidence["reason"] in FRONTEND_REASONS | SELECTOR_ONLY_REASONS, name

    def test_only_the_selector_only_reasons_are_new_to_the_inspection_view(self):
        reasons = {evidence["reason"] for evidence in _saved().values()}
        # The frontend shows every other fixture's reason today; these show as no reason until it adds them.
        assert reasons - FRONTEND_REASONS == SELECTOR_ONLY_REASONS

    def test_every_fixture_holds_every_key(self):
        fixtures = _saved()
        keys = set(fixtures["accepted"])
        for name, evidence in fixtures.items():
            assert set(evidence) == keys, name

    def test_probabilities_are_keyed_by_the_fixtures_own_options(self):
        fixtures = _saved()
        for name, evidence in fixtures.items():
            probabilities = (evidence["result"] or {}).get("probabilities")
            if probabilities:
                assert list(probabilities) == [option["id"] for option in evidence["options"]], name

    def test_error_messages_are_the_adapters_own(self):
        fixtures = _saved()
        assert fixtures["timeout_used_fallback"]["error"]["message"] == "TypeSafe didn't answer in time. Try again."
        assert fixtures["permission_denied"]["error"]["message"].startswith("TypeSafe didn't accept the API key")
        assert "couldn't use" in fixtures["invalid_response_stopped"]["error"]["message"]
        assert fixtures["refusal_used_fallback"]["result"]["refusal"] == "I can't evaluate this request."
        # A tie fails at every threshold, so its message must not suggest lowering Minimum Probability.
        assert "Lower Minimum Probability" in fixtures["below_minimum_probability_stopped"]["error"]["message"]
        assert "Lower Minimum Probability" not in fixtures["tied_top_probability_stopped"]["error"]["message"]

    def test_a_failed_fallback_keeps_both_stage_errors(self):
        fixtures = _saved()
        evidence = fixtures["generation_error_after_fallback"]
        assert evidence["judgment"]["error"]["category"] == "timeout"
        assert evidence["generation"]["error"] == evidence["error"]
        assert evidence["error"]["stage"] == "generation"

    def test_unavailable_and_blocked_candidates_are_recorded_and_never_offered(self):
        fixtures = _saved()
        unavailable = fixtures["unavailable_candidate"]
        assert unavailable["candidates"][-1] == {
            "id": LLAMA,
            "label": "llama3",
            "provider": "ollama",
            "model": "llama3",
            "status": "unavailable",
            "status_reason": "excluded",
        }
        assert LLAMA not in [option["id"] for option in unavailable["options"]]
        blocked = fixtures["candidate_blocked_by_policy"]
        assert [(c["id"], c["status"], c["status_reason"]) for c in blocked["candidates"]] == [
            (GPT, "eligible", None),
            (CLAUDE, "blocked", "model_provider_policy"),
        ]

    @pytest.mark.parametrize(
        ("name", "reason", "source", "branch", "error", "generation"),
        [
            ("accepted", "accepted", "decision", CLAUDE, None, "success"),
            ("below_minimum_probability_stopped", "below_minimum_probability", None, None, "judgment", None),
            ("below_minimum_probability_used_fallback", "below_minimum_probability", "fallback", GPT, None, "success"),
            ("tied_top_probability_stopped", "tied_top_probability", None, None, "judgment", None),
            ("refusal_used_fallback", "refusal", "fallback", GPT, None, "success"),
            ("invalid_response_stopped", "evaluation_error", None, None, "judgment", None),
            ("timeout_used_fallback", "evaluation_error", "fallback", GPT, "judgment", "success"),
            ("permission_denied", "permission_denied", None, None, "judgment", None),
            ("candidate_blocked_by_policy", "permission_denied", None, None, "eligibility", None),
            ("fallback_not_connected", "configuration_error", None, None, "eligibility", None),
            ("unavailable_candidate", "accepted", "decision", CLAUDE, None, "success"),
            ("only_eligible_candidate", "only_eligible_candidate", "only_candidate", GPT, None, "success"),
            ("generation_error_after_accepted", "accepted", "decision", CLAUDE, "generation", "error"),
            ("generation_error_after_fallback", "evaluation_error", "fallback", GPT, "generation", "error"),
        ],
    )
    def test_each_fixture_has_the_expected_outcome(self, name, reason, source, branch, error, generation):
        evidence = _saved()[name]
        assert evidence["reason"] == reason
        assert evidence["selection_source"] == source
        assert evidence["activated_branch"] == branch
        assert (evidence["error"] or {}).get("stage") == error
        assert (evidence["generation"] or {}).get("status") == generation
