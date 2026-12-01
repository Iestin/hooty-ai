"""A calculator that parses expressions instead of running them (no eval)."""

from __future__ import annotations

import ast
import math
import operator

from .base import ToolContext, tool

_SAFE_NAMES = {
    "abs": abs, "round": round, "min": min, "max": max, "sum": sum, "int": int, "float": float,
    "pi": math.pi, "e": math.e, "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos,
    "tan": math.tan, "log": math.log, "log10": math.log10, "log2": math.log2,
    "ceil": math.ceil, "floor": math.floor, "pow": pow,
}  # fmt: skip

_SAFE_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
    ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
}  # fmt: skip

MAX_EXPONENT = 1000


@tool(
    "Evaluate a mathematical expression safely. Supports arithmetic (+, -, *, /, **, %), "
    "parentheses, and math functions (sqrt, sin, cos, tan, log, abs, round, pi, e). "
    "Example: 'sqrt(144) + 3 * (7 - 2)'",
    params={"expression": {"type": "string", "description": "The expression to evaluate"}},
    required=("expression",),
)
def calculate(ctx: ToolContext, expression: str) -> str:
    return evaluate(expression)


def evaluate(expression: str) -> str:
    expression = expression.strip()
    if not expression:
        return "Error: empty expression"
    try:
        result = _eval(ast.parse(expression, mode="eval"))
    except (ArithmeticError, ValueError, TypeError, SyntaxError, RecursionError) as e:
        return f"Error evaluating '{expression}': {e}"
    if isinstance(result, float) and result.is_integer() and abs(result) < 1e15:
        result = int(result)
    return f"{expression} = {result}"


def _eval(node: ast.AST):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, complex)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
        left, right = _eval(node.left), _eval(node.right)
        is_power = isinstance(node.op, ast.Pow) and isinstance(right, (int, float))
        if is_power and abs(right) > MAX_EXPONENT:
            raise ValueError("Exponent too large")
        return _SAFE_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_OPS:
        return _SAFE_OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        func = _SAFE_NAMES.get(node.func.id)
        if not callable(func):
            raise ValueError(f"Unknown function: {node.func.id}")
        return func(*[_eval(arg) for arg in node.args])
    if isinstance(node, ast.Name) and node.id in _SAFE_NAMES:
        return _SAFE_NAMES[node.id]
    if isinstance(node, ast.Tuple):
        return tuple(_eval(e) for e in node.elts)
    raise ValueError(f"Unsupported expression: {type(node).__name__}")
