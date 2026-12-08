"""math_check: exact answers, each checked; unsafe input refused before SymPy reads it."""

import asyncio
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("prebuilt_math_check_skill", Path(__file__).with_name("skill.py"))
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

HAVE = mod.sympy is not None


def run(**kw):
    return asyncio.run(mod.Skill().execute(**kw))


def test_unsafe_input_is_refused_before_parsing():
    for bad in ("__import__('os')", "x.__class__", "open('f')", "[1,2]", "a_b", "lambda: 1", "x" * 500):
        r = run(operation="evaluate", expression=bad)
        assert r.error and ("math_check" in r.error)


def test_without_sympy_it_says_so(monkeypatch):
    monkeypatch.setattr(mod, "sympy", None)
    r = run(operation="evaluate", expression="1+1")
    assert r.error and "not installed" in r.error


def test_solve_checks_each_solution():
    if not HAVE:
        return
    out = run(operation="solve", expression="x^2 - 5x + 6 = 0").output
    assert "x = 2" in out and "x = 3" in out and "NOT" not in out and "checked" in out
    two = run(operation="solve", expression="x + y = 10; x - y = 2", variable="x, y").output
    assert "x = 6" in two and "y = 4" in two


def test_equal_proves_or_refutes_with_a_point():
    if not HAVE:
        return
    assert run(operation="equal", expression="(a+b)^2", other="a^2 + 2ab + b^2").output.startswith("TRUE")
    false = run(operation="equal", expression="(a+b)^2", other="a^2 + b^2").output
    assert false.startswith("FALSE") and "at a=" in false


def test_calculus_and_evaluation():
    if not HAVE:
        return
    assert "cos(x)" in run(operation="derivative", expression="sin(x)").output
    integ = run(operation="integral", expression="2x").output
    assert "x**2" in integ and "checked" in integ
    assert run(operation="integral", expression="x", point="0, 2").output.endswith("= 2")
    assert run(operation="limit", expression="sin(x)/x", point="0").output.endswith("= 1")
    assert "sqrt(2)" in run(operation="evaluate", expression="sqrt(8)/2").output
    assert run(operation="evaluate", expression="2^10").output.endswith("= 1024")
    f = run(operation="factor", expression="x^2 - 5x + 6").output
    assert "(x - 2)" in f and "(x - 3)" in f and "checked" in f


def test_two_variables_need_a_name():
    if not HAVE:
        return
    r = run(operation="derivative", expression="x*y")
    assert r.error and "name the variable" in r.error


def test_a_named_variable_keeps_its_letters():
    if not HAVE:
        return
    out = run(operation="solve", expression="rate * 4 = 10", variable="rate").output
    assert "rate = 5/2" in out
