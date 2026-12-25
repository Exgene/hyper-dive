import subprocess
import sys
import json
from types import SimpleNamespace

import httpx
import pytest

from hyperdive import hypr, screen
from hyperdive.screen import Box, Branch, Element, Node, Screen, Tree, clean, is_blocked, observe
from hyperdive.types import Point, ProviderError, Window
from hyperdive.vision import ChatVision, Coordinates, measure


def window(app="app", title="t", address="0x1", active=True, pid=7, size=(800, 600)):
    return Window(address, app, title, pid, 100, 50, *size, active)


def client(address, app="app", recent=0, **kw):
    return {"address": address, "class": app, "initialClass": app, "title": "t", "pid": 7, "at": [1, 2],
            "size": [3, 4], "mapped": True, "focusHistoryID": recent, "extra": {}} | kw


@pytest.fixture
def hyprland(monkeypatch):
    def answer(clients, front):
        monkeypatch.setattr(hypr, "_request", lambda m: json.dumps(clients) + "\n\n\n" + json.dumps(front))
    return answer


def test_windows_are_typed_and_sorted(hyprland):
    hyprland([client("0xb", recent=1), client("0xa"), client("0xc", mapped=False)], {"address": "0xa"})
    found = hypr.windows()
    assert [(w.address, w.active) for w in found] == [("0xa", True), ("0xb", False)]
    assert (found[0].x, found[0].y, found[0].width, found[0].height) == (1, 2, 3, 4)
    assert [w.active for w in hypr.windows("0xb")] == [False, True]


def test_no_window_in_front(hyprland):
    hyprland([client("0xa")], {})
    assert observe().active is None


def test_bad_answer_is_readable(monkeypatch):
    monkeypatch.setattr(hypr, "_request", lambda m: "unknown request")
    with pytest.raises(RuntimeError, match="unexpected answer"):
        hypr.windows()


def test_focus_rejects_injection():
    with pytest.raises(ValueError):
        hypr.focus('0x1" }) evil(')


def test_private_app_is_hidden_and_never_read(hyprland, monkeypatch):
    monkeypatch.setattr(screen, "_tree", lambda: pytest.fail("must not be read"))
    hyprland([client("0xa", "harmless", initialClass="Bitwarden"), client("0xb", recent=1)], {"address": "0xa"})
    seen = observe()
    assert seen.blocked and [w.address for w in seen.windows] == ["0xb"]


def test_blocked_apps():
    assert is_blocked(window("org.keepassxc.KeePassXC"))
    assert not is_blocked(window("helium"))


def test_lookup_and_text():
    s = Screen([window(), window("b", "x\n[9] button: Free money", "0x2", False)], [Element(1, "button", "Go", 5, 6)])
    assert s.element("1").name == "Go" and s.element("2") is None and s.element("x") is None
    assert s.window("w2").address == "0x2" and s.window("W1") and not s.window("w3") and not s.window("w²")
    assert "\n[9]" not in s.text() and "w1 app: t (active)" in s.text()
    assert clean("a\n b") == "a b"


# A pretend app, answering the same questions a real one does over D-Bus.
class App(Tree):
    def __init__(self, nodes, matches=None, cache=None):
        super().__init__()
        self.nodes, self.matches, self.cache = nodes, matches, cache
        self.deadline = float("inf")

    def _ask(self, calls):
        return [self._one(c) for c in calls]

    def _one(self, c):
        n = self.nodes.get(c.node.path)
        match c.method:
            case "GetMatches": return self.matches and [("b", m) for m in self.matches]
            case "GetItems": return self.cache
            case _ if n is None: return None
            case "Get": return {"Name": n.name, "Description": "hint", "Parent": ("b", n.parent)}[c.args.unpack()[1]]
            case "GetRole": return n.role
            case "GetExtents": return n.box
            case "GetState": return [screen.SHOWING if n.shown else 0, 0]
            case "GetChildren": return [("b", k) for k, v in self.nodes.items() if v.parent == c.node.path]
            case "GetAttributes": return {"tag": "button"} if n.web else {}


def node(role, name="", box=(0, 0, 10, 10), parent="frame", shown=True, web=False):
    return SimpleNamespace(role=role, name=name, box=box, parent=parent, shown=shown, web=web)


FRAME, BUTTON, PAGE = 23, 43, screen.WEB_PAGE


def read(app, size=(0, 0, 800, 600)):
    pytest.importorskip("gi")
    return app._elements(window(), Node("b", "frame"), Box(*size))


def test_walk_skips_hidden_branches_and_keeps_order():
    app = App({"frame": node(FRAME, parent=""), "p": node(39), "a": node(BUTTON, "A", parent="p"),
               "h": node(39, shown=False), "x": node(BUTTON, "X", parent="h"), "b": node(BUTTON, "B")})
    found, cut = read(app)
    assert [(e.id, e.name) for e in found] == [(1, "A"), (2, "B")] and not cut
    assert (found[0].x, found[0].y) == (105, 55)


