import ast
import operator
from collections.abc import Callable
from decimal import Context, Decimal, Underflow, localcontext

from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import MessageTextInput
from lfx.io import Output
from lfx.schema.data import Data

# Decimal arithmetic has no binary rounding noise, and its fixed precision bounds the work: 9**9**9 is refused
# at once. The range covers every float, and any integer in it is exact.
CALCULATOR_CONTEXT = Context(prec=320, Emin=-400, Emax=308)
CALCULATOR_CONTEXT.traps[Underflow] = True
SIGNIFICANT_DIGITS = 15
# A sum this many digits below its terms is the rounding error of an exact 0, as in 1/3*3-1.
CANCELLED_DIGITS = 300
OUT_OF_RANGE_MESSAGE = "the result is too large, too small or not a real number"


def to_decimal(value: float) -> Decimal:
    if isinstance(value, float):
        # repr is the shortest text that identifies a float, so 0.1 becomes exactly 0.1.
        return Decimal(repr(value))
    # Refuses an integer literal over the range at once: Decimal takes seconds on a huge hexadecimal one.
    float(value)
    return Decimal(value)


def add(left: Decimal, right: Decimal) -> Decimal:
    total = left + right
    if left and right and total.adjusted() < max(left.adjusted(), right.adjusted()) - CANCELLED_DIGITS:
        return Decimal(0)
    return total


def subtract(left: Decimal, right: Decimal) -> Decimal:
    return add(left, -right)


def divide(left: Decimal, right: Decimal) -> Decimal:
    if not right:
        raise ZeroDivisionError
    return left / right


def power(base: Decimal, exponent: Decimal) -> Decimal:
    if not base and exponent < 0:
        raise ZeroDivisionError
    return base**exponent if exponent else Decimal(1)


def format_result(value: Decimal) -> str:
    """Round to 15 significant digits, but never round the integer part."""
    if not value:
        return "0"
    places = max(0, SIGNIFICANT_DIGITS - 1 - value.adjusted())
    text = f"{round(value, places):f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


class CalculatorComponent(Component):
    display_name = "Calculator"
    description = "Perform basic arithmetic operations on a given expression."
    documentation: str = "https://docs.langflow.org/calculator"
    icon = "calculator"

    # Cache operators dictionary as a class variable
    OPERATORS: dict[type[ast.operator], Callable] = {
        ast.Add: add,
        ast.Sub: subtract,
        ast.Mult: operator.mul,
        ast.Div: divide,
        ast.Pow: power,
    }

    inputs = [
        MessageTextInput(
            name="expression",
            display_name="Expression",
            info="The arithmetic expression to evaluate (e.g., '4*4*(33/22)+12-20').",
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(display_name="JSON", name="result", type_=Data, method="evaluate_expression"),
    ]

    def _eval_expr(self, node: ast.AST) -> Decimal:
        """Evaluate an AST node recursively."""
        if isinstance(node, ast.Constant):
            if isinstance(node.value, int | float):
                return to_decimal(node.value)
            error_msg = f"Unsupported constant type: {type(node.value).__name__}"
            raise TypeError(error_msg)

        if isinstance(node, ast.BinOp):
            op_type = type(node.op)
            if op_type not in self.OPERATORS:
                error_msg = f"Unsupported binary operator: {op_type.__name__}"
                raise TypeError(error_msg)

            left = self._eval_expr(node.left)
            right = self._eval_expr(node.right)
            return self.OPERATORS[op_type](left, right)

        error_msg = f"Unsupported operation or expression type: {type(node).__name__}"
        raise TypeError(error_msg)

    def evaluate_expression(self) -> Data:
        """Evaluate the mathematical expression and return the result."""
        try:
            tree = ast.parse(self.expression, mode="eval")
            with localcontext(CALCULATOR_CONTEXT):
                formatted_result = format_result(self._eval_expr(tree.body))
            self.log(f"Calculation result: {formatted_result}")

            self.status = formatted_result
            return Data(data={"result": formatted_result})

        except ZeroDivisionError:
            error_message = "Error: Division by zero"
            self.status = error_message
            return Data(data={"error": error_message, "input": self.expression})

        except ArithmeticError:
            error_message = f"Invalid expression: {OUT_OF_RANGE_MESSAGE}"
            self.status = error_message
            return Data(data={"error": error_message, "input": self.expression})

        except (SyntaxError, TypeError, KeyError, ValueError, AttributeError) as e:
            error_message = f"Invalid expression: {e!s}"
            self.status = error_message
            return Data(data={"error": error_message, "input": self.expression})

    def build(self):
        """Return the main evaluation function."""
        return self.evaluate_expression
