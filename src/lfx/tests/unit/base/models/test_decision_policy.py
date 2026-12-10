"""The shared rule that turns a decision's probabilities into an accepted outcome or an unsure verdict."""

import dataclasses

import pytest
from lfx.base.models.decisions.policy import Acceptance, accept_top_outcome, validate_probability
from lfx.base.models.decisions.schema import DecisionConfigurationError


class TestValidateProbability:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [(0, 0.0), (1, 1.0), (0.5, 0.5), ("0.8", 0.8), (" 0.75 ", 0.75), ("1", 1.0), ("0", 0.0)],
    )
    def test_numbers_and_numeric_text_become_floats(self, value, expected):
        result = validate_probability(value)
        assert result == expected
        assert type(result) is float

    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_a_blank_value_never_means_zero(self, value):
        with pytest.raises(
            DecisionConfigurationError, match=r"^Enter a Minimum Probability from 0 to 1, such as 0\.7\.$"
        ):
            validate_probability(value)

    @pytest.mark.parametrize(
        "value", [True, False, "high", "1.5", "-0.1", "nan", "inf", -0.01, 1.01, float("nan"), float("inf"), [0.5]]
    )
    def test_anything_else_is_rejected(self, value):
        with pytest.raises(DecisionConfigurationError, match=r"^Minimum Probability must be a number from 0 to 1\.$"):
            validate_probability(value)

    def test_messages_name_the_field(self):
        with pytest.raises(DecisionConfigurationError, match=r"^Enter a Yes Minimum Probability from 0 to 1"):
            validate_probability(None, "Yes Minimum Probability")
        with pytest.raises(DecisionConfigurationError, match=r"^Minimum Probability for 'Sales' must be a number"):
            validate_probability(2, "Minimum Probability for 'Sales'")

    def test_configuration_errors_stay_value_errors(self):
        # Callers that catch ValueError for invalid settings keep working.
        with pytest.raises(ValueError, match="from 0 to 1"):
            validate_probability("high")


class TestAcceptTopOutcome:
    def test_accepts_the_top_outcome_at_its_threshold(self):
        acceptance = accept_top_outcome({"billing": 0.7, "support": 0.3}, {"billing": 0.7, "support": 0.7})
        assert acceptance == Acceptance(
            reason="accepted", top_probability=0.7, top_outcome="billing", applied_threshold=0.7, winner="billing"
        )
        assert acceptance.accepted

    def test_reports_a_top_outcome_below_its_threshold(self):
        acceptance = accept_top_outcome({"billing": 0.55, "support": 0.45}, {"billing": 0.6, "support": 0.6})
        assert acceptance == Acceptance(
            reason="below_minimum_probability", top_probability=0.55, top_outcome="billing", applied_threshold=0.6
        )
        assert acceptance.winner is None
        assert not acceptance.accepted

    def test_each_outcome_is_checked_against_its_own_threshold(self):
        thresholds = {"billing": 0.7, "sales": 0.9}
        assert accept_top_outcome({"billing": 0.8, "sales": 0.2}, thresholds).winner == "billing"
        below = accept_top_outcome({"billing": 0.2, "sales": 0.8}, thresholds)
        assert (below.reason, below.top_outcome, below.applied_threshold) == ("below_minimum_probability", "sales", 0.9)

    def test_only_the_top_outcome_can_win(self):
        # The runner-up meets its own low threshold, but it is not the most likely outcome.
        acceptance = accept_top_outcome({"billing": 0.6, "support": 0.4}, {"billing": 0.9, "support": 0.1})
        assert acceptance.reason == "below_minimum_probability"
        assert acceptance.top_outcome == "billing"
        assert acceptance.winner is None

    @pytest.mark.parametrize(
        "probabilities",
        [
            {"billing": 0.5, "support": 0.5},
            {"billing": 0.45, "support": 0.45, "sales": 0.1},
            {"billing": 1 / 3, "support": 1 / 3, "sales": 1 / 3},
        ],
    )
    def test_a_tie_at_the_top_is_always_unsure(self, probabilities):
        # A zero threshold would accept any single top outcome, so only the tie makes this unsure.
        acceptance = accept_top_outcome(probabilities, dict.fromkeys(probabilities, 0.0))
        assert acceptance == Acceptance(reason="tied_top_probability", top_probability=max(probabilities.values()))
        assert (acceptance.top_outcome, acceptance.applied_threshold, acceptance.winner) == (None, None, None)

    def test_a_tie_below_the_top_does_not_matter(self):
        probabilities = {"billing": 0.6, "support": 0.2, "sales": 0.2}
        acceptance = accept_top_outcome(probabilities, dict.fromkeys(probabilities, 0.5))
        assert acceptance.winner == "billing"

    def test_the_order_outcomes_arrive_in_never_picks_the_winner(self):
        thresholds = {"billing": 0.5, "support": 0.5, "sales": 0.5}
        forward = {"billing": 0.2, "support": 0.7, "sales": 0.1}
        backward = dict(reversed(forward.items()))
        assert accept_top_outcome(forward, thresholds) == accept_top_outcome(backward, thresholds)
        tied = {"billing": 0.4, "support": 0.4, "sales": 0.2}
        assert accept_top_outcome(tied, thresholds).reason == "tied_top_probability"
        assert accept_top_outcome(dict(reversed(tied.items())), thresholds).reason == "tied_top_probability"

    def test_a_certain_answer_is_accepted_at_the_strictest_threshold(self):
        acceptance = accept_top_outcome({"billing": 1.0, "support": 0.0}, {"billing": 1.0, "support": 1.0})
        assert acceptance.winner == "billing"

    def test_no_probabilities_is_an_error_not_a_verdict(self):
        with pytest.raises(ValueError, match="at least one outcome probability"):
            accept_top_outcome({}, {})

    def test_the_verdict_cannot_be_changed_after_the_fact(self):
        acceptance = accept_top_outcome({"billing": 0.9, "support": 0.1}, {"billing": 0.5, "support": 0.5})
        with pytest.raises(dataclasses.FrozenInstanceError):
            acceptance.winner = "support"  # type: ignore[misc]
