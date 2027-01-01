import ast
import operator
from typing import TYPE_CHECKING

from langchain_core.tools import ToolException
from pydantic import BaseModel, Field

from lfx.base.langchain_utilities.model import LCToolComponent
from lfx.components.utilities.calculator_core import format_number
from lfx.field_typing import Tool
from lfx.inputs.inputs import MessageTextInput
from lfx.log.logger import logger
from lfx.schema.data import Data

if TYPE_CHECKING:
    from collections.abc import Callable


class CalculatorToolComponent(LCToolComponent):
    display_name = "Calculator"
    description = "Perform basic arithmetic operations on a given expression."
    icon = "calculator"
    name = "CalculatorTool"
    legacy = True
    replacement = ["utilities.CalculatorComponent"]

    inputs = [
        MessageTextInput(
            name="expression",
            display_name="Expression",
            info="The arithmetic expression to evaluate (e.g., '4*4*(33/22)+12-20').",
        ),
    ]

    class CalculatorToolSchema(BaseModel):
        expression: str = Field(..., description="The arithmetic expression to evaluate.")

    def run_model(self) -> list[Data]:
        return self._evaluate_expression(self.expression)

    def build_tool(self) -> Tool:
        from langchain_core.tools import StructuredTool

        return StructuredTool.from_function(
            name="calculator",
            description="Evaluate basic arithmetic expressions. Input should be a string containing the expression.",
            func=self._eval_expr_with_error,
            args_schema=self.CalculatorToolSchema,
        )

    # Bound every intermediate value as well as the work of a single power.
    _MAX_INTEGER_BITS = 4096
    _MAX_EXPRESSION_LENGTH = 4096

    def _check_size(self, value):
        if isinstance(value, int) and value.bit_length() > self._MAX_INTEGER_BITS:
            msg = "Integer exceeds the calculator size limit."
            raise ValueError(msg)
        return value

    def _eval_expr(self, node):
        # ast.Num was removed in Python 3.14; ast.Constant covers numeric literals since 3.8.
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return self._check_size(node.value)
        if isinstance(node, ast.BinOp):
            left_val = self._eval_expr(node.left)
            right_val = self._eval_expr(node.right)
            # Check a lower bound before allocating an integer power.
            if (
                isinstance(node.op, ast.Pow)
                and isinstance(left_val, int)
                and isinstance(right_val, int)
                and right_val > 0
                and (left_val.bit_length() - 1) * right_val >= self._MAX_INTEGER_BITS
            ):
                msg = "Power exceeds the calculator size limit."
                raise ValueError(msg)
            return self._check_size(self.operators[type(node.op)](left_val, right_val))
        if isinstance(node, ast.UnaryOp):
            operand_val = self._eval_expr(node.operand)
            return self._check_size(self.operators[type(node.op)](operand_val))
        if isinstance(node, ast.Call):
            msg = (
                "Function calls like sqrt(), sin(), cos() etc. are not supported. "
                "Only basic arithmetic operations (+, -, *, /, **) are allowed."
            )
            raise TypeError(msg)
        msg = f"Unsupported operation or expression type: {type(node).__name__}"
        raise TypeError(msg)

    def _eval_expr_with_error(self, expression: str) -> list[Data]:
        try:
            return self._evaluate_expression(expression)
        except Exception as e:
            raise ToolException(str(e)) from e

    def _evaluate_expression(self, expression: str) -> list[Data]:
        try:
            if len(expression) > self._MAX_EXPRESSION_LENGTH:
                msg = "Expression exceeds the calculator size limit."
                raise ValueError(msg)
            tree = ast.parse(expression, mode="eval")
            result = self._eval_expr(tree.body)

            # Format the result without dropping significant digits
            formatted_result = format_number(result)

            self.status = formatted_result
            return [Data(data={"result": formatted_result})]

        except (SyntaxError, TypeError, KeyError, ValueError) as e:
            error_message = f"Invalid expression: {e}"
            self.status = error_message
            return [Data(data={"error": error_message, "input": expression})]
        except ZeroDivisionError:
            error_message = "Error: Division by zero"
            self.status = error_message
            return [Data(data={"error": error_message, "input": expression})]
        except Exception as e:  # noqa: BLE001
            logger.debug("Error evaluating expression", exc_info=True)
            error_message = f"Error: {e}"
            self.status = error_message
            return [Data(data={"error": error_message, "input": expression})]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.operators: dict[type[ast.operator | ast.unaryop], Callable] = {
            ast.Add: operator.add,
            ast.Sub: operator.sub,
            ast.Mult: operator.mul,
            ast.Div: operator.truediv,
            ast.Pow: operator.pow,
        }
