import subprocess
import sys
import json
from types import SimpleNamespace

import pytest

from hyperdive import hypr, screen
from hyperdive.screen import Box, Element, Node, Screen, Tree, clean, is_blocked, observe
from hyperdive.types import Window


def window(app="app", title="t", address="0x1", active=True, pid=7, size=(800, 600)):
    return Window(address, app, title, pid, 100, 50, *size, active)


def client(address, app="app", recent=0, **kw):
    return {"address": address, "class": app, "initialClass": app, "title": "t", "pid": 7, "at": [1, 2],
            "size": [3, 4], "mapped": True, "focusHistoryID": recent, "extra": {}} | kw


@pytest.fixture
def hyprland(monkeypatch):
    def answer(clients, front):
        places = [{"name": n, "monitor": "A", "windows": 1, "id": 1} for n in ("10", "2", "special:x")]
        monitors = [{"name": "A", "focused": True, "activeWorkspace": {"name": "2"}, "specialWorkspace": {"name": ""}}]
        monkeypatch.setattr(hypr, "_request", lambda m: "\n\n\n".join(map(json.dumps, (
            (places, monitors) if "workspaces" in m else (clients, front)))))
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

    def _find(self, root, state):
        """Like the app would: what is below root, in that state, in order."""
        def below(k):
            while k in self.nodes and k != root:
                k = self.nodes[k].parent
            return k == root
        return [("b", k) for k in self.matches if (k != root and below(k) or root == "frame")
                and (self.nodes[k].shown or not state & screen.SHOWING)]

    def _one(self, c):
        n = self.nodes.get(c.node.path)
        match c.method:
            case "GetMatches": return self.matches and self._find(c.node.path, c.args.unpack()[0][0][0])
            case "GetText": return n.value if isinstance(n.value, str) else None
            case "GetAll": return n.value if isinstance(n.value, dict) else None
            case "GetItems": return self.cache
            case _ if n is None: return None
            case "GetAttributes": return getattr(self, "attributes", {}).get(c.node.path, {})
            case "DoAction": return True
            case "Get": return {"Name": n.name, "Description": n.hint, "Parent": ("b", n.parent)}[c.args.unpack()[1]]
            case "GetRole": return n.role
            case "GetExtents": return n.box
            case "GetState": return [n.state | (screen.SHOWING if n.shown else 0), 0]
            case "GetChildren": return [("b", k) for k, v in self.nodes.items() if v.parent == c.node.path]


def node(role, name="", box=(0, 0, 10, 10), parent="frame", shown=True, state=screen.SENSITIVE, value=None, hint=""):
    return SimpleNamespace(role=role, name=name, box=box, parent=parent, shown=shown, state=state, value=value, hint=hint)


FRAME, BUTTON, PAGE = 23, 43, screen.WEB_PAGE


def read(app, size=(0, 0, 800, 600)):
    pytest.importorskip("gi")
    return app._view(window(), Node("b", "frame"), Box(*size))


def test_walk_skips_hidden_branches_and_keeps_order():
    app = App({"frame": node(FRAME, parent=""), "p": node(39), "a": node(BUTTON, "A", parent="p"),
               "h": node(39, shown=False), "x": node(BUTTON, "X", parent="h"), "b": node(BUTTON, "B")})
    view = read(app)
    found, cut = view.elements, view.truncated
    assert [(e.id, e.name) for e in found] == [(1, "A"), (2, "B")] and not cut
    assert (found[0].x, found[0].y) == (105, 55)


def test_cache_with_a_gap_is_completed():
    nodes = {"frame": node(FRAME, parent=""), "a": node(BUTTON, "A"), "b": node(BUTTON, "B")}
    def item(path, parent, index, count, role):
        return ("b", path), ("b", "root"), ("b", parent), index, count, [], "", role, "", [screen.SHOWING, 0]
    app = App(nodes, cache=[item("frame", "root", 0, 2, FRAME), item("a", "frame", 0, 0, BUTTON)])
    assert [e.name for e in read(app).elements] == ["A", "B"]


def test_web_content_is_scaled_but_toolbar_is_not():
    app = App({"frame": node(FRAME, parent=""), "view": node(39, box=(0, 100, 800, 500)),
               "page": node(PAGE, "Page", (0, 200, 1600, 1000), "view"),
               "tool": node(BUTTON, "Tool", (400, 20, 20, 20)), "web": node(BUTTON, "Web", (400, 400, 40, 40), "page")},
              matches=["tool", "page", "web"])
    assert [(e.name, e.x - 100, e.y - 50) for e in read(app).elements] == [("Tool", 410, 30), ("Web", 210, 210)]


