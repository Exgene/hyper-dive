"""Programs written by a model: useful ones work, and none gets out."""
import threading
import time

import pytest

from hyperdive.script import Finished, Item, Script, ScriptError, Stopped


class Spot(Item):
    fields = frozenset({"x"})
    x, secret = 5, "hidden"


def run(source: str, seconds: float = 2.0, stop: threading.Event | None = None) -> str:
    def result(text: object) -> None:
        raise Finished(str(text))
    return Script(source, {"result": result, "spot": Spot()}, seconds, stop).run()


def test_a_program_like_the_ones_models_write():
    assert run("""
seen = set()
best = {"level": 0}
def grow(n, by=1):
    global total
    total += by
    return [i * i for i in range(n) if i % 2]
total = 0
n = 1 if isinstance(best, dict) and not isinstance(best, (list, str)) else 0
for word in "b a b c a".split():
    if word in seen:
        best["level"] += 1
        continue
    seen.add(word)
while True:
    a, b = grow(6), sorted(["10", "9"], key=lambda t: int(t))
    if total >= 3: break
try:
    [][1]
except IndexError:
    total += 9 + n
result(f"{best['level']} {a} {b[0]} {total} {spot.x} {1.236:.2f} {'yes' if 'a' in seen and not b == [] else 'no'}")
""") == "2 [1, 9, 25] 9 13 5 1.24 yes"


@pytest.mark.parametrize("source", [
    "9 ** 9 ** 9", "x = 10.0 ** 64\nx ** 64", "'a' ** 2",
    "import os", "from os import system", "__import__('os')", "open('/etc/passwd')", "eval('1')", "().__class__", "spot.secret", "spot.__class__",
    "result.__globals__", "(lambda: 0).__code__", "'{0.__class__}'.format(1)", "'%s' % 1", "f'{1:>999999}'", "[].__init__", "len.__self__",
    "x = 'a' * 10**9", "2 ** 999999", "a = [0] * 90000\nwhile True: a.extend(a)", "a = 'x' * 90000\na = a.replace('x', 'y' * 5000)", "range(10**9)",
    "def f(): return f()\nf()", "class A: pass", "x = 3\nwhile True: x = x * x", "raise ValueError", "with spot: pass", "del spot", "str.mro()", "getattr(spot, 'secret')", "getattr(result, '__globals__')", "spot.x = 4"])
def test_nothing_gets_out(source: str):
    with pytest.raises(ScriptError):
        run(source)


def test_it_can_always_be_stopped():
    for endless in ("while True: pass", "while True:\n  try:\n    while True: pass\n  except: pass", "[0 for a in range(99999) for b in range(99999) if 0]"):
        began = time.monotonic()
        with pytest.raises(Stopped):
            run(endless, 0.2)
        assert time.monotonic() - began < 1
    stop = threading.Event()
    threading.Timer(0.1, stop.set).start()
    with pytest.raises(Stopped):
        run("while True: pass", 30, stop)


def test_it_tells_why_a_loop_ended_at_once():
    script = Script("""
def over():
    return "average" in page.lower()
page = "Remaining 30\\nYour average time will be shown"
while True:
    if over():
        break
""", {}, 2.0)
    script.run()
    assert list(script.exits.values()) == ["the loop in line 5 ended in round 1 at line 7, after “average” was found in “your average time will be shown”"]


@pytest.mark.parametrize("source, answer", [
    ("d, left = [0, 0, 0], [1, 2]\nd[left.pop()] += 5\nresult(str(d) + str(left))", "[0, 0, 5][1]"),
    ("def start():\n    global x\n    x = 3\nstart()\nresult(x)", "3"),
    ("x = 1\ndef a():\n    x = 2\n    def b():\n        global x\n        x = 5\n    b()\n    return x\nresult(str(a()) + str(x))", "25"),
    ("def a():\n    n = 1\n    def b():\n        nonlocal n\n        n += 1\n    b()\n    return n\nresult(a())", "2"),
    ("try:\n    [1][5]\nexcept IndexError as e:\n    result('it said ' + e)", "it said list index out of range"),
    ("result(str(float('3.5') + 1) + str(bool([])) + str(isinstance(2.5, float)))", "4.5FalseTrue"),
])
def test_it_means_what_python_means(source, answer):
    assert run(source) == answer


def test_waiting_for_the_user_is_not_its_own_time():
    script = Script("ask()\nresult('ended')", {"ask": lambda: (time.sleep(0.3), script.extend(0.3)) and None,
                                              "result": lambda text: (_ for _ in ()).throw(Finished(text))}, 0.2)
    assert script.run() == "ended"
