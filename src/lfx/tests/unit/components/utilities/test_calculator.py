"""Tests for the Calculator component's result formatting."""

import pytest
from lfx.components.utilities.calculator_core import CalculatorComponent, format_number


def _evaluate(expression: str) -> dict:
    return CalculatorComponent(expression=expression).evaluate_expression().data


def test_small_results_do_not_collapse_to_zero():
    """A non-zero result must never be reported as 0."""
    assert _evaluate("5 / 1000000000") == {"result": "5e-09"}


def test_small_results_keep_their_significant_digits():
    """Six decimal places used to round 0.0000015 up to 0.000002."""
    assert _evaluate("0.0000015") == {"result": "1.5e-06"}


def test_large_integer_results_keep_every_digit():
    """Integer arithmetic stays exact instead of being rounded through float."""
    assert _evaluate("123456789 * 1000000000000") == {"result": "123456789000000000000"}


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("2 + 2", "4"),
        ("4*4*(33/22)+12-20", "16"),
        ("0.1 + 0.2", "0.3"),
        ("2 ** 10", "1024"),
        ("10 / 4", "2.5"),
    ],
)
def test_familiar_results_stay_readable(expression, expected):
    """Exact and short results keep the plain spelling they had before."""
    assert _evaluate(expression) == {"result": expected}


@pytest.mark.parametrize(
    "expression",
    ["2 ** 10000", "9 ** 9 ** 9", "10 ** 5000"],
)
def test_integer_results_beyond_the_budget_are_rejected(expression):
    """Exponentiation is bounded before an oversized integer result is allocated."""
    assert _evaluate(expression) == {
        "error": "Invalid expression: Result exceeds the 10000-bit limit",
        "input": expression,
    }


def test_integer_results_within_the_budget_stay_exact():
    """Exact arithmetic still works for every result that fits the budget."""
    assert _evaluate("2 ** 1000")["result"] == str(2**1000)
    assert _evaluate("10 ** 100")["result"] == "1" + "0" * 100


def test_format_number_keeps_float_and_integer_results_apart():
    """The formatter is the single place that decides how a number is printed."""
    assert format_number(123456789000000000000) == "123456789000000000000"
    assert format_number(0.3) == "0.3"
    assert format_number(5e-09) == "5e-09"
