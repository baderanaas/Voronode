"""
Evaluator for small calculation scripts written by the LLM.

The code is parsed into a syntax tree and walked node by node; nothing is
passed to exec or eval. Only arithmetic, comparisons, literals, variables,
comprehensions, indexing and a fixed set of math/statistics functions are
understood. Attribute access other than ``math.<fn>`` / ``statistics.<fn>``,
imports, loops, function or class definitions and names starting with an
underscore are rejected before anything runs. Work is bounded by a step
budget and by caps on number and sequence sizes, so a script cannot hang a
worker or exhaust memory: every container built counts against a total
element budget, and Decimal values are kept to a bounded exponent.

Compared with the old exec-based tool, pow, map, filter, getattr and the
datetime/json/re/fractions/numpy/pandas modules are gone on purpose: each
either bypasses these limits or exposes attributes that reach the interpreter.
"""

from __future__ import annotations

import ast
import math
import operator
import statistics
import time
from decimal import Decimal
from typing import Any, Callable, Dict, List

MAX_CODE_CHARS = 4000
MAX_STEPS = 200_000
MAX_SEQUENCE_LEN = 100_000
MAX_INT_BITS = 4096
MAX_OUTPUT_CHARS = 10_000
MAX_TOTAL_ELEMENTS = 1_000_000
MAX_DECIMAL_EXPONENT = 1300
MAX_SECONDS = 2.0


class UnsafeCodeError(ValueError):
    """The script uses something the evaluator does not allow."""


class EvaluationLimitError(ValueError):
    """The script exceeded a step, size or output limit."""


class CalculationSyntaxError(ValueError):
    """The text is not a parseable calculation."""


def _bounded_range(*args: int) -> range:
    """range() that refuses to describe more than MAX_SEQUENCE_LEN items."""
    result = range(*args)
    if len(result) > MAX_SEQUENCE_LEN:
        raise EvaluationLimitError(f"range longer than {MAX_SEQUENCE_LEN}")
    return result


def _median(values):
    return statistics.median(list(values))


_FUNCTIONS: Dict[str, Callable[..., Any]] = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "float": float,
    "int": int,
    "len": len,
    "list": list,
    "max": max,
    "min": min,
    "range": _bounded_range,
    "round": round,
    "set": set,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
    "Decimal": Decimal,
    "median": _median,
    "mean": statistics.mean,
}


def _quantiles(data, *, n: int = 4, method: str = "exclusive"):
    """statistics.quantiles with n capped, so it cannot build a huge list."""
    if not 1 <= n <= 1000:
        raise EvaluationLimitError("quantiles n must be between 1 and 1000")
    return statistics.quantiles(list(data), n=n, method=method)


_MODULE_FUNCTIONS: Dict[str, Dict[str, Any]] = {
    "math": {
        name: getattr(math, name)
        for name in (
            "ceil", "floor", "sqrt", "exp", "log", "log10", "log2", "fabs",
            "isclose", "fsum", "pi", "e", "inf", "isfinite",
        )
    },
    "statistics": {
        name: getattr(statistics, name)
        for name in (
            "mean", "fmean", "median", "median_low", "median_high", "mode",
            "multimode", "stdev", "pstdev", "variance", "pvariance",
            "geometric_mean", "harmonic_mean",
        )
    }
    | {"quantiles": _quantiles},
}

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg, ast.Not: operator.not_}

_COMPARE_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