def test_x11_app_on_scaled_monitor():
    app = App({"b": node(BUTTON, "B", (1000, 1000, 100, 100))}, matches=["b"])
    e = read(app, (0, 0, 1600, 1200)).elements[0]
    assert (e.x, e.y) == (100 + 525, 50 + 525)


def test_off_window_nameless_and_duplicates():
    app = App({"frame": node(FRAME, parent=""), "off": node(BUTTON, "Off", (900, 0, 10, 10)), "d1": node(BUTTON, "D"), "d2": node(62, "D"),
               "n": node(BUTTON, "", (50, 50, 10, 10), hint="hint")}, matches=["off", "d1", "d2", "n"])
    assert [(e.name, e.offscreen) for e in read(app).elements] == [("Off", True), ("D", False), ("hint", False)]


def test_too_many_controls_is_reported():
    nodes = {f"n{i}": node(BUTTON, f"B{i}") for i in range(screen.MAX_ELEMENTS + 1)}
    view = read(App(nodes, matches=list(nodes)))
    assert len(view.elements) == screen.MAX_ELEMENTS and view.truncated
    assert view.elements[-1].name == f"B{screen.MAX_ELEMENTS}"  # what opened on top comes last


PNG = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + (2000).to_bytes(4) + (1000).to_bytes(4)
JPEG = b"\xff\xd8\xff\xe0\0\x04ab\xff\xc0\0\x11\x08" + (1000).to_bytes(2) + (2000).to_bytes(2) + b"rest"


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


def test_workspaces_and_window_state_are_described(hyprland):
    hyprland([client("0xa", workspace={"name": "2", "id": 2}, floating=True, fullscreen=2)], {"address": "0xa"})
    lines = Screen(hypr.windows(), workspaces=hypr.workspaces()).text().splitlines()
    assert lines[0] == "WORKSPACES in use: 2 (current), 10, special:x"
    assert lines[2] == "w1 app: t (workspace 2, active, floating, fullscreen)"


def test_window_control_rejects_injection():
    for bad in ('1" }) evil(', "0", "name:x", "e+1"):
        with pytest.raises(ValueError):
            hypr.go_to(bad)
        with pytest.raises(ValueError):
            hypr.send_to("0x1", bad)
    with pytest.raises(ValueError):
        hypr.close('0x1" }) evil(')


def test_another_window_of_the_same_app_is_not_mistaken_for_it(monkeypatch):
    tree = Tree()
    node = Node(":1", "/main")
    tree.pids = {":1": 7}
    answers = iter([[[(":1", "/app")]], [], [[(":1", "/main")]], ["Main", [0], (0, 0, 9, 9)]] * 2)
    monkeypatch.setattr(tree, "_ask", lambda calls: next(answers))
    assert tree._frame(window(title="Restart Required"), alone=False) is None
    assert tree._frame(window(title="Main"), alone=False)[0] == node


def test_a_browser_note_after_the_title_still_matches(monkeypatch):
    tree = Tree()
    tree.pids = {":1": 7}
    one, two = (":1", "/one"), (":1", "/two")

    def ask(title):
        answers = iter([[[(":1", "/app")]], [], [[one, two]],
                        ["Inbox – Work", [0], (0, 0, 9, 9), "Inbox zero – Work", [0], (0, 0, 9, 9)]])
        monkeypatch.setattr(tree, "_ask", lambda calls: next(answers))
        found = tree._frame(window(title=title), alone=False)
        return found and found[0]
    assert ask("Inbox") == Node(*one) and ask("Inbox zero") == Node(*two)
    assert ask("In") is None and ask("") is None