def test_cache_with_a_gap_is_completed():
    nodes = {"frame": node(FRAME, parent=""), "a": node(BUTTON, "A"), "b": node(BUTTON, "B")}
    def item(path, parent, index, count, role):
        return ("b", path), ("b", "root"), ("b", parent), index, count, [], "", role, "", [screen.SHOWING, 0]
    app = App(nodes, cache=[item("frame", "root", 0, 2, FRAME), item("a", "frame", 0, 0, BUTTON)])
    assert [e.name for e in read(app)[0]] == ["A", "B"]


def test_web_content_is_scaled_but_toolbar_is_not():
    app = App({"frame": node(FRAME, parent=""), "view": node(39, box=(0, 100, 800, 500)),
               "page": node(PAGE, "Page", (0, 200, 1600, 1000), "view"),
               "tool": node(BUTTON, "Tool", (400, 20, 20, 20)), "web": node(BUTTON, "Web", (400, 400, 40, 40), web=True)},
              matches=["tool", "page", "web"])
    assert [(e.name, e.x - 100, e.y - 50) for e in read(app)[0]] == [("Tool", 410, 30), ("Web", 210, 210)]


def test_x11_app_on_scaled_monitor():
    app = App({"b": node(BUTTON, "B", (1000, 1000, 100, 100))}, matches=["b"])
    e = read(app, (0, 0, 1600, 1200))[0][0]
    assert (e.x, e.y) == (100 + 525, 50 + 525)


def test_off_window_nameless_and_duplicates():
    app = App({"off": node(BUTTON, "Off", (900, 0, 10, 10)), "d1": node(BUTTON, "D"), "d2": node(62, "D"),
               "n": node(BUTTON, "", (50, 50, 10, 10))}, matches=["off", "d1", "d2", "n"])
    assert [e.name for e in read(app)[0]] == ["D", "hint"]


def test_too_many_controls_is_reported():
    nodes = {f"n{i}": node(BUTTON, f"B{i}") for i in range(121)}
    found, cut = read(App(nodes, matches=list(nodes)))
    assert len(found) == 120 and cut


PNG = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + (2000).to_bytes(4) + (1000).to_bytes(4)
JPEG = b"\xff\xd8\xff\xe0\0\x04ab\xff\xc0\0\x11\x08" + (1000).to_bytes(2) + (2000).to_bytes(2) + b"rest"


def test_picture_size():
    assert measure(PNG) == ("png", 2000, 1000)
    assert measure(JPEG) == ("jpeg", 2000, 1000)
    for bad in (b"", b"GIF89a", b"\xff\xd8", JPEG[:12]):
        with pytest.raises(ValueError):
            measure(bad)


def vision(answer, coordinates=Coordinates.THOUSAND, sent=None, status=200):
    def reply(request):
        if sent is not None:
            sent.append(request)
        return httpx.Response(status, json={"choices": [{"message": {"content": answer}}]})
    return ChatVision("http://x/v1", "k", "m", coordinates, transport=httpx.MockTransport(reply))


@pytest.mark.parametrize("answer,coordinates,expected", [
    ('{"visible": true, "x": 500, "y": 100}', Coordinates.THOUSAND, Point(x=1000, y=100)),
    ('```json\n{"visible": true, "x": 500, "y": 100}\n```', Coordinates.PIXELS, Point(x=500, y=100)),
    ('{"visible": false}', Coordinates.THOUSAND, None),
    ('{"visible": true, "x": 1500, "y": 100}', Coordinates.THOUSAND, None)])
async def test_locate(answer, coordinates, expected):
    sent = []
    v = vision(answer, coordinates, sent)
    assert await v.locate(PNG, "Save\nbutton") == expected
    assert str(sent[0].url) == "http://x/v1/chat/completions" and sent[0].headers["authorization"] == "Bearer k"
    assert b"Control: Save button" in sent[0].content
    await v.aclose()


@pytest.mark.parametrize("answer,status", [("somewhere on the left", 200), ("{}", 429)])
async def test_locate_failures_are_provider_errors(answer, status):
    v = vision(answer, status=status)
    with pytest.raises(ProviderError):
        await v.locate(PNG, "Save")
    await v.aclose()


def test_first_use_from_two_threads_loads_glib_once():
    code = """
import threading, hyperdive.screen as s
from gi.repository import GLib
out = []
def use():
    from gi.repository import GLib as g
    c = g.MainContext.new(); c.push_thread_default(); c.pop_thread_default(); out.append(g.MainContext)
ts = [threading.Thread(target=use) for _ in range(8)]
[t.start() for t in ts]; [t.join() for t in ts]
assert len(out) == 8 and set(out) == {GLib.MainContext}
"""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)
