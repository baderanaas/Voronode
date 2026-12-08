"""PythonREPLTool evaluates calculations and refuses anything else."""

import math
import statistics
from decimal import Decimal

import pytest

from backend.agents.tools.python_repl_tool import PythonREPLTool
from backend.agents.tools.safe_expression import (
    MAX_SEQUENCE_LEN,
    CalculationSyntaxError,
    EvaluationLimitError,
    SafeEvaluator,
    UnsafeCodeError,
)


def run(code):
    return SafeEvaluator().run(code)


@pytest.mark.parametrize(
    "code, expected",
    [
        ("2 + 3 * 4", "14"),
        ("x = 10\ny = x ** 2\ny", "100"),
        ("values = [100, 250, 400]\nsum(values) / len(values)", "250.0"),
        ("statistics.stdev([2, 4, 4, 4, 5, 5, 7, 9])", str(statistics.stdev([2, 4, 4, 4, 5, 5, 7, 9]))),
        ("math.sqrt(16)", "4.0"),
        ("[v * 2 for v in range(4) if v % 2 == 0]", "[0, 4]"),
        ("{k: v for k, v in zip(['a', 'b'], [1, 2])}", "{'a': 1, 'b': 2}"),
        ("rate = 0.08\ncash = [-1000, 300, 400, 500]\nround(sum(c / (1 + rate) ** t for t, c in enumerate(cash)), 2)",
         str(round(sum(c / 1.08 ** t for t, c in enumerate([-1000, 300, 400, 500])), 2))),
        ("statistics.quantiles([1, 2, 3, 4, 5, 6, 7, 8], n=4)", str(statistics.quantiles([1, 2, 3, 4, 5, 6, 7, 8], n=4))),
        ("print('total', 5)\nprint(6)", "total 5\n6"),
        ("t = 0\nt += 5\nt", "5"),
        ("[1, 2, 3][-1]", "3"),
        ("math.pi > 3 and 1 < 2 < 3", "True"),
    ],
)
def test_calculations(code, expected):
    assert run(code) == expected


@pytest.mark.parametrize(
    "code",
    [
        "().__class__.__base__.__subclasses__()",
        "import os",
        "__import__('os')",
        "open('/etc/passwd').read()",
        "math.__loader__",
        "statistics.sys",
        "x = 'a'\nx.upper()",
        "'{0.__class__}'.format(1)",
        "f'{1}'",
        "for i in range(3): pass",
        "while True: pass",
        "def f(): pass",
        "lambda: 1",
        "getattr(1, 'real')",
        "eval('1')",
        "exec('1')",
        "_secret = 1",
        "sum = 1",
        "[c for c in ().__class__.__mro__]",
        "len.__self__",
        "print(*[1])",
        "pow(2, 10)",
        "map(abs, [1])",
    ],
)
def test_escapes_are_refused(code):
    with pytest.raises(UnsafeCodeError):
        run(code)


@pytest.mark.parametrize(
    "code",
    [
        "10 ** 10000",
        "(2 ** 900) ** 900",
        "[0] * (MAX + 1)".replace("MAX", str(MAX_SEQUENCE_LEN)),
        "'a' * 10 ** 9",
        "list(range(10 ** 9))",
        "x = [1]\nx = x + x\nx = x + x\nx = x * 100000",
        "[a * b for a in range(1000) for b in range(1000)]",
        "statistics.quantiles([1, 2, 3], n=10 ** 9)",
        "x" * 5000,
        "int(Decimal('1E+1000000'))",
        "Decimal('1E+5000') * 1",
        "[list(range(100000)) for i in range(1000)]",
        "[sorted(range(100000)) for i in range(1500)]",
        "a = [7, 3, 11, 5] * 25000\n[median(a) for k in range(5000)]",
        "a = list(range(100000))\n[statistics.pstdev(a) for k in range(2000)]",
    ],
)
def test_resource_limits(code):
    with pytest.raises(EvaluationLimitError):
        run(code)


def test_comprehension_variables_do_not_leak():
    evaluator = SafeEvaluator()
    evaluator.run("total = 1\n[total for total in range(3)]")
    assert evaluator.variables["total"] == 1


def test_tool_reports_refusals_without_running():
    tool = PythonREPLTool()
    result = tool.run(action="```python\n().__class__.__subclasses__()\n```", user_id="u")
    assert result["success"] is False
    assert result["error"].startswith("Not allowed")


def test_tool_returns_result():
    result = PythonREPLTool().run(code="round(math.fsum([0.1] * 10), 2)", user_id="u")
    assert result == {"result": "1.0", "success": True, "code": "round(math.fsum([0.1] * 10), 2)"}


def test_tool_reports_runtime_errors():
    result = PythonREPLTool().run(code="1 / 0", user_id="u")
    assert result["success"] is False
    assert "ZeroDivisionError" in result["error"]


def test_print_does_not_touch_process_stdout(capsys):
    PythonREPLTool().run(code="print('inside')", user_id="u")
    assert capsys.readouterr().out == ""


def test_math_module_object_not_reachable():
    with pytest.raises((UnsafeCodeError, NameError)):
        run("m = math\nm")
    assert math.sqrt(4) == 2


def test_mean_keeps_decimal_exact():
    assert run("mean([Decimal('0.1'), Decimal('0.2')])") == str(Decimal("0.15"))


def test_prose_is_reported_as_unparseable_not_refused():
    with pytest.raises(CalculationSyntaxError):
        run("compute the NPV, rate = 8%")
    result = PythonREPLTool().run(code="compute the NPV, rate = 8%", user_id="u")
    assert result["error"].startswith("Could not parse")


def test_underscore_loop_variable_allowed():
    assert run("[1 for _ in range(3)]") == "[1, 1, 1]"
