from dataclasses import replace
from pathlib import Path

import pytest

from hyperdive import apps, web
from hyperdive.apps import App
from hyperdive.hypr import Client
from hyperdive.screen import Node
from hyperdive.web import NotAllowed, Page, Tab, address

HELIUM = App("helium", "Helium", ("/apps/helium.AppImage",), links=True)
CHROME = App("google-chrome", "Google Chrome", ("/opt/chrome",), links=True)
EDITOR = App("editor", "Editor", ("/usr/bin/editor",))


@pytest.mark.parametrize("text, full", [
    ("example.com", "https://example.com"), (" example.com/a?b=c#d ", "https://example.com/a?b=c#d"),
    ("https://example.com/", "https://example.com/"), ("HTTP://example.com", "HTTP://example.com"),
    ("music.youtube.com", "https://music.youtube.com"), ("भारत.भारत", "https://भारत.भारत"),
    ("localhost:8080/x", "http://localhost:8080/x"), ("127.0.0.1:9", "http://127.0.0.1:9"), ("http://[::1]:80/", "http://[::1]:80/"),
    ("example.com:8443", "http://example.com:8443"),
])
def test_reads_addresses(text, full):
    assert address(text) == full


@pytest.mark.parametrize("text", [
    "monsoon in kerala", "hello", "3.5", "what is example.com", "me@example.com", "ಮೈಸೂರು ಹವಾಮಾನ", "note: buy milk", "define:monsoon",
    "site:example.com news", "javascript: what is it", "-x.com", "a..b", "10:30", "https:example.com", "c++", "example.com:notaport",
])
def test_anything_else_is_searched(text):
    assert address(text) is None


@pytest.mark.parametrize("text", [
    "javascript:alert(1)", "JavaScript:alert(1)", "data:text/html,x", "file:///etc/passwd", "ftp://example.com", "chrome://settings",
    "about:blank", "view-source:https://a.in", "https://bank.com@evil.in/", "https://a.in\\@evil.in", "", " ",
    "https://a.in/\u202egnp.exe", "exam\u200bple.com",
])
def test_refuses_what_is_not_a_plain_web_address(text):
    with pytest.raises(NotAllowed):
        address(text)


def client(address, app, title="", active=False, workspace="1"):
    return Client(address, app, title, 7, 0, 0, 100, 100, active, workspace)


class Browser:
    """A compositor with browsers that react to being started."""

    def __init__(self, windows, react=None, code=None):
        self.list, self.react, self.returncode, self.started = windows, react, code, []
        self.shown = {w.address: Page(w, w.title, "https://old.in/", Node("b", w.address)) for w in windows}

    def show(self, window, address, title="New", node="new"):
        self.list = [window, *(w for w in self.list if w.address != window.address)]
        self.shown[window.address] = Page(window, title, address, Node("b", node) if node else None)

    def start(self, command):
        self.started.append(command)
        if self.react:
            self.react(self)
        return self

    def poll(self):
        return self.returncode

    def focus(self, address):
        self.list = [replace(w, active=w.address == address) for w in self.list]


@pytest.fixture
def desktop(monkeypatch):
    def use(*args, **kw):
        d = Browser(*args, **kw)
        owner = {"helium": HELIUM, "google-chrome": CHROME}
        monkeypatch.setattr(web.hypr, "windows", lambda: d.list)
        monkeypatch.setattr(web.hypr, "focus", d.focus)
        monkeypatch.setattr(web, "browser_of", lambda w: owner.get(w.app))
        monkeypatch.setattr(web, "pages", lambda windows, app=None: [d.shown[w.address] for w in windows if owner.get(w.app) in (app, None)])
        monkeypatch.setattr(web.apps, "default_for", lambda kind: HELIUM)
        monkeypatch.setattr(web.apps, "start", d.start)
        monkeypatch.setattr(App, "program", property(lambda a: Path(a.command[0])))
        monkeypatch.setattr(web.apps, "is_chromium", lambda p: True)
        for name in ("COLD_SECONDS", "ARRIVE_SECONDS", "BLIND_SECONDS"):
            monkeypatch.setattr(web, name, .2 if name != "BLIND_SECONDS" else .1)
        return d
    return use


