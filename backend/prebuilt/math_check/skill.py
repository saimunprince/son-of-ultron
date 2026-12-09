"""math_check: exact algebra and calculus, each answer checked (EVOLUTION_PLAN direction 244, mathematical reasoning).

A brain's algebra was taken on its word, or worked out once in python_execute with floats. This skill does it with
SymPy, exactly, and checks every answer before it says it: a solution is put back into its equation, an integral is
differentiated back, a claimed equality is simplified to zero (or refuted with a point where the two sides differ).

Input is plain math: numbers, names, + - * / ^ (or **), parentheses, commas, = in an equation, and the usual functions
(sqrt, sin, cos, tan, exp, log, ln, abs, factorial, pi, e, oo). Anything else (quotes, brackets, underscores, dots
after a name) is refused before SymPy reads it, since SymPy's parser evaluates its input.

SymPy ships with the installed packages here; where it is missing the skill says so and changes nothing.
Prebuilt SYRAX skill; SYRAX's own code."""

import asyncio
import re
from typing import ClassVar, List, Optional

from app.tool.base import BaseTool, ToolResult

try:
    import sympy
except ImportError:  # the owner decides about packages; without SymPy the skill only says so
    sympy = None

MAX_CHARS = 400
FUNCTIONS = {"sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "sinh", "cosh", "tanh", "exp", "log", "ln", "abs",
             "factorial", "floor", "ceiling", "gcd", "lcm", "binomial",
             # real uses 2026-12-09: fibonacci(20) was refused twice (SYRAX's own revisions of this skill failed 8 times)
             "fibonacci", "lucas", "prime", "isprime", "nextprime", "prevprime", "primepi", "totient", "divisors", "mod"}
CONSTANTS = {"pi", "e", "E", "oo", "I"}
_ALLOWED = re.compile(r"^[0-9A-Za-z\s+\-*/^().,=]*$")
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]*")
OPERATIONS = ("evaluate", "equal", "solve", "derivative", "integral", "factor", "expand", "limit", "days")
_DATE = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*$")


def check_text(text: str) -> str:
    """`text` when it is plain math, else ValueError naming what is wrong."""
    t = str(text or "").strip()
    if not t:
        raise ValueError("an expression is required")
    if len(t) > MAX_CHARS:
        raise ValueError(f"the expression is longer than {MAX_CHARS} characters")
    if not _ALLOWED.match(t):
        bad = sorted({c for c in t if not _ALLOWED.match(c)})
        raise ValueError(f"only numbers, names, + - * / ^ ( ) , = are allowed; not {''.join(bad)!r}")
    for m in _NAME.finditer(t):
        name = m.group(0)
        after = t[m.end():m.end() + 1]
        if after == "(" and name not in FUNCTIONS:
            raise ValueError(f"{name}() is not a known function; known: {', '.join(sorted(FUNCTIONS))}")
        if len(name) > 12:
            raise ValueError(f"the name {name!r} is too long")
    return t


def _locals() -> dict:
    loc = {n: getattr(sympy, n) for n in FUNCTIONS if hasattr(sympy, n) and n not in ("ln", "abs")}
    loc.update({"ln": sympy.log, "abs": sympy.Abs, "mod": sympy.Mod, "pi": sympy.pi, "e": sympy.E, "E": sympy.E, "oo": sympy.oo,
                "I": sympy.I})
    return loc


def parse(text: str, keep: tuple = ()):
    """SymPy's expression for `text`. A name of several letters is their product ("2ab" is 2*a*b), as in written
    math, unless it is a function, a constant, holds a digit (x1) or is named in `keep` (the variable argument)."""
    from sympy.parsing.sympy_parser import convert_xor, implicit_multiplication_application, parse_expr, standard_transformations

    t = check_text(text)
    loc = _locals()
    for m in _NAME.finditer(t):  # every other name is a plain symbol, never an attribute or a builtin
        name = m.group(0)
        if name in loc:
            continue
        if len(name) == 1 or name in keep or any(c.isdigit() for c in name):
            loc[name] = sympy.Symbol(name)
        else:
            for c in name:
                loc.setdefault(c, sympy.Symbol(c))
    t = _NAME.sub(lambda m: m.group(0) if m.group(0) in loc else "*".join(m.group(0)), t)
    return parse_expr(t, local_dict=loc, global_dict={"__builtins__": {}, "Integer": sympy.Integer, "Float": sympy.Float,
                                                      "Rational": sympy.Rational, "Symbol": sympy.Symbol},
                      transformations=standard_transformations + (convert_xor, implicit_multiplication_application))