class SafeEvaluator:
    """Runs one script; create a new instance per script."""

    def __init__(self, variables: Dict[str, Any] | None = None):
        self.variables: Dict[str, Any] = dict(variables or {})
        self.output: List[str] = []
        self._output_chars = 0
        self._steps = 0
        self._elements = 0
        self._deadline = time.monotonic() + MAX_SECONDS

    def run(self, code: str) -> str:
        """
        Execute the script and return printed output, or the value of the last
        expression when nothing was printed.
        """
        if len(code) > MAX_CODE_CHARS:
            raise EvaluationLimitError(f"code longer than {MAX_CODE_CHARS} characters")
        try:
            tree = ast.parse(code, mode="exec")
        except SyntaxError as e:
            raise CalculationSyntaxError(e.msg) from None

        last_value: Any = None
        for statement in tree.body:
            last_value = self._statement(statement)

        if self.output:
            return "\n".join(self.output)
        if last_value is not None:
            return self._clip(str(last_value))
        return ""

    def _statement(self, node: ast.stmt) -> Any:
        if isinstance(node, ast.Expr):
            return self._eval(node.value)
        if isinstance(node, ast.Assign):
            value = self._eval(node.value)
            for target in node.targets:
                self._assign(target, value)
            return None
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            current = self._name(node.target.id)
            value = self._binop(node.op, current, self._eval(node.value))
            self._assign(node.target, value)
            return None
        raise UnsafeCodeError(f"statement not allowed: {type(node).__name__}")

    def _assign(self, target: ast.expr, value: Any) -> None:
        if isinstance(target, ast.Name):
            self._check_name(target.id)
            if target.id in _FUNCTIONS or target.id in _MODULE_FUNCTIONS:
                raise UnsafeCodeError(f"cannot reassign {target.id}")
            self.variables[target.id] = value
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            items = list(value)
            if len(items) != len(target.elts):
                raise ValueError("unpacking length mismatch")
            for element, item in zip(target.elts, items):
                self._assign(element, item)
            return
        raise UnsafeCodeError("only plain names can be assigned")

    def _eval(self, node: ast.expr) -> Any:
        self._tick()
        if isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float, str, bool, type(None))):
                raise UnsafeCodeError("constant type not allowed")
            return node.value
        if isinstance(node, ast.Name):
            return self._name(node.id)
        if isinstance(node, ast.BinOp):
            return self._binop(node.op, self._eval(node.left), self._eval(node.right))
        if isinstance(node, ast.UnaryOp):
            op = _UNARY_OPS.get(type(node.op))
            if op is None:
                raise UnsafeCodeError("operator not allowed")
            return op(self._eval(node.operand))
        if isinstance(node, ast.BoolOp):
            return self._boolop(node)
        if isinstance(node, ast.Compare):
            return self._compare(node)
        if isinstance(node, ast.IfExp):
            return self._eval(node.body) if self._eval(node.test) else self._eval(node.orelse)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            items = [self._eval(e) for e in node.elts]
            kind = {ast.List: list, ast.Tuple: tuple, ast.Set: set}[type(node)]
            return self._sized(kind(items))
        if isinstance(node, ast.Dict):
            keys = [k for k in node.keys if k is not None]
            if len(keys) != len(node.keys):
                raise UnsafeCodeError("dict unpacking not allowed")
            return {self._eval(k): self._eval(v) for k, v in zip(keys, node.values)}
        if isinstance(node, ast.Subscript):
            return self._subscript(node)
        if isinstance(node, ast.Call):
            return self._call(node)
        if isinstance(node, ast.Attribute):
            return self._module_attribute(node)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            return self._comprehension(node)
        raise UnsafeCodeError(f"expression not allowed: {type(node).__name__}")

    def _name(self, name: str) -> Any:
        self._check_name(name)
        if name in self.variables:
            return self.variables[name]
        if name in _FUNCTIONS:
            return _FUNCTIONS[name]
        if name in ("True", "False", "None"):
            return {"True": True, "False": False, "None": None}[name]
        raise NameError(f"name '{name}' is not defined")

    @staticmethod
    def _check_name(name: str) -> None:
        if name.startswith("_") and name != "_":
            raise UnsafeCodeError("names starting with '_' are not allowed")

    def _binop(self, op: ast.operator, left: Any, right: Any) -> Any:
        func = _BIN_OPS.get(type(op))
        if func is None:
            raise UnsafeCodeError("operator not allowed")
        if isinstance(op, ast.Pow) and isinstance(right, (int, float)):
            if abs(right) > 1000:
                raise EvaluationLimitError("exponent too large")
            if isinstance(left, int) and left.bit_length() * abs(right) > MAX_INT_BITS:
                raise EvaluationLimitError("number too large")
        if isinstance(op, ast.Mult):
            for seq, count in ((left, right), (right, left)):
                if isinstance(seq, (str, list, tuple)) and isinstance(count, int):
                    if len(seq) * max(count, 0) > MAX_SEQUENCE_LEN:
                        raise EvaluationLimitError("sequence too long")
        return self._sized(func(left, right))

    def _boolop(self, node: ast.BoolOp) -> Any:
        result: Any = None
        for value_node in node.values:
            result = self._eval(value_node)
            if isinstance(node.op, ast.And) and not result:
                return result
            if isinstance(node.op, ast.Or) and result:
                return result
        return result

    def _compare(self, node: ast.Compare) -> bool:
        left = self._eval(node.left)
        for op, right_node in zip(node.ops, node.comparators):
            func = _COMPARE_OPS.get(type(op))
            if func is None:
                raise UnsafeCodeError("comparison not allowed")
            right = self._eval(right_node)
            if not func(left, right):
                return False
            left = right
        return True

    def _subscript(self, node: ast.Subscript) -> Any:
        target = self._eval(node.value)
        if not isinstance(target, (list, tuple, dict, str, range)):
            raise UnsafeCodeError("indexing only works on lists, tuples, dicts and strings")
        if isinstance(node.slice, ast.Slice):
            parts = [
                self._eval(p) if p is not None else None
                for p in (node.slice.lower, node.slice.upper, node.slice.step)
            ]
            return target[slice(*parts)]
        return target[self._eval(node.slice)]

    def _module_attribute(self, node: ast.Attribute) -> Any:
        if isinstance(node.value, ast.Name) and node.value.id in _MODULE_FUNCTIONS:
            functions = _MODULE_FUNCTIONS[node.value.id]
            if node.attr in functions:
                return functions[node.attr]
        raise UnsafeCodeError("attribute access not allowed")

    def _call(self, node: ast.Call) -> Any:
        if isinstance(node.func, ast.Name) and node.func.id == "print":
            self._print(" ".join(str(self._eval(a)) for a in node.args))
            return None
        if isinstance(node.func, ast.Name):
            self._check_name(node.func.id)
            if node.func.id not in _FUNCTIONS or node.func.id in self.variables:
                raise UnsafeCodeError(f"function not allowed: {node.func.id}")
            func = _FUNCTIONS[node.func.id]
        elif isinstance(node.func, ast.Attribute):
            func = self._module_attribute(node.func)
        else:
            raise UnsafeCodeError("only named functions can be called")
        if any(isinstance(a, ast.Starred) for a in node.args):
            raise UnsafeCodeError("argument unpacking not allowed")
        args = [self._eval(a) for a in node.args]
        for arg in args:
            if isinstance(arg, (str, list, tuple, set, dict, range)):
                self._charge_steps(len(arg))
        kwargs = {}
        for keyword in node.keywords:
            if keyword.arg is None:
                raise UnsafeCodeError("keyword unpacking not allowed")
            kwargs[keyword.arg] = self._eval(keyword.value)
        if func in (list, tuple, set, sorted, dict, sum, max, min, any, all):
            args = [self._materialize(a) for a in args]
        if func is int and any(isinstance(a, (Decimal, float, str)) for a in args):
            args = [self._sized(a) if isinstance(a, Decimal) else a for a in args]
        return self._sized(func(*args, **kwargs))

    def _comprehension(self, node) -> Any:
        outer = dict(self.variables)
        results: List[Any] = []

        def walk(index: int) -> None:
            if index == len(node.generators):
                if isinstance(node, ast.DictComp):
                    results.append((self._eval(node.key), self._eval(node.value)))
                else:
                    results.append(self._eval(node.elt))
                if len(results) > MAX_SEQUENCE_LEN:
                    raise EvaluationLimitError("comprehension too long")
                return
            generator = node.generators[index]
            if generator.is_async:
                raise UnsafeCodeError("async comprehension not allowed")
            for item in self._materialize(self._eval(generator.iter)):
                self._tick()
                self._assign(generator.target, item)
                if all(self._eval(condition) for condition in generator.ifs):
                    walk(index + 1)

        try:
            walk(0)
        finally:
            self.variables = outer
        if isinstance(node, ast.DictComp):
            return self._sized(dict(results))
        if isinstance(node, ast.SetComp):
            return self._sized(set(results))
        return self._sized(results)

    def _materialize(self, value: Any) -> Any:
        """Read at most MAX_SEQUENCE_LEN items from an iterable."""
        if isinstance(value, (list, tuple, set, dict, str, range)):
            if len(value) > MAX_SEQUENCE_LEN:
                raise EvaluationLimitError("sequence too long")
            self._charge_elements(len(value))
            return value
        items = []
        for item in value:
            self._tick()
            items.append(item)
            if len(items) > MAX_SEQUENCE_LEN:
                raise EvaluationLimitError("sequence too long")
        return items

    def _sized(self, value: Any) -> Any:
        if isinstance(value, int) and not isinstance(value, bool):
            if value.bit_length() > MAX_INT_BITS:
                raise EvaluationLimitError("number too large")
        elif isinstance(value, Decimal):
            if value.is_finite() and abs(value.adjusted()) > MAX_DECIMAL_EXPONENT:
                raise EvaluationLimitError("number too large")
        elif isinstance(value, (str, list, tuple, set, dict)):
            if len(value) > MAX_SEQUENCE_LEN:
                raise EvaluationLimitError("sequence too long")
            self._charge_elements(len(value))
        return value

    def _charge_elements(self, count: int) -> None:
        """Count every element built, so many medium containers still hit a limit."""
        self._elements += count
        if self._elements > MAX_TOTAL_ELEMENTS:
            raise EvaluationLimitError("calculation builds too much data")
        self._charge_steps(count // 10)

    def _tick(self) -> None:
        self._charge_steps(1)

    def _charge_steps(self, count: int) -> None:
        """Charge work; built-in calls cost in proportion to the data they receive."""
        self._steps += count
        if self._steps > MAX_STEPS:
            raise EvaluationLimitError("calculation took too many steps")
        if time.monotonic() > self._deadline:
            raise EvaluationLimitError(f"calculation took longer than {MAX_SECONDS:g}s")

    def _print(self, text: str) -> None:
        self._output_chars += len(text) + 1
        if self._output_chars > MAX_OUTPUT_CHARS:
            raise EvaluationLimitError("too much output")
        self.output.append(text)

    @staticmethod
    def _clip(text: str) -> str:
        return text if len(text) <= MAX_OUTPUT_CHARS else text[:MAX_OUTPUT_CHARS] + "..."
