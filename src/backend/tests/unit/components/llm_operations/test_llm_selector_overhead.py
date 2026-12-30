"""Judgment overhead of the LLM Selector in Decision Model mode.

``measure_judgment`` sends each prompt through the selector's Selected Model Info output, which selects a
model without generating an answer, and summarizes the decision call's latency and tokens from the
evidence the selector records. The candidates are offline fake models, so only the decision call costs
anything.

The offline tests run the measurement with only the decision provider's HTTP transport replaced, so the
measurement code itself is checked in CI. The live test sends 20 prompts to TypeSafe. It is marked
``api_key_required``, runs only when TYPESAFE_API_KEY is set, and TypeSafe bills every request. To run it
and print the report, pass this file to ``uv run pytest`` with ``-m api_key_required -s`` and set
``LANGFLOW_TEST_HARD_TIMEOUT=0``. The conftest watchdog otherwise ends the run after 120 seconds, partway
through the billed requests, so the test skips itself instead of starting.
"""

from __future__ import annotations

import math
import os
from collections import Counter
from dataclasses import dataclass

import httpx
import pytest
from lfx.base.models.decisions import providers
from lfx.components.llm_operations.llm_selector import LLMSelectorComponent

from tests.unit.components.llm_operations.test_llm_selector_decision import (
    JUDGE_USAGE,
    USER_ID,
    _answer,
    _Judge,
    _model,
)

TYPESAFE = [{"provider": "TypeSafe", "name": "jev-latest"}]
CANDIDATES = ("gpt-4o-mini", "claude-sonnet-4", "llama3")
# Short and long, easy and hard, so the decision model has a real choice to make.
PROMPTS = (
    "Say hello in French.",
    "What is 17 times 23?",
    "Summarize the plot of Hamlet in two sentences.",
    "Write a Python function that checks whether a string is a palindrome.",
    "Explain the difference between a process and a thread to a new programmer.",
    "Translate 'Where is the train station?' into Japanese.",
    "Draft a polite email declining a meeting invitation.",
    "List three uses for baking soda.",
    "Prove that the square root of 2 is irrational.",
    "What year did the Berlin Wall fall?",
    "Write a SQL query that returns the ten customers with the most orders.",
    "Give me a haiku about autumn rain.",
    "Explain how a hash map handles collisions, with an example.",
    "Is a tomato a fruit or a vegetable?",
    "Refactor this loop into a list comprehension: for x in xs: if x > 0: ys.append(x * 2)",
    "Compare the trade-offs of REST and GraphQL for a mobile app backend.",
    "What is the capital of Australia?",
    "Write a short bedtime story about a curious fox, under 200 words.",
    "Explain Bayes' theorem with a medical testing example and the numbers worked out.",
    "Convert 72 degrees Fahrenheit to Celsius.",
)
# The live run waits at most this long for each network step of a decision call, such as connecting or reading,
# so a provider that stops responding still yields a report. A call can take longer than this in total.
LIVE_DECISION_TIMEOUT_S = 30
# Room for every prompt to run into its decision timeout once; the extra minute covers setup.
LIVE_TEST_TIMEOUT_S = len(PROMPTS) * LIVE_DECISION_TIMEOUT_S + 60
# The conftest watchdog ends the test process after this many seconds, whatever pytest-timeout allows.
HARD_TIMEOUT_S = float(os.getenv("LANGFLOW_TEST_HARD_TIMEOUT", "120"))


@dataclass(frozen=True)
class JudgmentOverhead:
    """What the decision calls cost across a set of prompts."""

    runs: int
    answered: int  # runs where the decision model sent an answer, refusals included
    usage_runs: int  # answered runs whose answer reported token usage
    p50_ms: int
    p95_ms: int
    total_tokens: int | None
    reasons: dict[str, int]

    @property
    def mean_tokens(self) -> float | None:
        """Mean tokens per decision call, over only the calls that reported usage."""
        return None if self.total_tokens is None or not self.usage_runs else self.total_tokens / self.usage_runs

    def report(self) -> str:
        if self.mean_tokens is None:
            tokens = "not reported"
        else:
            tokens = f"{self.mean_tokens:.1f} mean over {self.usage_runs} runs that reported usage, {self.total_tokens}"
        reasons = ", ".join(f"{reason} {count}" for reason, count in sorted(self.reasons.items()))
        return (
            f"LLM Selector judgment overhead over {self.runs} prompts ({self.answered} answered): "
            f"p50 {self.p50_ms} ms, p95 {self.p95_ms} ms; decision tokens {tokens} total; reasons: {reasons}"
        )


def _percentile(values: list[int], fraction: float) -> int:
    """The nearest-rank percentile: the smallest value at or above ``fraction`` of the values."""
    ordered = sorted(values)
    return ordered[max(math.ceil(fraction * len(ordered)), 1) - 1]


