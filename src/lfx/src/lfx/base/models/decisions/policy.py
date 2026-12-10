"""How a consumer accepts a decision's top outcome: one rule for every router and selector.

A decision provider returns a probability for each outcome. These helpers turn that distribution
into a verdict a consumer can act on: accept the single top outcome when it meets its minimum
probability, or report why it is not sure enough. Consumers decide what an unsure verdict does,
such as routing to Else, stopping, or using a fallback.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import TYPE_CHECKING, Any, Literal

from lfx.base.models.decisions.schema import DecisionConfigurationError

if TYPE_CHECKING:
    from collections.abc import Mapping

AcceptanceReason = Literal["accepted", "tied_top_probability", "below_minimum_probability"]


def validate_probability(value: Any, name: str = "Minimum Probability") -> float:
    """A minimum probability as a float from 0 to 1, or a configuration error that names the field.

    A blank value never means 0: a threshold the builder left empty must stop the run instead of
    accepting every answer. Text holding a number, as a table cell can, is read as that number.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        msg = f"Enter a {name} from 0 to 1, such as 0.7."
        raise DecisionConfigurationError(msg)
    if isinstance(value, str):
        # Table cells can hold the number as text.
        try:
            value = float(value.strip())
        except ValueError:
            value = None
    if isinstance(value, bool) or not isinstance(value, int | float) or not isfinite(value) or not 0 <= value <= 1:
        msg = f"{name} must be a number from 0 to 1."
        raise DecisionConfigurationError(msg)
    return float(value)


@dataclass(frozen=True)
class Acceptance:
    """The verdict on a distribution's top outcome.

    ``top_outcome`` and ``applied_threshold`` are set unless the top probability is tied, because a
    tie has no single top outcome to check. ``winner`` is set only when the top outcome is accepted.
    """

    reason: AcceptanceReason
    top_probability: float
    top_outcome: str | None = None
    applied_threshold: float | None = None
    winner: str | None = None

    @property
    def accepted(self) -> bool:
        return self.reason == "accepted"


def accept_top_outcome(probabilities: Mapping[str, float], thresholds: Mapping[str, float]) -> Acceptance:
    """Accept the single most likely outcome when it meets its own minimum probability.

    ``thresholds`` holds the minimum probability for each outcome in ``probabilities``. Two or more
    outcomes sharing the top probability always count as unsure, whatever their thresholds, so the
    order a provider lists outcomes in can never pick the winner.
    """
    if not probabilities:
        msg = "A decision needs at least one outcome probability to accept."
        raise ValueError(msg)
    top_probability = max(probabilities.values())
    tops = [outcome for outcome, probability in probabilities.items() if probability == top_probability]
    if len(tops) != 1:
        return Acceptance(reason="tied_top_probability", top_probability=top_probability)
    top_outcome = tops[0]
    threshold = thresholds[top_outcome]
    if top_probability < threshold:
        return Acceptance(
            reason="below_minimum_probability",
            top_probability=top_probability,
            top_outcome=top_outcome,
            applied_threshold=threshold,
        )
    return Acceptance(
        reason="accepted",
        top_probability=top_probability,
        top_outcome=top_outcome,
        applied_threshold=threshold,
        winner=top_outcome,
    )