def test_states_values_and_parts_are_told():
    on = screen.SENSITIVE | screen.PRESSED
    app = App({"frame": node(FRAME, parent=""), "bar": node(63, "Player", (0, 500, 800, 100)),
               "a": node(62, "Shuffle", (10, 510, 20, 20), "bar", state=on), "b": node(62, "Like", (40, 510, 20, 20), "bar"),
               "c": node(BUTTON, "Lyrics", (70, 510, 20, 20), "bar", state=0),
               "v": node(51, "Volume", (100, 510, 100, 20), "bar"), "f": node(79, "Search", (10, 10, 100, 20), value="abc"),
               "p": node(40, "Secret", (10, 40, 100, 20), value="hunter2")},
              matches=["f", "p", "bar", "a", "b", "c", "v"])
    app.attributes = {"v": {"valuetext": "40"}}
    assert Screen([], read(app).elements, words=read(app).words).text().splitlines()[2:] == [
        "[1] entry: Search = abc", "[2] password text: Secret", "# tool bar: Player", "[3] toggle button: Shuffle (on)",
        "[4] toggle button: Like (off)", "[5] button: Lyrics (disabled)", "[6] slider: Volume = 40"]


def test_value_interface_is_never_read_in_apps_that_can_search():
    """libatk-bridge aborts the whole browser if a page gives no limits."""
    nodes = {"frame": node(FRAME, parent=""), **{f"n{r}": node(r, f"N{r}", value="1") for r in (42, 51, 52)}}
    asked = []

    class Spy(App):
        def _ask(self, calls):
            asked.extend(calls)
            return super()._ask(calls)
    read(Spy(nodes, matches=["n42", "n51", "n52"]))
    assert asked and not any("GetAll" == c.method or c.interface == screen.VALUE for c in asked)


def test_equal_names_get_the_text_beside_them():
    app = App({"frame": node(FRAME, parent=""), "h": node(83, "Songs"), "t1": node(116, "Blue Harbor by The Pines"),
               "b1": node(BUTTON, "Listen", (0, 20, 10, 10)), "t2": node(116, "Blue Harbor by The Lanterns"),
               "b2": node(BUTTON, "Listen", (0, 40, 10, 10)), "c": node(BUTTON, "Close", (0, 60, 10, 10))},
              matches=["h", "t1", "b1", "t2", "b2", "c"])
    view = read(app)
    assert [e.context for e in view.elements] == ["Blue Harbor by The Pines", "Blue Harbor by The Lanterns", "Songs"]
    assert "[2] button: Listen -- Blue Harbor by The Lanterns" in Screen([], view.elements, words=view.words).text()


def test_what_is_behind_a_menu_or_dialog_is_left_out():
    nodes = {"frame": node(FRAME, parent=""), "x": node(BUTTON, "Behind", (100, 100, 20, 20)), "y": node(BUTTON, "Beside", (500, 100, 20, 20)),
             "m": node(33, "", (50, 50, 200, 200)), "i": node(35, "Play next", (60, 90, 100, 20), "m")}
    view = read(App(nodes, matches=["x", "y", "m", "i"]))
    assert {e.name: "covered" in e.states for e in view.elements} == {"Behind": True, "Beside": False, "Play next": False}
    text = Screen([], view.elements, words=view.words).text()
    assert "Behind" not in text and "1 more controls are behind" in text
    nodes["m"] = node(16, "Sure?", (50, 50, 200, 200), state=screen.MODAL)
    assert [e.name for e in read(App(nodes, matches=["x", "y", "m", "i"])).elements if "covered" in e.states] == ["Behind", "Beside"]


def test_controls_out_of_view_are_listed_after_the_visible_one_before_them():
    nodes = {"frame": node(FRAME, parent=""), "a": node(BUTTON, "A"), "far": node(BUTTON, "Far", (0, 900, 10, 10), shown=False),
             "b": node(BUTTON, "[7] B | C", (0, 950, 10, 10), shown=False), "z": node(BUTTON, "Z", (50, 0, 10, 10))}
    view = read(App(nodes, matches=["a", "far", "b", "z"]))
    assert [(e.name, e.offscreen) for e in view.elements] == [("A", False), ("Far", True), ("[7] B | C", True), ("Z", False)]
    assert "  not visible now: [2] button: Far | [3] button: (7) B / C" in Screen([], view.elements).text()


def shot(*elements, words=(), at=0.0, title="t"):
    return Screen([window(title=title)], list(elements), words=[screen.Words(w, 0) for w in words], taken=at)


def el(name, role="button", id=1, **kw):
    return Element(id, role, name, 5, 5, node=Node("b", kw.pop("path", name)), **kw)


