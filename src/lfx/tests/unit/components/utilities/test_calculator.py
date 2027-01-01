"""Tests for the Calculator component's result formatting."""

import time

import pytest
from lfx.components.tools.calculator import CalculatorToolComponent
from lfx.components.utilities.calculator_core import CalculatorComponent, format_number

BUDGET_ERROR = "Result would exceed the 10,000-bit limit (about 3,010 digits)"


def _evaluate(expression: str) -> dict:
    return CalculatorComponent(expression=expression).evaluate_expression().data


def _evaluate_legacy(expression: str) -> dict:
    return CalculatorToolComponent(expression=expression)._evaluate_expression(expression)[0].data


@pytest.mark.parametrize("evaluate", [_evaluate, _evaluate_legacy], ids=["component", "legacy"])
@pytest.mark.parametrize(("expression", "expected"), [("True", "1"), ("False", "0"), ("True + 1", "2")])
def test_boolean_results_keep_numeric_formatting(evaluate, expression, expected):
    """Both calculator paths retain the numeric spelling of Boolean literals."""
    assert evaluate(expression) == {"result": expected}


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
    assert _evaluate(expression) == {"error": f"Invalid expression: {BUDGET_ERROR}", "input": expression}


def test_oversized_integer_literal_is_rejected():
    """Hexadecimal literals bypass decimal parser limits but not the result budget."""
    expression = "0x" + "f" * 2600
    assert _evaluate(expression) == {"error": f"Invalid expression: {BUDGET_ERROR}", "input": expression}


def test_legacy_calculator_rejects_oversized_integer_literals():
    """The legacy evaluator must not bypass the size limit for constants or unary results."""
    magnitude = "0x" + "f" * 2600
    for expression in (magnitude, "-" + magnitude):
        result = _evaluate_legacy(expression)
        assert result["input"] == expression
        assert "calculator size limit" in result["error"]


def test_oversized_power_is_rejected_before_the_result_is_computed():
    """9 ** 9 ** 9 used to compute pow(9, 387420489) before anything could stop it."""
    started = time.monotonic()
    result = _evaluate("9 ** 9 ** 9")
    elapsed = time.monotonic() - started

    assert result == {"error": f"Invalid expression: {BUDGET_ERROR}", "input": "9 ** 9 ** 9"}
    assert elapsed < 1.0, f"the expression was computed for {elapsed:.1f}s before being rejected"


def test_legacy_calculator_rejects_the_same_oversized_result():
    """The legacy tool rejects oversized powers before allocating them."""
    started = time.monotonic()
    result = _evaluate_legacy("9 ** 9 ** 9")
    elapsed = time.monotonic() - started

    assert result["input"] == "9 ** 9 ** 9"
    assert "calculator size limit" in result["error"]
    assert elapsed < 1.0, f"the expression was computed for {elapsed:.1f}s before being rejected"


def test_integer_results_within_the_budget_stay_exact():
    """Exact arithmetic still works for every result that fits the budget."""
    assert _evaluate("2 ** 1000")["result"] == str(2**1000)
    assert _evaluate("10 ** 100")["result"] == "1" + "0" * 100
    assert _evaluate("2 ** 10")["result"] == "1024"
    assert _evaluate("123456789 * 1000000000000")["result"] == "123456789000000000000"


def test_format_number_keeps_float_and_integer_results_apart():
    """The formatter is the single place that decides how a number is printed."""
    assert format_number(123456789000000000000) == "123456789000000000000"
    assert format_number(0.3) == "0.3"
    assert format_number(5e-09) == "5e-09"
