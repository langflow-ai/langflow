"""Independent yes/no checks over one text, each asked as its own Boolean decision.

A check asks whether the text breaks one rule, so the provider's P(true) for its question is the
probability that the text violates that check. Checks never share a request, so one check's answer
can't shift another's, and the outcomes are never a distribution over the checks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, JsonValue, computed_field, model_validator

from lfx.base.models.decisions.runtime import decision_token_usage, evaluate_decision
from lfx.base.models.decisions.schema import (
    DecisionConfigurationError,
    DecisionEvaluationError,
    DecisionResult,
    Probability,
    decision_request,
)
from lfx.schema.properties import Usage

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from uuid import UUID

Grouping = Literal["one_request_per_category"]
# How checks reach a provider: each check is its own request, for every provider.
GROUPING: Grouping = "one_request_per_category"

# Providers verified to give a check the same answer alone or in a group, so several checks could share
# one request once multi-question requests exist. The set is empty, so every check is its own request.
# Never add Perplexity: its full model answers grouped questions jointly, so an answer can change with
# its group. Add a provider only after a live check shows its grouped answers match its single-question
# answers.
_INDEPENDENT_BATCH_PROVIDERS: frozenset[str] = frozenset()

CheckStatus = Literal["answered", "refused", "failed", "not_requested"]


class CheckError(BaseModel):
    """Why a check has no answer. The message never quotes provider or user content."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # A DecisionEvaluationError category, or configuration_error or permission_denied for a stopped run.
    category: str
    message: str


class CheckOutcome(BaseModel):
    """One check's verdict. Only an answered check has a probability; a missing one is never 0."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: CheckStatus
    violation_probability: Probability | None = None
    # The provider's evidence, kept for answered and refused checks; refusals are billed too.
    result: DecisionResult | None = None
    error: CheckError | None = None

    @model_validator(mode="after")
    def validate_status(self) -> CheckOutcome:
        answered, refused = self.status == "answered", self.status == "refused"
        consistent = (
            (self.violation_probability is not None) == answered
            and (self.result is not None) == (answered or refused)
            and (self.error is not None) == (self.status == "failed")
        )
        if consistent and self.result is not None:
            consistent = (self.result.status == "refusal") == refused and (
                not answered or self.violation_probability == self.result.probability_true
            )
        if not consistent:
            msg = f"The evidence doesn't match a check that is {self.status.replace('_', ' ')}"
            raise ValueError(msg)
        return self


def _outcome_of(result: DecisionResult) -> CheckOutcome:
    if result.status == "refusal":
        return CheckOutcome(status="refused", result=result)
    # Provider confidence stays evidence; only P(true) is the violation probability.
    return CheckOutcome(status="answered", violation_probability=result.probability_true, result=result)


def _summed_usage(usages: Iterable[Usage | None]) -> Usage | None:
    """Each count summed across requests; a count no request reported stays None.

    accumulate_usage keeps the largest value instead, which fits one streamed reply but would undercount
    several separate requests.
    """
    reported = [usage for usage in usages if usage is not None]
    if not reported:
        return None
    totals: dict[str, int | None] = {}
    for name in ("input_tokens", "output_tokens", "total_tokens"):
        counts = [count for usage in reported if (count := getattr(usage, name)) is not None]
        totals[name] = sum(counts) if counts else None
    return Usage(**totals)


class CheckRun(BaseModel):
    """Every check's outcome, in the order asked, and how the checks reached the provider."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcomes: dict[str, CheckOutcome]
    grouping: Grouping = GROUPING

    @computed_field
    @property
    def usage(self) -> Usage | None:
        """The tokens of every answered or refused check, or None when none of them reported any.

        A failed check adds nothing: its answer, and the usage it reported, were discarded.
        """
        return _summed_usage(
            decision_token_usage(outcome.result) for outcome in self.outcomes.values() if outcome.result is not None
        )


def evaluate_independent_checks(
    questions: Mapping[str, str],
    *,
    context: str | dict[str, JsonValue],
    model: list[dict[str, Any]] | dict[str, Any],
    user_id: UUID | str | None = None,
    request_variables: Mapping[str, Any] | None = None,
    timeout: float = 60,
    stop_on: Callable[[str, CheckOutcome], bool] | None = None,
    outcomes: dict[str, CheckOutcome] | None = None,
) -> CheckRun:
    """Ask each check's question about ``context`` as its own Boolean decision, one after another.

    ``questions`` maps each check's name to a yes/no question whose Yes means the text violates the check.
    No Yes or No descriptions are sent, so the same request works with every decision provider.

    - Every question is validated before the first request, so a bad one costs no billed request.
    - An operational failure or an unusable answer makes a check ``failed``, and a refusal makes it
      ``refused``. Neither is ever read as a low probability.
    - Once ``stop_on`` returns True for a check, every later check is ``not_requested``.
    - A configuration or permission error is raised, because no later request can succeed either. Pass an
      empty ``outcomes`` dict to keep what a stopped run asked: the stopping check is recorded as
      ``failed`` and every later check as ``not_requested`` before the error is raised.
    """
    requests = {
        name: decision_request(kind="boolean", question=question, context=context)
        for name, question in questions.items()
    }
    recorded: dict[str, CheckOutcome] = {} if outcomes is None else outcomes
    names = list(requests)
    stopped = False
    for position, name in enumerate(names):
        if stopped:
            recorded[name] = CheckOutcome(status="not_requested")
            continue
        request = requests[name]
        try:
            # Only the provider's own credential is used; evaluate_decision never takes a flow's key.
            result = evaluate_decision(
                request, model=model, user_id=user_id, request_variables=request_variables, timeout=timeout
            ).validate_for(request)
        except DecisionEvaluationError as exc:
            outcome = CheckOutcome(status="failed", error=CheckError(category=exc.category, message=str(exc)))
        except (DecisionConfigurationError, PermissionError) as exc:
            category = "permission_denied" if isinstance(exc, PermissionError) else "configuration_error"
            recorded[name] = CheckOutcome(status="failed", error=CheckError(category=category, message=str(exc)))
            for later in names[position + 1 :]:
                recorded[later] = CheckOutcome(status="not_requested")
            raise
        else:
            outcome = _outcome_of(result)
        recorded[name] = outcome
        stopped = stop_on is not None and stop_on(name, outcome)
    return CheckRun(outcomes=recorded)