def test_opens_in_the_default_browser_and_goes_there(desktop):
    away = client("0x2", "helium", "Old", workspace="10")
    d = desktop([client("0x1", "editor", active=True), away], lambda d: d.show(away, "https://example.com/"))
    page = web.go("example.com")
    assert d.started == [["/apps/helium.AppImage", "--force-renderer-accessibility", "https://example.com"]]
    assert page.window.active and page.window.workspace == "10" and page.address == "https://example.com/"


def test_prefers_the_browser_in_front(desktop):
    front = client("0x1", "google-chrome", active=True)
    d = desktop([front, client("0x2", "helium")], lambda d: d.show(front, "https://g.in/?q=x"))
    web.go("monsoon in kerala")
    assert d.started[0][0] == "/opt/chrome" and d.started[0][-1] == "? monsoon in kerala"


def test_a_search_can_never_become_a_flag(desktop):
    d = desktop([], lambda d: d.show(client("0x1", "helium"), "https://g.in/"))
    web.go("--load-extension=/tmp/x")
    assert d.started[0][-1] == "? --load-extension=/tmp/x"


def test_a_browser_that_takes_no_searches_says_so(desktop, monkeypatch):
    desktop([])
    monkeypatch.setattr(web.apps, "is_chromium", lambda p: False)
    with pytest.raises(RuntimeError, match="takes no searches"):
        web.go("monsoon in kerala")


def test_an_unreachable_page_is_a_failure(desktop):
    w = client("0x1", "helium")
    desktop([w], lambda d: d.show(w, "chrome-error://chromewebdata/", "nosuch.in"))
    with pytest.raises(RuntimeError, match="could not be reached: nosuch.in"):
        web.go("nosuch.in")


def test_no_new_page_is_a_failure(desktop):
    desktop([client("0x1", "helium", "Old")])
    with pytest.raises(RuntimeError, match="shows no new page"):
        web.go("example.com")


def test_a_browser_that_ends_with_an_error_says_so(desktop):
    desktop([], code=1)
    with pytest.raises(RuntimeError, match="ended with code 1"):
        web.go("example.com")


def test_a_browser_without_accessibility_is_judged_by_its_title(desktop):
    w = client("0x1", "helium", "Old")
    d = desktop([w], lambda d: d.show(replace(w, title="Example"), "", "Example", node=None))
    d.shown["0x1"] = Page(w, "Old")
    assert web.go("example.com").title == "Example"


def test_refused_addresses_never_reach_the_browser(desktop):
    d = desktop([client("0x1", "helium")])
    with pytest.raises(NotAllowed):
        web.go("file:///etc/passwd")
    assert not d.started


@pytest.fixture
def strip(monkeypatch):
    """Two tabs in one window, whose reader records what was pressed."""
    window = client("0x1", "helium", "One")
    state = [Tab(window, "One", True, Node("b", "/1")), Tab(window, "Two", False, Node("b", "/2"))]

    class Reader:
        works = True

        def press(self, tab, close=False):
            if self.works:
                state[:] = [t for t in state if t.node != tab.node] if close else [
                    replace(t, selected=t.node == tab.node) for t in state]
            return True

    reader = Reader()
    monkeypatch.setattr(web, "_reader", lambda: reader)
    monkeypatch.setattr(web, "tabs", lambda windows=None, only="": list(state))
    monkeypatch.setattr(web, "bring_to_front", lambda w: w)
    monkeypatch.setattr(web.hypr, "windows", lambda: [window])
    return state, reader


def test_switches_to_a_tab(strip):
    state, _ = strip
    web.switch(state[1])
    assert [t.selected for t in state] == [False, True]


def test_closes_exactly_that_tab(strip):
    state, _ = strip
    web.close(state[1])
    assert [t.title for t in state] == ["One"]


def test_says_when_a_tab_did_not_switch_or_close(strip):
    state, reader = strip
    reader.works = False
    with pytest.raises(RuntimeError, match="could not switch"):
        web.switch(state[1], seconds=.1)
    with pytest.raises(RuntimeError, match="still open"):
        web.close(state[1], seconds=.1)


def test_private_windows_are_not_read(monkeypatch):
    monkeypatch.setattr(web, "browser_of", lambda w: HELIUM)
    monkeypatch.setattr(web, "_reader", lambda: pytest.fail("must not be read"))
    assert web.tabs([client("0x1", "1Password")]) == [] == web.pages([client("0x1", "1Password")])