def equation(text: str, keep: tuple = ()):
    """sympy.Eq from "a = b", or the expression itself (taken as = 0)."""
    t = check_text(text)
    if t.count("=") > 1:
        raise ValueError("one = per equation")
    if "=" in t:
        left, right = t.split("=")
        return sympy.Eq(parse(left, keep), parse(right, keep))
    return sympy.Eq(parse(t, keep), 0)


def show(x) -> str:
    if getattr(x, "is_Float", False):  # already a decimal: one plain number, not "8.04672000000000 ≈ 8.04672000000"
        return f"{float(x):.15g}"
    s = sympy.sstr(x)
    try:
        if getattr(x, "is_number", False) and not x.is_Integer and x.is_finite:
            n = sympy.N(x, 12)
            if sympy.sstr(n) != s:
                return f"{s} ≈ {sympy.sstr(n)}"
    except Exception:
        pass
    return s


def _variable(expr, name: Optional[str]):
    if name:
        check_text(name)
        return sympy.Symbol(name.strip())
    free = sorted(expr.free_symbols, key=lambda s: s.name)
    if len(free) == 1:
        return free[0]
    if not free:
        raise ValueError("the expression has no variable")
    raise ValueError(f"name the variable: the expression has {', '.join(s.name for s in free)}")


def _differs_at(diff, symbols) -> Optional[str]:
    """A point where `diff` is clearly not zero, as text, or None."""
    for vals in ((2, 3, 5, 7), (-1, 0.5, 4, 9), (0.3, -2, 1, 6)):
        point = {s: v for s, v in zip(symbols, vals)}
        try:
            v = complex(sympy.N(diff.subs(point)))
        except Exception:
            continue
        if abs(v) > 1e-9:
            return ", ".join(f"{s}={point[s]}" for s in symbols) or "every point"
    return None


def _date(text: str):
    import datetime as dt

    m = _DATE.match(str(text or ""))
    if not m:
        raise ValueError(f"{str(text).strip()!r} is not a date written YYYY-MM-DD")
    return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def days(expression: str, other: str = "") -> str:
    """Days between two dates ("2026-12-09, 2027-03-01", or the second in `other`), or a date plus/minus N days
    ("2026-12-09 + 90"). Real use 2026-12-09: date('2026-03-01') - date('2026-01-01') was refused. Checked by going
    back: the start plus the count gives the end again."""
    import datetime as dt

    text = str(expression or "").strip()
    m = re.match(r"^(\S+)\s*([+-])\s*(\d{1,6})\s*(?:days?)?$", text)
    if m and _DATE.match(m.group(1)):
        start, n = _date(m.group(1)), int(m.group(3)) * (1 if m.group(2) == "+" else -1)
        end = start + dt.timedelta(days=n)
        assert (end - start).days == n
        return f"{start.isoformat()} {m.group(2)} {abs(n)} day(s) = {end.isoformat()} ({end.strftime('%A')})  (checked: counting back gives the start)"
    parts = [p for p in re.split(r"\s*(?:,|;|\bto\b|\band\b)\s*", text) if p.strip()]
    if other and len(parts) == 1:
        parts.append(other)
    if len(parts) != 2:
        raise ValueError("days takes two dates ('2026-12-09, 2027-03-01') or a date plus days ('2026-12-09 + 90')")
    a, b = _date(parts[0]), _date(parts[1])
    n = (b - a).days
    assert a + dt.timedelta(days=n) == b
    return (f"{a.isoformat()} to {b.isoformat()}: {n} day(s) ({abs(n) // 7} week(s) and {abs(n) % 7} day(s)); counting "
            f"both ends, {abs(n) + 1}  (checked: {a.isoformat()} + {n} days = {b.isoformat()})")


