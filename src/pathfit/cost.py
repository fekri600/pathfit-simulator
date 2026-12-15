"""Split and join cost formulas for simulation scenarios and replay studies."""

import ast
from dataclasses import dataclass, field
from keyword import iskeyword
from math import fsum, isfinite, pow as power, sqrt
import operator


VARIABLES = {
    "k": "number of paths included in the cost calculation",
    "active": "number of paths that carry normal traffic",
    "demand": "requested bandwidth of the virtual link in Mbps",
    "beta": "normal traffic on each included path in Mbps (a list)",
    "reserved": "reserved bandwidth on each included path in Mbps (a list)",
}
DEFAULT_SPLIT = "lambda_s * min(k, kappa) + lambda_soft * max(0, k - kappa)**2"
DEFAULT_JOIN = "lambda_d * sum(beta**2)"

MAX_FORMULA_LENGTH = 500  # characters; also bounds the nesting depth

# ``**`` always works on floats, so a tower such as 9**9**9 overflows at once
# instead of building an enormous integer.
_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.Pow: power}
_PLAIN = (ast.Expression, ast.Load, ast.USub, ast.UAdd, *_BINARY)


def _elementwise(function, *values):
    sizes = {len(value) for value in values if isinstance(value, tuple)}
    if not sizes:
        return function(*values)
    if len(sizes) > 1:
        raise ValueError("lists in a cost formula must have the same length")
    size = sizes.pop()
    columns = [value if isinstance(value, tuple) else (value,) * size for value in values]
    return tuple(function(*row) for row in zip(*columns))


def _extreme(function):
    """min or max: of one list, or elementwise over several arguments."""
    def apply(first, *others):
        return _elementwise(function, first, *others) if others else function(first)
    return apply


def _total(values):
    return fsum(values) if isinstance(values, tuple) else values


_FUNCTIONS = {
    "min": _extreme(min),
    "max": _extreme(max),
    "sum": _total,
    "len": len,
    "abs": lambda value: _elementwise(abs, value),
    "sqrt": lambda value: _elementwise(sqrt, value),
}


def parse_formula(text: str, names: set[str] | None, field_name: str) -> ast.Expression:
    """Parse one arithmetic formula and reject anything that is not arithmetic.

    ``names`` are the variables the formula may use; ``None`` accepts any name,
    which leaves the check for undefined names to the caller.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"{field_name} must be a formula")
    if len(text) > MAX_FORMULA_LENGTH:
        raise ValueError(f"{field_name} is longer than {MAX_FORMULA_LENGTH} characters")
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except SyntaxError as error:
        raise ValueError(f"{field_name} is not a valid formula: {error.msg}") from error
    except (ValueError, RecursionError, MemoryError) as error:
        raise ValueError(f"{field_name} is not a valid formula") from error
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        if isinstance(node, _PLAIN):
            continue
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) \
                and isfinite(node.value):
            continue
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            continue
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
            continue
        if isinstance(node, ast.Name):
            if id(node) in called:
                if node.id in _FUNCTIONS:
                    continue
                raise ValueError(f"{field_name} calls the unknown function {node.id}")
            if node.id in _FUNCTIONS:
                raise ValueError(f"{field_name} uses the function {node.id} as a value")
            if names is None or node.id in names:
                continue
            raise ValueError(f"{field_name} uses the unknown name {node.id}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            continue
        raise ValueError(f"{field_name} may contain only numbers, names, + - * / ** "
                         f"and the functions {', '.join(sorted(_FUNCTIONS))}")
    return tree


def _names(tree) -> set[str]:
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} - set(_FUNCTIONS)


def _evaluate(node, values):
    if isinstance(node, ast.Expression):
        return _evaluate(node.body, values)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.UnaryOp):
        operand = _evaluate(node.operand, values)
        return _elementwise(operator.neg, operand) if isinstance(node.op, ast.USub) else operand
    if isinstance(node, ast.BinOp):
        return _elementwise(_BINARY[type(node.op)], _evaluate(node.left, values),
                            _evaluate(node.right, values))
    return _FUNCTIONS[node.func.id](*(_evaluate(argument, values) for argument in node.args))


def _check_parameters(parameters, reserved: set[str]) -> None:
    for name, value in parameters.items():
        if not isinstance(name, str) or not name.isidentifier() or iskeyword(name) \
                or name in reserved:
            raise ValueError(f"cost parameter {name!r} is not a usable name")
        if type(value) not in (int, float) or not isfinite(value):
            raise ValueError(f"cost parameter {name} must be a finite number")


@dataclass(frozen=True)
class CostModel:
    """Cost of one admitted virtual link for the paths supplied by the caller.

    Both formulas are parsed and checked once, when the model is created.
    """

    split: str = DEFAULT_SPLIT
    join: str = DEFAULT_JOIN
    parameters: dict = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.parameters, dict):
            raise ValueError("cost parameters must be a mapping of names to numbers")
        _check_parameters(self.parameters, set(VARIABLES) | set(_FUNCTIONS))
        trees = {label: parse_formula(text, None, f"cost.{label}")
                 for label, text in (("split", self.split), ("join", self.join))}
        object.__setattr__(self, "_trees", trees)

    def missing(self, extra: tuple[str, ...] = ()) -> list[str]:
        """Names missing from the formula variables, parameters and caller overrides."""
        known = set(VARIABLES) | set(self.parameters) | set(extra)
        used = set().union(*(_names(tree) for tree in self._trees.values()))
        return sorted(used - known)

    def evaluate(self, demand: float, traffic: tuple[float, ...], reserved: tuple[float, ...],
                 **overrides: float) -> tuple[float, float]:
        """Return the split cost and the join cost."""
        _check_parameters(overrides, set(_FUNCTIONS))
        values = {**self.parameters, **overrides, "k": len(traffic), "demand": demand,
                  "active": sum(rate > 0 for rate in traffic),
                  "beta": tuple(traffic), "reserved": tuple(reserved)}
        result = []
        for label, tree in self._trees.items():
            unknown = sorted(_names(tree) - set(values))
            if unknown:
                raise ValueError(f"cost.{label} uses the unknown name {unknown[0]}")
            try:
                value = _evaluate(tree, values)
                if isinstance(value, tuple) or not isfinite(value) or value < 0:
                    raise ValueError("it must give one finite nonnegative number")
                result.append(float(value))
            except (ArithmeticError, TypeError, ValueError, RecursionError) as error:
                raise ValueError(f"cost.{label} could not be evaluated: {error}") from error
        return result[0], result[1]