def test_ordinary_apps_are_not_browsers(monkeypatch):
    monkeypatch.setattr(apps, "installed", lambda hidden=False: [EDITOR, HELIUM])
    web._browser_of.cache_clear()
    assert web.browser_of(client("0x1", "editor")) is None and web.browser_of(client("0x1", "helium")) == HELIUM
    web._browser_of.cache_clear()


def test_reader_reads_tabs_and_pages(monkeypatch):
    """Against the real Tree, with only the bus replaced, so that a change there is noticed here."""
    window, frame = client("0x1", "helium", "One"), Node("b", "/frame")
    facts = {("/t1", "Name"): "One", ("/t2", "Name"): "Two", ("/in", "Name"): "Tab of the page", ("/doc", "Name"): "One",
             ("/t1", "GetState"): [web.SELECTED, 0], ("/t2", "GetState"): [0, 0], ("/in", "GetState"): [0, 0], ("/doc", "GetState"): [web.BUSY, 0],
             ("/in", "GetAttributes"): {"tag": "button"}, ("/doc", "GetAttributes"): {"URI": "https://one.in/"}}
    pressed = []

    def ask(calls):
        def one(c):
            if c.method == "GetMatches":
                role = next(32 * i + b for i, bits in enumerate(c.args.unpack()[0][4]) for b in range(32) if bits >> b & 1)
                return {web.PAGE_TAB: [("b", "/t1"), ("b", "/t2"), ("b", "/in")], web.WEB_PAGE: [("b", "/doc")],
                        web.BUTTON: [("b", "/mute"), ("b", "/close")]}[role]
            if c.method == "DoAction":
                return pressed.append(c.node.path) or True
            return facts.get((c.node.path, "Name" if c.method == "Get" else c.method))
        return [one(c) for c in calls]

    reader = web._Reader()
    monkeypatch.setattr(reader.tree, "_connect", lambda: None)
    monkeypatch.setattr(reader.tree, "_ask", ask)
    monkeypatch.setattr(reader.tree, "_frame", lambda w, alone: (frame, None))
    tabs = reader.tabs([window], [window])
    assert [(t.title, t.selected) for t in tabs] == [("One", True), ("Two", False)]
    page, = reader.pages([window], [window])
    assert (page.title, page.address, page.loading) == ("One", "https://one.in/", True)
    assert reader.press(tabs[1]) and reader.press(tabs[1], close=True) and pressed == ["/t2", "/close"]


def test_pieces_of_a_paragraph_are_joined():
    assert web._join(["Mysore", "The city ", "Mysore", " (", "Mysuru", "), in ", "Karnataka", ".", "History", " "]) == [
        "Mysore", "The city Mysore (Mysuru), in Karnataka.", "History"]


@pytest.fixture
def text(monkeypatch):
    def use(blocks):
        monkeypatch.setattr(web, "_reader", lambda: type("R", (), {"blocks": lambda self, w, alone: blocks})())
        monkeypatch.setattr(web.hypr, "windows", lambda: [])
        return client("0x1", "helium")
    return use


FILL = [f"Part {i} of the walk along the garden lake" for i in range(300)]


def test_finds_the_passage_that_answers(text):
    window = text([*FILL, "Opening hours", "On Sundays the garden opens at 9:45.", "Bring water.", *FILL])
    found = web.read(window, "when does the garden open on Sundays")
    assert "9:45" in found and len(found) < 5000
    assert web.read(window, "zebra") == ""


def test_reads_in_any_script(text):
    window = text([*FILL, "ಭಾನುವಾರ ಉದ್ಯಾನ ತೆರೆಯುವ ಸಮಯ 9:45", *FILL])
    assert "9:45" in web.read(window, "ಭಾನುವಾರ")


def test_long_text_is_cut_and_says_so(text):
    assert web.read(text(["one", "two"])) == "one\ntwo"
    whole = web.read(text(FILL * 5))
    assert len(whole) < web.WHOLE + 100 and "characters in all" in whole
    assert len(web.read(text(["x " * 5000 + "zebra " + "y " * 5000]), "zebra")) < 700


def test_a_private_window_is_never_read():
    with pytest.raises(RuntimeError, match="private"):
        web.read(client("0x1", "1Password"))