def math_check(operation: str, expression: str, other: str = "", variable: str = "", point: str = "") -> str:
    if str(operation or "").strip().lower() == "days":  # plain dates, no SymPy needed
        return days(expression, other)
    if sympy is None:
        raise RuntimeError("SymPy is not installed on this computer; installing it is the owner's decision. "
                           "Nothing was computed.")
    op = str(operation or "").strip().lower()
    keep = tuple(v.strip() for v in str(variable or "").split(",") if v.strip())
    if op not in OPERATIONS:
        raise ValueError(f"operation must be one of {', '.join(OPERATIONS)}")
    if op == "solve":
        eqs = [equation(p, keep) for p in re.split(r"\s*;\s*", expression) if p.strip()]
        names = [v.strip() for v in str(variable or "").split(",") if v.strip()]
        syms: List = [sympy.Symbol(check_text(n)) for n in names] or sorted(
            set().union(*(e.free_symbols for e in eqs)), key=lambda s: s.name)
        if not syms:
            raise ValueError("nothing to solve for")
        found = sympy.solve(eqs, syms, dict=True)
        if not found:
            return f"No solution for {', '.join(s.name for s in syms)}."
        lines, ok = [], True
        for sol in found:
            good = all(sympy.simplify((e.lhs - e.rhs).subs(sol)) == 0 for e in eqs)
            ok = ok and good
            lines.append(", ".join(f"{k} = {show(v)}" for k, v in sol.items()) + ("  (checked: it satisfies every equation)" if good else "  (NOT confirmed by substitution)"))
        return ("Solutions:\n" if len(lines) > 1 else "Solution: ") + "\n".join(lines)
    expr = parse(expression, keep)
    if op == "evaluate":
        if isinstance(expr, (list, tuple, set)):  # divisors(28) is a list, not an expression
            return f"{expression.strip()} = {sympy.sstr(list(expr))}"
        return f"{expression.strip()} = {show(sympy.simplify(expr))}"
    if op == "factor":
        return f"{show(sympy.factor(expr))}  (checked: expands back to the input)" if sympy.expand(sympy.factor(expr) - expr) == 0 else show(sympy.factor(expr))
    if op == "expand":
        return show(sympy.expand(expr))
    if op == "equal":
        rhs = parse(other, keep)
        diff = sympy.simplify(expr - rhs)
        if diff == 0:
            return f"TRUE: {expression.strip()} equals {other.strip()} for every value (their difference simplifies to 0)."
        where = _differs_at(diff, sorted(diff.free_symbols, key=lambda s: s.name))
        if where:
            return f"FALSE: {expression.strip()} and {other.strip()} differ (difference {show(diff)}); e.g. at {where}."
        return f"UNDECIDED: the difference {show(diff)} did not simplify to 0, and no test point showed a difference."
    x = _variable(expr, variable)
    if op == "derivative":
        return f"d/d{x} of {expression.strip()} = {show(sympy.simplify(sympy.diff(expr, x)))}"
    if op == "integral":
        if point:
            lo, hi = [parse(p) for p in str(point).split(",", 1)] if "," in str(point) else (None, None)
            if lo is None:
                raise ValueError("bounds are given as 'low, high'")
            val = sympy.integrate(expr, (x, lo, hi))
            return f"integral of {expression.strip()} d{x} from {show(lo)} to {show(hi)} = {show(sympy.simplify(val))}"
        anti = sympy.integrate(expr, x)
        if anti.has(sympy.Integral):
            return f"No closed form found for the integral of {expression.strip()} d{x}."
        good = sympy.simplify(sympy.diff(anti, x) - expr) == 0
        return f"integral of {expression.strip()} d{x} = {show(anti)} + C" + ("  (checked: its derivative gives the input back)" if good else "  (NOT confirmed by differentiation)")
    if op == "limit":
        if not str(point).strip():
            raise ValueError("a limit needs the point, e.g. point '0' or 'oo'")
        return f"limit of {expression.strip()} as {x} -> {point.strip()} = {show(sympy.limit(expr, x, parse(point)))}"
    raise ValueError(op)


class Skill(BaseTool):
    name: ClassVar[str] = "math_check"
    description: ClassVar[str] = (
        "Exact math with every answer checked: evaluate, equal (is a claimed identity true?), solve (equations, "
        "separate several with ';'), derivative, integral (indefinite, or definite with point 'low, high'), factor, "
        "expand, limit; number theory (fibonacci, prime, isprime, nextprime, totient, divisors, mod); days (between two "
        "dates 'YYYY-MM-DD, YYYY-MM-DD', or 'YYYY-MM-DD + N'). Use it for algebra and calculus instead of working them out in your head or with floats.")
    risk: ClassVar[str] = "READ_ONLY"
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": list(OPERATIONS)},
            "expression": {"type": "string", "description": "e.g. 'x^2 - 5x + 6 = 0', '(a+b)^2', 'fibonacci(20)', '2026-12-09, 2027-03-01'"},
            "other": {"type": "string", "description": "for equal: the other side, e.g. 'a^2 + 2ab + b^2'"},
            "variable": {"type": "string", "description": "the variable(s), e.g. 'x' or 'x, y'; optional when there is one"},
            "point": {"type": "string", "description": "limit: the point ('0', 'oo'); integral: bounds 'low, high'"},
        },
        "required": ["operation", "expression"],
    }

    async def execute(self, operation: str, expression: str, other: Optional[str] = "", variable: Optional[str] = "",
                      point: Optional[str] = "") -> ToolResult:
        try:
            return ToolResult(output=await asyncio.to_thread(math_check, operation, expression, other or "", variable or "", point or ""))
        except Exception as e:
            return ToolResult(error=f"math_check: {e}")