async def measure_judgment(
    prompts, *, decision_model, minimum_probability: float = 0.5, decision_timeout: float | None = None
) -> JudgmentOverhead:
    """Select a model for each prompt, never generate, and summarize the decision calls.

    ``decision_timeout`` caps each decision call in seconds. ``None`` keeps the component's default.
    """
    durations: list[int] = []
    tokens: list[int] = []
    reasons: Counter[str] = Counter()
    answered = 0
    for prompt in prompts:
        models = [_model(name) for name in CANDIDATES]
        selector = LLMSelectorComponent(_user_id=USER_ID)
        selector.set(
            judge_mode="Decision Model",
            input_value=prompt,
            decision_model=decision_model,
            minimum_probability=minimum_probability,
            # An unsure or failed answer is counted, not a reason to stop measuring.
            selection_failure_action="Use fallback model",
            use_openrouter_specs=False,
        )
        if decision_timeout is not None:
            selector.set(decision_timeout=decision_timeout)
        selector.models = models
        selector.fallback_model = models[0]
        selector.log = lambda *_args, **_kwargs: None
        selector._pre_run_setup()
        await selector.get_selected_model_info()
        evidence = selector._decision_evidence
        assert evidence is not None
        judgment = evidence["judgment"]
        durations.append(judgment["duration_ms"])
        reasons[evidence["reason"]] += 1
        if evidence["result"] is not None:
            answered += 1
            total = (judgment["usage"] or {}).get("total_tokens")
            if total is not None:
                tokens.append(total)
        assert all(not model.calls for model in models), "measuring judgment must never generate"
    return JudgmentOverhead(
        runs=len(durations),
        answered=answered,
        usage_runs=len(tokens),
        p50_ms=_percentile(durations, 0.5),
        p95_ms=_percentile(durations, 0.95),
        total_tokens=sum(tokens) if tokens else None,
        reasons=dict(reasons),
    )


class TestMeasurement:
    @pytest.mark.parametrize(
        ("values", "fraction", "expected"),
        [
            (list(range(1, 21)), 0.5, 10),
            (list(range(1, 21)), 0.95, 19),
            (list(range(20, 0, -1)), 0.95, 19),
            ([7], 0.5, 7),
            ([7], 0.95, 7),
        ],
    )
    def test_percentile_uses_the_nearest_rank(self, values, fraction, expected):
        assert _percentile(values, fraction) == expected

    async def test_measurement_summarizes_each_decision_call(self, monkeypatch):
        monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")  # pragma: allowlist secret
        answers = iter([*([(0.8, 0.1, 0.1)] * 17), _without_usage, (0.4, 0.3, 0.3), httpx.ReadTimeout("timed out")])

        def respond(payload):
            answer = next(answers)
            return answer(payload) if callable(answer) else answer

        judge = _Judge(monkeypatch, respond)
        timeouts = _record_timeouts(monkeypatch, judge)

        summary = await measure_judgment(PROMPTS, decision_model=TYPESAFE, decision_timeout=7)

        assert judge.calls == len(PROMPTS) == 20
        assert timeouts == [7.0] * 20
        assert (summary.runs, summary.answered, summary.usage_runs) == (20, 19, 18)
        assert summary.reasons == {"accepted": 18, "below_minimum_probability": 1, "evaluation_error": 1}
        assert summary.total_tokens == 18 * JUDGE_USAGE["total_tokens"]
        # An answer without usage counts as answered but not toward the token mean.
        assert summary.mean_tokens == JUDGE_USAGE["total_tokens"]
        assert 0 <= summary.p50_ms <= summary.p95_ms
        assert "over 20 prompts (19 answered)" in summary.report()
        assert "over 18 runs that reported usage" in summary.report()

    async def test_measurement_keeps_the_default_decision_timeout(self, monkeypatch):
        monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")  # pragma: allowlist secret
        timeouts = _record_timeouts(monkeypatch, _Judge(monkeypatch, (0.8, 0.1, 0.1)))

        summary = await measure_judgment(PROMPTS[:1], decision_model=TYPESAFE)

        assert timeouts == [LLMSelectorComponent().decision_timeout]
        assert summary.usage_runs == summary.answered == 1


def _without_usage(payload: dict) -> dict:
    """A valid answer from a provider that leaves out token usage."""
    options = list(payload["questions"]["decision"]["criteria"])
    answer = _answer(dict(zip(options, (0.8, 0.1, 0.1), strict=True)))
    del answer["usage"]
    return answer


def _record_timeouts(monkeypatch, judge: _Judge) -> list[float]:
    """The timeout each decision request is sent with, in order."""
    timeouts: list[float] = []

    def post(url, **kwargs):
        timeouts.append(kwargs["timeout"])
        return judge(url, **kwargs)

    monkeypatch.setattr(providers, "provider_safe_httpx_post", post)
    return timeouts


@pytest.mark.api_key_required
@pytest.mark.timeout(LIVE_TEST_TIMEOUT_S)
@pytest.mark.skipif(
    0 < HARD_TIMEOUT_S < LIVE_TEST_TIMEOUT_S,
    reason="Set LANGFLOW_TEST_HARD_TIMEOUT=0, or the conftest watchdog stops this billed run before its report",
)
@pytest.mark.skipif(not (os.getenv("TYPESAFE_API_KEY") or "").strip(), reason="TYPESAFE_API_KEY is not set")
async def test_live_judgment_overhead_with_typesafe(record_property):
    """Billed: sends one TypeSafe decision request for each of the 20 prompts and prints the overhead."""
    summary = await measure_judgment(PROMPTS, decision_model=TYPESAFE, decision_timeout=LIVE_DECISION_TIMEOUT_S)
    print(summary.report())  # noqa: T201
    for name in ("runs", "answered", "usage_runs", "p50_ms", "p95_ms", "total_tokens", "mean_tokens", "reasons"):
        record_property(name, getattr(summary, name))
    assert summary.runs == len(PROMPTS)
    assert summary.answered > 0
