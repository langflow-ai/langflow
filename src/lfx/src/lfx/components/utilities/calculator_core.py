import ast
import operator
from collections.abc import Callable

from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import MessageTextInput
from lfx.io import Output
from lfx.schema.data import Data

# Keeping integer results exact removed the float overflow that used to stop an
# oversized computation, so integer results are bounded here instead.
#
# The budget protects two invariants:
#   1. Computing a result cannot monopolise the process. Every guarded operation on
#      numbers of at most this many bits finishes in microseconds, and an integer
#      power is rejected before it is taken, not after it is allocated.
#   2. Every result stays printable. format_number renders an int with str(), and
#      CPython refuses an int-to-str conversion above sys.get_int_max_str_digits()
#      (4_300 digits by default). Staying below that keeps the failure the readable
#      message below instead of an opaque ValueError raised after the computation.
MAX_INT_BITS = 10_000
# floor(MAX_INT_BITS * log10(2)); only used to spell the limit in decimal digits.
MAX_INT_DIGITS = 3_010


def _budget_error() -> OverflowError:
    """Build the readable error raised for a result that would not fit the budget."""
    msg = f"Result would exceed the {MAX_INT_BITS:,}-bit limit (about {MAX_INT_DIGITS:,} digits)"
    return OverflowError(msg)


def ensure_result_within_budget(value: float) -> int | float:
    """Reject an integer result that would allocate an excessive number of bits.

    Raises:
        OverflowError: The integer result is larger than MAX_INT_BITS bits. It is raised as
            OverflowError so evaluate_expression reports it like any other unusable result.
    """
    if isinstance(value, int) and value.bit_length() > MAX_INT_BITS:
        raise _budget_error()
    return value


def pow_within_budget(base: float, exponent: float) -> int | float:
    """Take an integer power only when its result is known to fit the budget.

    The result size is bounded before the power is taken: for an integer base above one,
    base ** exponent has at least (base.bit_length() - 1) * exponent + 1 bits, so an
    oversized result is rejected instead of being allocated. Float operands and the bases
    0, 1 and -1 keep their previous behaviour, because their results are cheap.
    """
    if isinstance(base, int) and isinstance(exponent, int) and exponent > 0 and abs(base) > 1:
        lower_bound_bits = (abs(base).bit_length() - 1) * exponent + 1
        if lower_bound_bits > MAX_INT_BITS:
            raise _budget_error()
    return ensure_result_within_budget(base**exponent)


def format_number(value: float) -> str:
    """Render an arithmetic result without dropping its significant digits.

    Args:
        value: The number the expression evaluated to. Integers stay integers, so an exact integer result is
            printed with all of its digits.

    Returns:
        The shortest text that still identifies the value: `15` significant digits for a float, which hides the
        binary rounding noise of expressions such as `0.1 + 0.2` while keeping small results like `5e-09`.
    """
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    return f"{value:.15g}"


class CalculatorComponent(Component):
    display_name = "Calculator"
    description = "Perform basic arithmetic operations on a given expression."
    documentation: str = "https://docs.langflow.org/calculator"
    icon = "calculator"

    # Cache operators dictionary as a class variable
    OPERATORS: dict[type[ast.operator], Callable] = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.Pow: operator.pow,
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

    def _eval_expr(self, node: ast.AST) -> int | float:
        """Evaluate an AST node recursively.

        Integer literals and integer arithmetic stay exact: converting them to `float` first would round results
        beyond 2**53, so `123456789 * 1000000000000` would come back with wrong digits.
        """
        if isinstance(node, ast.Constant):
            if isinstance(node.value, int | float):
                return ensure_result_within_budget(node.value)
            error_msg = f"Unsupported constant type: {type(node.value).__name__}"
            raise TypeError(error_msg)

        if isinstance(node, ast.BinOp):
            op_type = type(node.op)
            if op_type not in self.OPERATORS:
                error_msg = f"Unsupported binary operator: {op_type.__name__}"
                raise TypeError(error_msg)

            left = self._eval_expr(node.left)
            right = self._eval_expr(node.right)
            if op_type is ast.Pow:
                return pow_within_budget(left, right)
            return ensure_result_within_budget(self.OPERATORS[op_type](left, right))

        error_msg = f"Unsupported operation or expression type: {type(node).__name__}"
        raise TypeError(error_msg)

    def evaluate_expression(self) -> Data:
        """Evaluate the mathematical expression and return the result."""
        try:
            tree = ast.parse(self.expression, mode="eval")
            result = self._eval_expr(tree.body)

            formatted_result = format_number(result)
            self.log(f"Calculation result: {formatted_result}")

            self.status = formatted_result
            return Data(data={"result": formatted_result})

        except ZeroDivisionError:
            error_message = "Error: Division by zero"
            self.status = error_message
            return Data(data={"error": error_message, "input": self.expression})

        except (SyntaxError, TypeError, KeyError, ValueError, AttributeError, OverflowError) as e:
            error_message = f"Invalid expression: {e!s}"
            self.status = error_message
            return Data(data={"error": error_message, "input": self.expression})

    def build(self):
        """Return the main evaluation function."""
        return self.evaluate_expression