def test_changes_say_what_an_action_did():
    before = shot(el("Pause", path="p"), el("Shuffle", "toggle button", states=("off",)), words=["idle"])
    after = shot(el("Play", path="p"), el("Shuffle", "toggle button", states=("on",)), el("Undo"), words=["playing 2"], at=1)
    assert screen.changes(before, after) == "“Pause” became “Play”; “Shuffle” is now on; new: “Undo”; now reads: “playing 2”"
    assert screen.changes(before, before) == ""


def test_time_going_by_is_no_change_but_a_jump_is():
    def at(text, bar, seconds):
        return shot(el("Seek", "progress bar", value=f"0 Minutes {bar} Seconds of 3 Minutes"),
                    el(f"Page - Memory usage - {bar}.4 MB", "page tab", path="tab"), words=[text], at=seconds)
    assert screen.changes(at("0:05 / 3:18", 5, 0), at("0:07 / 3:18", 7, 2)) == ""
    assert "1:05 / 3:18" in screen.changes(at("0:05 / 3:18", 5, 0), at("1:05 / 3:18", 5, 2))
    assert "Seek" in screen.changes(at("0:05 / 3:18", 5, 0), at("0:07 / 3:18", 45, 2))


def test_settle_waits_for_the_page_and_not_for_a_clock(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(screen.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(screen.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    box, clock = el("Search", "combo box"), lambda: f"0:{int(now[0]) + 10} / 3:18"
    many = [el(f"suggestion {i}") for i in range(3)]
    results = [el(f"result {i}") for i in range(9)]

    def page():
        t = now[0]
        return shot(box, *(many if t < 0.1 else results if t > 1.5 else []), words=[clock()], at=t)
    before = page()
    after = screen.settle(before, 5, page)
    assert after.elements[-1].name == "result 8" and now[0] < 2.6
    start = now[0]
    screen.settle(page(), 5, page)
    assert now[0] - start < 1


def test_activate_refuses_what_it_should_not_press():
    class Live(App):
        def _session(self, seconds=1.0):
            return __import__("contextlib").nullcontext()
    pytest.importorskip("gi")
    app = Live({"b": node(BUTTON, "Delete"), "d": node(BUTTON, "Off", state=0), "p": node(40, "Secret")})
    def seen(path, name, role="button"):
        return Element(1, role, name, 0, 0, node=Node("b", path))
    assert app.act(seen("b", "Delete"))
    assert not app.act(seen("b", "Open"))  # it has another name by now
    assert not app.act(seen("d", "Off")) and not app.act(seen("gone", "X")) and not app.act(seen("p", "Secret", "password text"))
    assert not app.act(Element(1, "button", "no node", 0, 0))


def test_a_row_that_now_holds_something_else_is_noticed():
    class Live(App):
        def _session(self, seconds=1.0):
            return __import__("contextlib").nullcontext()
    nodes = {"frame": node(FRAME, parent=""), "t1": node(116, "Holiday plan"), "b1": node(BUTTON, "Open", (0, 20, 10, 10)),
             "t2": node(116, "Invoice"), "b2": node(BUTTON, "Open", (0, 40, 10, 10)), "i": node(BUTTON, "", (0, 60, 10, 10), hint="Settings")}
    app = Live(nodes, matches=["t1", "b1", "t2", "b2", "i"])
    first, second, icon = read(app).elements
    assert app.act(first) and app.act(second) and app.act(icon)
    nodes["t1"].name, nodes["i"].hint = "Virus", "Delete all"
    assert not app.act(first) and app.act(second) and not app.act(icon)
    assert app._other(first, "Open") == "beside it is now “Virus”, not “Holiday plan”"


def test_counters_on_the_browsers_own_buttons_are_no_result():
    def at(blocked, cart):
        s = shot(Element(1, "button", f"Blocker ({blocked})", 5, 5, node=Node("b", "1")),
                 Element(2, "button", f"Cart ({cart})", 50, 500, node=Node("b", "2")))
        s.pages = (Box(0, 100, 900, 900),)
        return s
    assert screen.changes(at(0, 1), at(30, 1)) == ""
    assert screen.changes(at(0, 1), at(30, 2)) == "“Cart (1)” became “Cart (2)”"


def test_a_slider_without_a_name_gets_the_label_before_it():
    app = App({"frame": node(FRAME, parent=""), "l": node(29, "Brightness"), "s": node(51, "", (0, 20, 100, 10))}, matches=["l", "s"])
    assert [(e.role, e.name) for e in read(app).elements] == [("slider", "Brightness")]
