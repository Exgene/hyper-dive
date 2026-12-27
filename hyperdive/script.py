"""Runs small programs that a model wrote, without ever handing them to Python.

It walks the syntax tree itself and knows only what is listed here: numbers, text, lists, loops,
functions, and the abilities it is given. There are no imports, no files, no access to objects of
ours, and every loop can be stopped from outside.
"""
from __future__ import annotations

import ast
import operator
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Never

LARGE = 100_000   # characters or entries in one value
DEEP = 60         # calls inside calls
BITS = 256        # of a whole number

METHODS: dict[type, frozenset[str]] = {
    list: frozenset("append extend insert pop remove index count sort reverse clear copy".split()),
    str: frozenset("split strip lstrip rstrip lower upper replace startswith endswith join find count isdigit isalpha isalnum isspace splitlines".split()),
    dict: frozenset("get keys values items pop setdefault update clear copy".split()),
    set: frozenset("add discard remove union intersection difference update clear copy issubset pop".split()),
    tuple: frozenset({"index", "count"})}

BINARY: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.BitAnd: operator.and_, ast.BitOr: operator.or_}


def _power(a: Any, b: Any) -> int | float:
    """Checked before it is worked out: a large power would keep the computer busy and could not be stopped."""
    if not all(isinstance(x, (int, float)) for x in (a, b)) or abs(b) > 64 or isinstance(a, int) and a.bit_length() * abs(b) > BITS or a < 0 and b != int(b):
        raise ScriptError("that power is not available here")
    try:
        return a ** b
    except (OverflowError, ZeroDivisionError):
        raise ScriptError("that power is not available here") from None


BINARY[ast.Pow] = _power
COMPARE: dict[type[ast.cmpop], Callable[[Any, Any], bool]] = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
    ast.Is: operator.is_, ast.IsNot: operator.is_not, ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}


class ScriptError(Exception):
    """Something the program did wrong, in words for whoever wrote it."""


class Stopped(BaseException):
    """Its time is over, or the user stopped it. Programs cannot catch this."""


class Finished(BaseException):
    """The program called result()."""

    def __init__(self, text: str) -> None:
        self.text = text


class _Break(Exception): pass
class _Continue(Exception): pass


class _Return(Exception):
    def __init__(self, value: Any) -> None:
        self.value = value


@dataclass
class _Scope:
    names: dict[str, Any]
    outer: _Scope | None = None
    shared: dict[str, _Scope] = field(default_factory=dict)  # declared global or nonlocal, and whose they are

    def holding(self, name: str) -> _Scope | None:
        scope: _Scope | None = self.shared.get(name, self)
        while scope and name not in scope.names:
            scope = scope.outer
        return scope


class Item:
    """What programs may read the fields of: subclasses name them in `fields`."""
    fields: frozenset[str] = frozenset()


