import pytest
from lfx.components.helpers.calculator_core import CalculatorComponent
from lfx.components.tools.calculator import CalculatorToolComponent

from tests.base import ComponentTestBaseWithoutClient


class TestCalculatorComponent(ComponentTestBaseWithoutClient):
    @pytest.fixture
    def component_class(self):
        return CalculatorComponent

    @pytest.fixture
    def default_kwargs(self):
        return {"expression": "2 + 2", "_session_id": "test_session"}

    @pytest.fixture
    def file_names_mapping(self):
        return []

    def test_basic_calculation(self, component_class, default_kwargs):
        # Arrange
        component = component_class(**default_kwargs)

        # Act
        result = component.evaluate_expression()

        # Assert
        assert result.data["result"] == "4"

    def test_complex_calculation(self, component_class):
        # Arrange
        component = component_class(expression="4*4*(33/22)+12-20", _session_id="test_session")

        # Act
        result = component.evaluate_expression()

        # Assert
        assert float(result.data["result"]) == pytest.approx(16)

    def test_division_by_zero(self, component_class):
        # Arrange
        component = component_class(expression="1/0", _session_id="test_session")

        # Act
        result = component.evaluate_expression()

        # Assert
        assert "error" in result.data
        assert result.data["error"] == "Error: Division by zero"

    def test_invalid_expression(self, component_class):
        # Arrange
        component = component_class(expression="2 + *", _session_id="test_session")

        # Act
        result = component.evaluate_expression()

        # Assert
        assert "error" in result.data
        assert "Invalid expression" in result.data["error"]

    def test_unsupported_operation(self, component_class):
        # Arrange
        component = component_class(expression="sqrt(16)", _session_id="test_session")

        # Act
        result = component.evaluate_expression()

        # Assert
        assert "error" in result.data
        assert "Unsupported operation" in result.data["error"]

    def test_component_frontend_node(self, component_class, default_kwargs):
        # Arrange
        component = component_class(**default_kwargs)

        # Act
        frontend_node = component.to_frontend_node()

        # Assert
        node_data = frontend_node["data"]["node"]
        assert node_data["display_name"] == "Calculator"
        assert node_data["description"] == "Perform basic arithmetic operations on a given expression."
        assert node_data["icon"] == "calculator"


def _evaluate(expression: str) -> dict:
    return CalculatorComponent(expression=expression).evaluate_expression().data


def _evaluate_legacy(expression: str) -> dict:
    return CalculatorToolComponent(expression=expression).run_model()[0].data


@pytest.mark.parametrize("evaluate", [_evaluate, _evaluate_legacy], ids=["calculator", "legacy-tool"])
class TestCalculatorPrecision:
    @pytest.mark.parametrize(
        ("expression", "expected"),
        [
            ("5/1000000000", "0.000000005"),
            ("0.0000015", "0.0000015"),
            ("123456789 * 1000000000000", "123456789000000000000"),
            ("2**100", "1267650600228229401496703205376"),
            ("10**20/3", "33333333333333333333"),
            ("1/3", "0.333333333333333"),
            ("1/3*3", "1"),
            ("0.1+0.2-0.3", "0"),
            ("100.1-100", "0.1"),
            ("10**20", "100000000000000000000"),
            ("0**0", "1"),
            ("1/3*0*(1/3)", "0"),
            ("0*(0-1)", "0"),
            ("1/3*3-1", "0"),
            ("(1/3*3-1)*10**308", "0"),
            ("0+10**(0-305)", f"0.{'0' * 304}1"),
            ("1e-308/3*10**308", "0.333333333333333"),
        ],
    )
    def test_should_keep_the_significant_digits(self, evaluate, expression, expected):
        assert evaluate(expression) == {"result": expected}

    @pytest.mark.parametrize("expression", ["1/0", "0/0", "0**(0-1)", "1/(1/3*3-1)"])
    def test_should_report_a_division_by_zero(self, evaluate, expression):
        assert evaluate(expression)["error"] == "Error: Division by zero"

    @pytest.mark.parametrize(
        "expression",
        [
            "9**9**9",
            "(1/9)**(9**9)",
            "(0-8)**0.5",
            pytest.param(f"0x{'f' * 500_000}", id="huge-hex-literal"),
        ],
    )
    def test_should_refuse_a_result_it_cannot_represent(self, evaluate, expression):
        """9**9**9 as an exact integer would use all the memory, and a tiny result must not become 0."""
        assert "too large, too small or not a real number" in evaluate(expression)["error"]