class Script:
    def __init__(self, source: str, abilities: Mapping[str, Callable[..., Any] | int | float | str], seconds: float,
                 stop: threading.Event | None = None) -> None:
        self.stop, self.seconds = stop or threading.Event(), seconds
        self.end = float("inf")
        self.line = self.depth = 0
        self.found = ""  # the last words that were looked for and found in a longer text, in this round of a loop
        self.exits: dict[int, str] = {}  # how the loop in this line ended last, the latest at the end
        self.top = _Scope({**self._basics(), **abilities})
        try:
            self.tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
            raise ScriptError(f"line {getattr(e, 'lineno', 0)}: {e}") from None

    def run(self) -> str:
        """What result() was given, or "" if the program simply ended."""
        self.end = time.monotonic() + self.seconds
        try:
            self._block(self.tree.body, self.top)
        except Finished as e:
            return e.text
        except (_Break, _Continue, _Return):
            pass
        except ScriptError as e:
            raise ScriptError(str(e) if str(e).startswith("line ") else f"line {self.line}: {e}") from None
        except (ArithmeticError, LookupError, TypeError, ValueError, AttributeError, RecursionError, MemoryError) as e:
            raise ScriptError(f"line {self.line}: {type(e).__name__}: {str(e)[:200]}") from None
        return ""

    def extend(self, seconds: float) -> None:
        """It was not its fault that it had to wait."""
        self.end += seconds

    def check(self) -> None:
        if self.stop.is_set() or time.monotonic() > self.end:
            raise Stopped

    # what every program has

    def _basics(self) -> dict[str, Callable[..., Any]]:
        def listed(make: Callable[[Iterable[Any]], Any]) -> Callable[..., Any]:
            return lambda *a: self._sized(make(*(self._each(x) for x in a)))

        def rounds(*a: int) -> list[int]:
            if len(r := range(*a)) > LARGE:
                raise ScriptError("range is too long; use while")
            return list(r)

        def ordered(values: Iterable[Any], key: Callable[..., Any] | None = None, reverse: bool = False) -> list[Any]:
            return sorted(self._each(values), key=key, reverse=reverse)

        def whole(value: Any = 0) -> int:
            if isinstance(value, str) and len(value) > 80:
                raise ScriptError("the number is too long")
            return self._sized(int(value))
        return {"len": len, "range": rounds, "min": min, "max": max, "abs": abs, "round": round, "sum": sum, "any": any, "all": all,
                "int": whole, "float": lambda v=0.0: float(v), "str": lambda v="": self._sized(str(v)), "bool": lambda v=False: bool(v), "sorted": ordered,
                "list": listed(list), "set": listed(set), "tuple": listed(tuple), "dict": listed(dict),
                "reversed": lambda v: list(v)[::-1], "enumerate": lambda v, start=0: list(enumerate(v, start)),
                "zip": lambda *v: list(zip(*v)), "getattr": self._read, "isinstance": self._is,
                "map": lambda f, *v: [f(*x) for x in zip(*map(self._each, v))], "filter": lambda f, v: [x for x in self._each(v) if (f(x) if f else x)],
                "ord": ord, "chr": chr, "divmod": divmod}

    def _read(self, value: Any, name: str, *otherwise: Any) -> Any:
        try:
            return self._field(value, name)
        except ScriptError:
            if otherwise:
                return otherwise[0]
            raise

    def _is(self, value: Any, kinds: Any) -> bool:
        """Programs know types only as the functions that make them."""
        known = {name: kind for name, kind in (("int", int), ("float", float), ("str", str), ("bool", bool), ("list", list), ("dict", dict),
                                               ("set", set), ("tuple", tuple))}
        wanted = kinds if isinstance(kinds, tuple) else (kinds,)
        return any(type(value) is kind for name, kind in known.items() if any(k is self.top.names.get(name) for k in wanted))

    @staticmethod
    def _sized(value: Any) -> Any:
        if isinstance(value, (str, list, dict, set, tuple)) and len(value) > LARGE:
            raise ScriptError("a value became too large")
        if isinstance(value, int) and value.bit_length() > BITS:
            raise ScriptError("a number became too large")
        return value

    @staticmethod
    def _each(values: Any) -> Any:
        if not isinstance(values, (str, list, dict, set, tuple, type({}.keys()), type({}.values()), type({}.items()))):
            raise ScriptError(f"cannot go through a {type(values).__name__}")
        return values

    def _no(self, node: ast.AST) -> Never:
        raise ScriptError(f"{type(node).__name__} is not available here")

    # statements

    def _block(self, body: list[ast.stmt], scope: _Scope) -> None:
        for s in body:
            self._statement(s, scope)

    def _statement(self, s: ast.stmt, scope: _Scope) -> None:
        self.check()
        self.line = s.lineno
        match s:
            case ast.Expr(): self._value(s.value, scope)
            case ast.Assign():
                value = self._value(s.value, scope)
                for target in s.targets:
                    self._assign(target, value, scope)
            case ast.AnnAssign():
                if s.value:
                    self._assign(s.target, self._value(s.value, scope), scope)
            case ast.AugAssign():
                if isinstance(s.target, ast.Subscript):  # what is in it may do something, so only once
                    holder, at = self._value(s.target.value, scope), self._value(s.target.slice, scope)
                    self._put(holder, at, self._binary(s.op, holder[at], self._value(s.value, scope)))
                else:
                    self._assign(s.target, self._binary(s.op, self._value(s.target, scope), self._value(s.value, scope)), scope)
            case ast.If(): self._block(s.body if self._value(s.test, scope) else s.orelse, scope)
            case ast.While():
                rounds, self.found = 0, ""
                while self._value(s.test, scope):
                    rounds += 1
                    if not self._round(s.body, scope):
                        return self._left(s, rounds, f"at line {self.line}")
                self._left(s, rounds, "as its condition no longer held")
                self._block(s.orelse, scope)
            case ast.For():
                for rounds, value in enumerate(list(self._each(self._value(s.iter, scope))), 1):
                    self._assign(s.target, value, scope)
                    if not self._round(s.body, scope):
                        return self._left(s, rounds, f"at line {self.line}")
                self._block(s.orelse, scope)
            case ast.FunctionDef() if not s.decorator_list: scope.names[s.name] = self._function(s.args, s.body, scope)
            case ast.Return(): raise _Return(self._value(s.value, scope) if s.value else None)
            case ast.Global(): scope.shared |= dict.fromkeys(s.names, self.top)
            case ast.Nonlocal():
                for name in s.names:
                    if not scope.outer or not (holder := scope.outer.holding(name)):
                        raise ScriptError(f"there is no {name}")
                    scope.shared[name] = holder
            case ast.Break(): raise _Break
            case ast.Continue(): raise _Continue
            case ast.Pass(): pass
            case ast.Try() if not s.finalbody:
                try:
                    self._block(s.body, scope)
                except (ScriptError, ArithmeticError, LookupError, TypeError, ValueError, AttributeError) as e:
                    if s.handlers:
                        if s.handlers[0].name:
                            self._assign(ast.Name(s.handlers[0].name), str(e), scope)
                        self._block(s.handlers[0].body, scope)
                else:
                    self._block(s.orelse, scope)
            case ast.Import() | ast.ImportFrom(): raise ScriptError("there are no imports; everything available is already there")
            case _: self._no(s)

    def _left(self, loop: ast.While | ast.For, rounds: int, how: str) -> None:
        """Whoever wrote it cannot see why a loop ended too early, such as on words that were there all along."""
        self.exits.pop(loop.lineno, None)
        self.exits[loop.lineno] = f"the loop in line {loop.lineno} ended in round {rounds} {how}" + (f", after {self.found}" if self.found else "")

    def _round(self, body: list[ast.stmt], scope: _Scope) -> bool:
        """One round of a loop. False ends the loop."""
        self.check()
        self.found = ""
        try:
            self._block(body, scope)
        except _Break:
            return False
        except _Continue:
            pass
        return True

    def _assign(self, target: ast.expr, value: Any, scope: _Scope) -> None:
        match target:
            case ast.Name():
                scope.shared.get(target.id, scope).names[target.id] = value
            case ast.Tuple() | ast.List():
                values = list(self._each(value))
                if len(values) != len(target.elts):
                    raise ScriptError(f"{len(target.elts)} names for {len(values)} values")
                for part, one in zip(target.elts, values):
                    self._assign(part, one, scope)
            case ast.Subscript():
                self._put(self._value(target.value, scope), self._value(target.slice, scope), value)
            case _: self._no(target)

    def _put(self, holder: Any, at: Any, value: Any) -> None:
        if not isinstance(holder, (list, dict)):
            raise ScriptError("only lists and dicts can be changed")
        holder[at] = value
        self._sized(holder)

    def _function(self, args: ast.arguments, body: list[ast.stmt] | ast.expr, scope: _Scope) -> Callable[..., Any]:
        if args.vararg or args.kwarg or args.kwonlyargs or args.posonlyargs:
            raise ScriptError("functions take plain arguments only")
        names = [a.arg for a in args.args]
        otherwise = dict(zip(names[len(names) - len(args.defaults):], [self._value(d, scope) for d in args.defaults]))

        def call(*given: Any, **named: Any) -> Any:
            self.check()
            if len(given) > len(names) or set(named) - set(names):
                raise ScriptError("wrong arguments")
            inside = {**otherwise, **dict(zip(names, given)), **named}
            if missing := [n for n in names if n not in inside]:
                raise ScriptError(f"{missing[0]} is missing")
            if self.depth >= DEEP:
                raise ScriptError("calls go too deep")
            self.depth += 1
            try:
                if isinstance(body, ast.expr):
                    return self._value(body, _Scope(inside, scope))
                self._block(body, _Scope(inside, scope))
            except _Return as r:
                return r.value
            finally:
                self.depth -= 1
            return None
        return call

    # values

    def _value(self, e: ast.expr, scope: _Scope) -> Any:
        match e:
            case ast.Constant() if e.value is None or isinstance(e.value, (int, float, str, bool)): return self._sized(e.value)
            case ast.Name():
                if not (holder := scope.holding(e.id)):
                    raise ScriptError(f"there is no {e.id}")
                return holder.names[e.id]
            case ast.List(): return [self._value(x, scope) for x in e.elts]
            case ast.Tuple(): return tuple(self._value(x, scope) for x in e.elts)
            case ast.Set(): return {self._value(x, scope) for x in e.elts}
            case ast.Dict(): return {self._value(k, scope) if k else self._no(e): self._value(v, scope) for k, v in zip(e.keys, e.values)}
            case ast.BinOp(): return self._binary(e.op, self._value(e.left, scope), self._value(e.right, scope))
            case ast.UnaryOp():
                value = self._value(e.operand, scope)
                match e.op:
                    case ast.Not(): return not value
                    case ast.USub(): return -value
                    case ast.UAdd(): return +value
                self._no(e)
            case ast.BoolOp():
                stops = isinstance(e.op, ast.Or)
                value = None
                for part in e.values:
                    value = self._value(part, scope)
                    if bool(value) == stops:
                        break
                return value
            case ast.Compare():
                left = self._value(e.left, scope)
                for op, other in zip(e.ops, e.comparators):
                    right = self._value(other, scope)
                    if not COMPARE[type(op)](left, right):
                        return False
                    if isinstance(op, ast.In) and isinstance(right, str) and isinstance(left, str) and 0 < len(left) < len(right):
                        self.found = f"“{left[:40]}” was found in “{next((x for x in right.splitlines() if left in x), right)[:120]}”"
                    left = right
                return True
            case ast.IfExp(): return self._value(e.body if self._value(e.test, scope) else e.orelse, scope)
            case ast.Lambda(): return self._function(e.args, e.body, scope)
            case ast.Subscript(): return self._value(e.value, scope)[self._value(e.slice, scope)]
            case ast.Slice(): return slice(*(self._value(p, scope) if p else None for p in (e.lower, e.upper, e.step)))
            case ast.Attribute(): return self._field(self._value(e.value, scope), e.attr)
            case ast.ListComp() | ast.GeneratorExp(): return self._gathered(e.generators, lambda s: self._value(e.elt, s), scope)
            case ast.SetComp(): return set(self._gathered(e.generators, lambda s: self._value(e.elt, s), scope))
            case ast.DictComp():
                return dict(self._gathered(e.generators, lambda s: (self._value(e.key, s), self._value(e.value, s)), scope))
            case ast.JoinedStr(): return self._sized("".join(self._part(p, scope) for p in e.values))
            case ast.Call(): return self._call(e, scope)
        self._no(e)

    def _binary(self, op: ast.operator, a: Any, b: Any) -> Any:
        self.check()
        if type(op) not in BINARY:
            self._no(op)
        if isinstance(op, ast.Mult) and any(isinstance(x, (str, list, tuple)) for x in (a, b)):
            many, times = (a, b) if isinstance(b, int) else (b, a)
            if not isinstance(times, int) or len(many) * times > LARGE:
                raise ScriptError("a value became too large")
        if isinstance(op, ast.Mod) and isinstance(a, str):
            raise ScriptError("use f-strings to build text")
        return self._sized(BINARY[type(op)](a, b))

    def _part(self, p: ast.expr, scope: _Scope) -> str:
        if isinstance(p, ast.Constant):
            return str(p.value)
        if not isinstance(p, ast.FormattedValue):
            self._no(p)
        value = self._value(p.value, scope)
        shape = "".join(self._part(s, scope) for s in p.format_spec.values) if isinstance(p.format_spec, ast.JoinedStr) else ""
        if shape and (len(shape) > 5 or not isinstance(value, (int, float, str))):
            raise ScriptError("that format is not available")
        if sum(c.isdigit() for c in shape) > 2:
            raise ScriptError("that format is not available")
        return format(value, shape) if shape else str(value)

    def _gathered(self, loops: list[ast.comprehension], make: Callable[[_Scope], Any], scope: _Scope) -> list[Any]:
        found: list[Any] = []

        def level(n: int, inner: _Scope) -> None:
            if n == len(loops):
                found.append(make(inner))
                self._sized(found)
                return
            for value in list(self._each(self._value(loops[n].iter, inner))):
                self.check()
                self._assign(loops[n].target, value, inner)
                if all(self._value(c, inner) for c in loops[n].ifs):
                    level(n + 1, inner)
        level(0, _Scope({}, scope))
        return found

    def _field(self, value: Any, name: str) -> Any:
        if isinstance(value, Item) and name in value.fields:
            return getattr(value, name)
        if type(value) in METHODS and name in METHODS[type(value)]:
            return getattr(value, name)
        raise ScriptError(f"{type(value).__name__} has no {name}")

    def _call(self, e: ast.Call, scope: _Scope) -> Any:
        self.check()
        call = self._value(e.func, scope)
        if not callable(call) or isinstance(call, type):
            raise ScriptError("that is not a function")
        given: list[Any] = []
        for a in e.args:
            if isinstance(a, ast.Starred):
                given += self._each(self._value(a.value, scope))
            else:
                given.append(self._value(a, scope))
        if any(k.arg is None for k in e.keywords):
            raise ScriptError("** is not available")
        name = e.func.attr if isinstance(e.func, ast.Attribute) else ""
        if name == "replace" and len(given) > 1 and len(str(given[1])) > 1000 or name == "join" and given and len(given[0]) > LARGE:
            raise ScriptError("a value became too large")
        self.line = e.lineno
        result = self._sized(call(*given, **{k.arg: self._value(k.value, scope) for k in e.keywords if k.arg}))
        if name in {"extend", "append", "insert", "update", "add"}:
            self._sized(call.__self__)
        return result
