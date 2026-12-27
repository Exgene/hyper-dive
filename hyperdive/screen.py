"""Describe the screen as numbered text, because the planner cannot see images.

observe() blocks on D-Bus (usually well under 30 ms, at most about MAX_SECONDS). It may be
called from any thread, one call runs at a time; from asyncio use asyncio.to_thread(observe).

Chromium browsers and Electron apps list nothing unless they were STARTED with
ACCESSIBILITY_ENABLED=1 and --force-renderer-accessibility. Neither can be turned on later.
"""
from __future__ import annotations

import contextlib
import functools
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, NamedTuple

from . import hypr
from .apps import ROLES as APP_ROLES
from .types import Window, Workspace

try:  # first use from two threads at once would load GLib twice, and its types would not match
    from gi.repository import Gio as _gio, GLib as _glib  # noqa: F401
except ImportError:
    pass

if TYPE_CHECKING:
    from gi.repository import Gio, GLib

# Never described to a model and never acted on.
BLOCKED_APPS = ("1password", "bitwarden", "keepass", "proton-pass", "protonpass",
                "seahorse", "gnome-keyring", "kwallet", "enpass", "dashlane")
# AT-SPI role numbers are a stable part of its protocol.
CLICKABLE = {7: "check box", 8: "check menu item", 11: "combo box", 26: "icon", 32: "list item",
             33: "menu", 35: "menu item", 37: "page tab", 40: "password text", 42: "progress bar", 43: "button",
             44: "radio button", 45: "radio menu item", 51: "slider", 52: "spin button",
             56: "table cell", 60: "terminal", 61: "text", 62: "toggle button", 79: "entry",
             88: "link", 91: "tree item", 129: "menu button", 130: "switch"}
NAMELESS_OK = {"entry", "text", "password text", "slider", "spin button", "combo box"}
NOT_PRESSED = {"password text", "terminal", "slider", "progress bar"}
FIELDS = {"entry", "text", "combo box"}
WEB_PAGE, HEADING, STATIC, PARAGRAPH = 95, 83, 116, 73
FRAME = 28  # a page within the page, as most adverts are
WORDS = {STATIC, 29, PARAGRAPH}  # 29 is a label
MENUS = {33, 41}  # menu, popup menu
DIALOG = 16
POPUPS = {*MENUS, DIALOG}  # these lie on top of the rest
LIST_BOX, TAB = 98, 37
PARTS = {WEB_PAGE: "page", 110: "part", 63: "tool bar", DIALOG: "dialog", 41: "menu", 33: "menu", LIST_BOX: "list"}
HAS_VALUE, HAS_TEXT = {42, 51, 52}, {11, 52, 61, 79}  # 11 is a combo box, 52 a spin button
ROWS = {32, 90, 91}  # list item, table row, tree item
ROLES = tuple({*CLICKABLE, *WORDS, *PARTS, *ROWS, HEADING})
# Pages are full of links, and they are hardly ever off, selected or disabled.
HAS_STATE = {*CLICKABLE, DIALOG} - {88}
ACTIVE, SHOWING, VISIBLE = 1 << 1, 1 << 25, 1 << 30
CHECKED, EXPANDABLE, EXPANDED, FOCUSED, MODAL = 1 << 4, 1 << 9, 1 << 10, 1 << 12, 1 << 16
PRESSED, SELECTED, SENSITIVE, GONE = 1 << 20, 1 << 23, 1 << 24, 1 << 6
MIXED, INVALID, HAS_MENU = 1 << 0, 1 << 4, 1 << 10  # in the second half of the state
TWO_STATES = {"check box", "check menu item", "radio button", "radio menu item", "toggle button", "switch"}
MAX_ELEMENTS, MAX_NODES, MAX_SECONDS = 160, 3000, 1.0
ELSEWHERE = -100_000  # where things go whose place on the desktop is unknown
LONG_PAGE = 0.1  # seconds to search it once; twice would take too long
MAX_UNSEEN, MAX_WORDS, MAX_ASKED = 45, 60, 500
IN_FIELD = 1000  # letters that are read of what a field holds
WHOLE_TEXT = 1000  # letters of one text that are kept for the safety check


class Node(NamedTuple):
    """An accessible object: the app's bus name and the object's path."""
    bus: str
    path: str


class Box(NamedTuple):
    x: int
    y: int
    width: int
    height: int

    @property
    def middle(self) -> tuple[float, float]:
        return self.x + self.width / 2, self.y + self.height / 2

    def holds(self, point: tuple[float, float]) -> bool:
        return self.x <= point[0] < self.x + self.width and self.y <= point[1] < self.y + self.height


class Range(NamedTuple):
    now: float
    low: float
    high: float


@dataclass(frozen=True)
class Element:
    id: int
    role: str
    name: str
    x: int
    y: int
    states: tuple[str, ...] = ()
    value: str = ""      # what a field or slider holds now
    context: str = ""    # the row, heading or part of the window it is in
    offscreen: bool = False  # not visible now: scrolled away, or only shown under the pointer
    range: Range | None = None
    box: Box | None = field(default=None, compare=False)  # on the desktop
    node: Node | None = field(default=None, compare=False, repr=False)
    beside: tuple[tuple[Node, str], ...] = field(default=(), compare=False, repr=False)  # what its context was read from
    dialog: int = field(default=0, compare=False)  # which dialog it is in; 0 is none
    whole: str = field(default="", compare=False, repr=False)  # what a field holds where `value` is cut off

    @property
    def full(self) -> str:
        return self.whole or self.value

    def at(self, value: float) -> tuple[int, int] | None:
        """Where to click on a slider or progress bar to get this value."""
        if not self.range or self.range.high <= self.range.low:
            return None
        return self.across((value - self.range.low) / (self.range.high - self.range.low))

    def across(self, part: float) -> tuple[int, int] | None:
        """A point on it, from 0 (left, or the bottom if it is upright) to 1."""
        if not self.box:
            return None
        part = min(1.0, max(0.0, part))
        if self.box.height > self.box.width:
            return self.x, round(self.box.y + (1 - part) * (self.box.height - 1))
        return round(self.box.x + part * (self.box.width - 1)), self.y


@dataclass(frozen=True)
class Words:
    """Text that is not a control. It comes after so many elements (0: before all)."""
    text: str
    after: int
    heading: bool = False
    read_from: tuple[tuple[Node, str], ...] = field(default=(), compare=False, repr=False)
    whole: str = field(default="", compare=False, repr=False)  # the same, where the text for the planner is cut short
    dialog: int = field(default=0, compare=False)  # which dialog it is in; 0 is none


class Text(NamedTuple):
    """A piece of text as it stands on the screen."""
    text: str
    box: Box


@dataclass
class Screen:
    windows: list[Window]
    elements: list[Element] = field(default_factory=list)
    blocked: bool = False
    truncated: bool = False
    workspaces: list[Workspace] = field(default_factory=list)
    spotted: list[Element] = field(default_factory=list)  # found by looking at a picture, not listed by the app
    words: list[Words] = field(default_factory=list)
    taken: float = field(default_factory=time.monotonic, compare=False)
    nodes: frozenset[Node] = field(default=frozenset(), compare=False)  # everything visible, even if not listed
    pages: tuple[Box, ...] = field(default=(), compare=False)  # where the web page is, in a browser
    texts: list[Text] = field(default_factory=list, compare=False)  # only if asked for: every text, with its place
    frames: list[Box] = field(default_factory=list, compare=False)  # the same: pages within the page

    @property
    def active(self) -> Window | None:
        return next((w for w in self.windows if w.active), None)

    def element(self, id: str) -> Element | None:
        return next((e for e in [*self.elements, *self.spotted] if str(e.id) == id.strip()), None)

    def spot(self, x: int, y: int, name: str) -> Element:
        """Remember a control seen in a picture, so it is checked and clicked like any other."""
        self.spotted.append(Element(1001 + len(self.spotted), "button", clean(name), x, y))
        return self.spotted[-1]

    def window(self, ref: str) -> Window | None:
        ref = ref.strip().lower().removeprefix("w")
        if ref.isdecimal() and 0 < int(ref) <= len(self.windows):
            return self.windows[int(ref) - 1]
        return None

    def text(self) -> str:
        lines = []
        if self.workspaces:
            several = len({w.monitor for w in self.workspaces}) > 1
            lines.append("WORKSPACES in use: " + ", ".join(
                clean(w.name, 30) + (f" on {clean(w.monitor, 30)}" if several else "")
                + (" (current)" if w.current else " (visible)" if w.visible else "") for w in self.workspaces))
        lines.append("WINDOWS")
        for i, w in enumerate(self.windows, 1):
            lines.append(f"w{i} {clean(w.app)}: {clean(w.title)}{_notes(w)}")
        lines.append("ELEMENTS in active window")
        lines += self._listed()
        if not self.elements:
            lines.append("(none readable: this app exposes no accessible controls)")
        if self.truncated:
            lines.append("(list cut short)")
        return "\n".join(lines)

    def _listed(self) -> list[str]:
        lines: list[str] = []
        words = iter([*self.words, None])
        word = next(words)
        many = Counter((e.role, e.name, e.context) for e in self.elements)
        names = Counter((e.role, e.name) for e in self.elements)
        unseen: list[str] = []
        covered = 0

        def flush() -> None:
            if unseen:
                lines.append("  not visible now: " + " | ".join(unseen))
                unseen.clear()

        for at, e in enumerate([*self.elements, None]):
            while word and (e is None or word.after <= at):
                flush()
                lines.append(f"# {word.text}" if word.heading else f'  "{word.text}"')
                word = next(words)
            if e is None:
                break
            if "covered" in e.states:
                covered += 1
            elif e.offscreen and e.box:
                unseen.append(f"[{e.id}] {e.role}: {_flat(e.name)}{_facts(e)}")
            else:
                flush()
                same = names[e.role, e.name] > 1 and many[e.role, e.name, e.context] < names[e.role, e.name]
                lines.append(f"[{e.id}] {e.role}: {e.name}{_facts(e)}"
                             + (f" -- {clean(e.context, 40)}" if same and e.context else ""))
        flush()
        if covered:
            lines.append(f"({covered} more controls are behind what is open on top)")
        return lines


def _flat(name: str) -> str:
    """Several controls share a line, so a name must not look like the next one."""
    return re.sub(r"\[(\d+)\]", r"(\1)", name.replace("|", "/"))[:60]


def _facts(e: Element) -> str:
    return (f" = {e.value}" if e.value else "") + (f" ({', '.join(e.states)})" if e.states else "")


def _notes(w: Window) -> str:
    notes = [f"workspace {clean(w.workspace, 30)}" if w.workspace else "", "active" if w.active else "",
             "floating" if w.floating else "", "fullscreen" if w.fullscreen else ""]
    return f" ({', '.join(filter(None, notes))})" if any(notes) else ""


def clean(s: str, limit: int = 80) -> str:
    """One line, bounded: on-screen text must not be able to fake our layout."""
    return " ".join((s or "").split())[:limit]


def _private(name: str) -> bool:
    return any(b in name.lower() for b in BLOCKED_APPS)


def is_blocked(window: Window) -> bool:
    return _private(window.app) or isinstance(window, hypr.Client) and _private(window.first_app)


@functools.cache
def apps() -> str:
    """Installed apps as "id (name)", so the planner never has to guess an id."""
    try:
        from gi.repository import Gio
    except ImportError:
        return "(unknown)"
    found = {a.get_id().removesuffix(".desktop"): clean(a.get_name(), 40)
             for a in Gio.AppInfo.get_all() if a.should_show() and a.get_id()}
    # Which app that is may change, so it is looked up when it is opened.
    own = [f"{role} (the user's own {role}, whichever it is)" for role in APP_ROLES]
    return "\n".join([*own, *(f"{i} ({n})" for i, n in sorted(found.items()) if not _private(i))])


def observe(active: str | None = None, brief: bool = False, places: bool = False) -> Screen:
    """Read the screen. Pass the active window if our own popup currently has the keyboard.

    brief leaves out what is not visible, which is much faster on long pages.
    places adds every text in full, with where it stands.
    """
    all_windows = hypr.windows(active)
    screen = Screen([w for w in all_windows if not is_blocked(w)], workspaces=hypr.workspaces())
    front = next((w for w in all_windows if w.active), None)
    if front and is_blocked(front):
        screen.blocked = True
    elif front:
        view = _tree().read(front, alone=sum(w.pid == front.pid for w in all_windows) == 1, brief=brief, places=places)
        screen.elements, screen.words, screen.truncated = view.elements, view.words, view.truncated
        screen.nodes, screen.pages, screen.texts = view.nodes, view.pages, view.texts
        screen.frames = view.frames
    return screen


# --- doing something without the pointer -----------------------------------------------------

def activate(element: Element) -> bool:
    """Press a control through the app itself; a text field gets the keyboard.

    Works while it is covered or scrolled away. False means nothing was done, so a real click is
    safe. True means the app accepted it: only changes() can tell whether anything came of it.
    """
    return _try(lambda tree: tree.act(element))


def set_value(element: Element, value: float) -> bool:
    """Move a slider. True only if the app then reports the new value. If not, click element.at(value)."""
    return _try(lambda tree: tree.set_value(element, value))


def verify(element: Element) -> str:
    """Just before a click: "" if this is still what was seen, else what is wrong. Takes a few ms."""
    try:
        from gi.repository import GLib
    except ImportError:
        return ""
    if not element.node:
        return ""
    front = next((w for w in hypr.windows() if w.active), None)
    if not front or is_blocked(front):
        return "another window is in front"
    try:
        return _tree().verify(element, front)
    except GLib.Error:
        return "the app does not answer"


def focus(element: Element) -> bool:
    """Give a control the keyboard, so that keys can work it (arrow keys move a slider)."""
    return _try(lambda tree: tree.focus(element))


def scroll_to(element: Element) -> bool:
    """Bring it into view. True only if it is visible then; its position is new, so look again."""
    return _try(lambda tree: tree.scroll_to(element))


def locate(text: str, bring: bool = False) -> Box | None:
    """Where this text of the page in front is on the desktop. `bring` scrolls to it first, if it is out of view."""
    found: list[Box] = []

    def look(tree: Tree) -> bool:
        if box := tree.locate(text, bring):
            found.append(box)
        return bool(found)
    return found[0] if _try(look) else None


def sizes(nodes: Sequence[Node]) -> list[Box | None]:
    """How large these are drawn, in the app's own measure. None for what is not there any more."""
    found: list[Box | None] = [None] * len(nodes)

    def look(tree: Tree) -> bool:
        with tree._session(0.3):
            for i, box in enumerate(tree._ask([_box(n) for n in nodes])):
                found[i] = Box(*box) if box else None
        return True
    _try(look)
    return found


def _try(what: Callable[[Tree], bool]) -> bool:
    try:
        from gi.repository import GLib
    except ImportError:
        return False
    try:
        return what(_tree())
    except GLib.Error:
        return False


# --- what an action did -----------------------------------------------------------------------

POLL = 0.04
# How long a screen must stay the same, by what has happened since the action.
NOTHING_YET, ONLY_GONE, SMALL_CHANGE, SLOW_PAGE, NEW_PAGE, EMPTY_PAGE = 0.7, 1.8, 0.3, 1.2, 0.45, 1.3
SIZE = re.compile(r"\b\d+(?:[.,]\d+)? ?[KMGT]i?B\b")  # memory in use, bytes loaded
CLOCK = re.compile(r"\b(?:(\d+):)?(\d{1,3}):(\d\d)\b")


def settle(before: Screen | None, timeout: float = 4.0, see: Callable[[], Screen] | None = None,
           loads: bool = False) -> Screen:
    """Wait until the screen has changed and stopped changing, but no longer than timeout.

    Apps do not say when they are done, so this judges by what changed. If things only
    disappeared (a search box closing its suggestions), the new page is probably on its way.
    Give a short timeout after an action that only closes something, and set loads after one that
    usually opens a page (a link, Enter in a search box), so that a slow server gets more time.
    """
    full, see = see or observe, see or functools.partial(observe, brief=True)
    end = time.monotonic() + timeout
    now = see()
    before = before or now
    still = time.monotonic()
    while not now.blocked:
        patience = _patience(before, now)
        if loads:  # a small change is not the page that was asked for
            patience = {NOTHING_YET: ONLY_GONE, SMALL_CHANGE: SLOW_PAGE}.get(patience, patience)
        t = time.monotonic()
        if t >= end or t - still >= patience:
            break
        time.sleep(min(POLL, max(0.0, end - t)))
        after = see()
        if _shape(after) != _shape(now):
            still = time.monotonic()
        now = after
    return full()


def _patience(before: Screen, now: Screen) -> float:
    if _address(before) != _address(now):
        return SMALL_CHANGE if now.elements else NOTHING_YET
    if _opened(now) - _opened(before):
        return SMALL_CHANGE
    old, new = set(_things(before)), set(_things(now))
    if old == new:
        # Any click moves the keyboard, also one whose result is still to come.
        return SMALL_CHANGE if changes(before, now, focus=False) else NOTHING_YET
    if len(old & new) * 2 < len(old):  # another page
        return EMPTY_PAGE if len(new) * 2 < len(old) else NEW_PAGE
    return SMALL_CHANGE if new - old else ONLY_GONE


def _opened(screen: Screen) -> set[str]:
    return {w.text for w in screen.words if w.heading and w.text.partition(":")[0] in {"dialog", "menu"}}


def _address(screen: Screen) -> str:
    return screen.active.address if screen.active else ""


def _still(text: str) -> str:
    """Text without its numbers, which count on their own in clocks and progress."""
    return re.sub(r"\d+", "0", text)


def _bare(name: str) -> str:
    """A name without a note that comes and goes, as in "Ad blocker (12)" or "Ad blocker (!)"."""
    return re.sub(r" *\((\d+|\W)\)", "", name)


def _things(screen: Screen) -> list[object]:
    return list(screen.nodes) or [(e.role, _still(e.name)) for e in screen.elements if not e.offscreen] \
        + [_still(w.text) for w in screen.words]


def _shape(screen: Screen) -> tuple[object, ...]:
    """Equal for two screens unless something other than a counting number changed."""
    return ([(w.address, _still(w.title), w.active, w.workspace) for w in screen.windows], screen.blocked, set(_things(screen)),
            [(e.x, e.y, _still(e.name), e.states, _still(e.value) if e.role in {"slider", "progress bar"} else e.value)
             for e in screen.elements if not e.offscreen],
            [_still(w.text) for w in screen.words])


def changes(before: Screen, after: Screen, focus: bool = True) -> str:
    """What is different, in a few words. Empty if nothing is, not counting time that just went by."""
    passed = max(0.0, after.taken - before.taken)
    said = _window_changes(before, after)
    if after.blocked:
        return "; ".join(said)
    if _address(before) != _address(after):
        return "; ".join(said)
    if any(e.dialog for e in before.elements) != (shown := any(e.dialog for e in after.elements)):
        said.append("a pop-up has opened" if shown else "the pop-up is closed")
    old, new = _by_key(before), _by_key(after)
    came = [e for k, e in new.items() if k not in old and e.node not in before.nodes]
    went = [e for k, e in old.items() if k not in new and e.node not in after.nodes]
    kept = [(old[k], e) for k, e in new.items() if k in old]
    # Many pages draw a whole list anew when one thing in it changes. What is there under the same name is the same.
    for name in {(e.role, e.name) for e in came if e.name}:
        mine, others = ([e for e in some if (e.role, e.name) == name] for some in (went, came))
        if len(mine) == len(others):
            kept += zip(mine, others)
        both = min(len(mine), len(others))  # if there is one more or less of them now, nobody can tell which is which
        came = [e for e in came if e not in others[:both]]
        went = [e for e in went if e not in mine[:both]]
    counted: list[str] = []
    for a, b in kept:
        if a.name != b.name and _still(_bare(a.name)) == _still(_bare(b.name)):
            # A counter on the browser's own buttons (blocked ads) is not about what was done.
            if not _ticked(a.name, b.name, passed) and (not after.pages or any(p.holds((b.x, b.y)) for p in after.pages)):
                counted.append(f"“{a.name}” became “{b.name}”")
        elif a.name != b.name:
            said.append(f"“{a.name}” became “{b.name}”")
        # "covered" is about other things, and the keyboard moving is told once, below.
        gained = [s for s in b.states if s not in {*a.states, "covered", "focused"}]
        lost = [s for s in a.states if s not in {*b.states, "covered", "focused", "off"}]
        if gained or lost:
            said.append(f"“{b.name or b.role}” is now {', '.join(gained) or 'not ' + ', '.join(lost)}")
        if a.value != b.value and not _counted(a, b, passed):
            said.append(f"“{b.name or b.role}” is now {b.value or 'empty'}")
    was, here = (next((e for e in s.elements if "focused" in e.states), None) for s in (before, after))
    if focus and here and (not was or _key(was) != _key(here)):
        said.append(f"the keyboard is in “{here.name or here.role}”")
    if opened := [w.text for w in after.words if w.heading and not w.text.startswith(("page:", "("))
                  and w.text not in {o.text for o in before.words if o.heading}]:
        said.append("new part: " + _some(opened, 4))
    if came:
        said.append("new: " + _some([e.name or e.role for e in came], 6))
    if went:
        said.append("gone: " + _some([e.name or e.role for e in went], 4))
    texts = [w.text for w in before.words if not w.heading], [w.text for w in after.words if not w.heading]
    fresh = [t for t in texts[1] if t not in texts[0]]
    stale = [t for t in texts[0] if t not in texts[1]]
    fresh = [t for t in fresh if not any(_ticked(s, t, passed) for s in stale)]
    if fresh:
        said.append("now reads: " + _some(fresh, 4))
    elif stale and not came and not went and len(texts[1]) < len(texts[0]):
        said.append("no longer reads: " + _some(stale, 3))
    return "; ".join(said + counted)[:600]


def _window_changes(before: Screen, after: Screen) -> list[str]:
    old, new = {w.address: w for w in before.windows}, {w.address: w for w in after.windows}
    said = [f"window opened: {clean(w.app, 40)} “{clean(w.title, 50)}”" for a, w in new.items() if a not in old]
    said += [f"window closed: {clean(w.app, 40)} “{clean(w.title, 50)}”" for a, w in old.items() if a not in new]
    for a, w in new.items():
        was = old.get(a)
        if was and _still(was.title) != _still(w.title):
            said.append(f"title of {clean(w.app, 40)} is now “{clean(w.title, 60)}”, before it was “{clean(was.title, 60)}”")
        if was and was.workspace != w.workspace:
            said.append(f"{clean(w.app, 40)} moved to workspace {clean(w.workspace, 30)}")
        if was and (was.floating, was.fullscreen) != (w.floating, w.fullscreen):
            said.append(f"{clean(w.app, 40)} is now " + ("fullscreen" if w.fullscreen else "floating" if w.floating else "no longer fullscreen" if was.fullscreen else "tiled"))
    if _address(before) != _address(after) or before.blocked != after.blocked:
        front = after.active
        said.append(f"in front: {clean(front.app, 40)} “{clean(front.title, 50)}”" if front else
                    "a private app is in front" if after.blocked else "no window is in front")
    places = [next((w.name for w in s.workspaces if w.current), "") for s in (before, after)]
    if places[0] != places[1]:
        said.append(f"on workspace {clean(places[1], 30)}")
    return said


def _key(e: Element) -> object:
    return e.node or (e.role, e.name)


def _by_key(screen: Screen) -> dict[object, Element]:
    return {_key(e): e for e in screen.elements if not e.offscreen}


def _some(names: list[str], most: int) -> str:
    names = list(dict.fromkeys(names))
    more = f" and {len(names) - most} more" if len(names) > most else ""
    return ", ".join(f"“{clean(n, 60)}”" for n in names[:most]) + more


def _ticked(a: str, b: str, passed: float) -> bool:
    """The same text, except that a clock in it moved on by itself."""
    a, b = SIZE.sub("", a), SIZE.sub("", b)
    if a == b:
        return True
    if CLOCK.sub("", a) != CLOCK.sub("", b):
        return False
    one, two = ([int(h or 0) * 3600 + int(m) * 60 + int(s) for h, m, s in CLOCK.findall(t)] for t in (a, b))
    return bool(one) and len(one) == len(two) and all(abs(y - x) <= passed * 2 + 2 for x, y in zip(one, two))


def _counted(a: Element, b: Element, passed: float) -> bool:
    if not a.range or not b.range:
        # "0 Minutes 4 Seconds of 3 Minutes": the same words, and the numbers only crept on.
        old, new = ([int(n) for n in re.findall(r"\d+", v)] for v in (a.value, b.value))
        if _still(a.value) == _still(b.value) and (b.role == "progress bar" or b.role == "slider" and len(new) > 1):
            return all(0 <= n - o <= passed * 2 + 2 or o > 50 and n < 10 for o, n in zip(old, new))
        return _ticked(a.value, b.value, passed)
    # A progress bar of a song counts seconds, one of a download may count anything.
    span = max(b.range.high - b.range.low, 1e-9)
    moved = b.range.now - a.range.now
    return a.role == "progress bar" and a.range[1:] == b.range[1:] and 0 <= moved <= max(passed * 2 + 2, 0.02 * span)


# --- accessibility tree -----------------------------------------------------------------------

class Branch(NamedTuple):
    role: int
    children: list[Node]


class Call(NamedTuple):
    node: Node
    interface: str
    method: str
    args: GLib.Variant | None = None


@dataclass(frozen=True)
class Item:
    """One accessible object as the app describes it. The box is in desktop pixels."""
    node: Node
    role: int
    name: str = ""
    box: Box | None = None
    state: tuple[int, int] = (SENSITIVE | SHOWING, 0)
    range: Range | None = None
    value: str = ""
    seen: bool = True
    raw: str = ""  # a text in full, with its spaces
    whole: str = ""  # what a field holds, if that is more than `value` has

    @property
    def kind(self) -> str:
        return CLICKABLE.get(self.role, "")


@dataclass(frozen=True)
class View:
    elements: list[Element] = field(default_factory=list)
    words: list[Words] = field(default_factory=list)
    truncated: bool = False
    nodes: frozenset[Node] = frozenset()
    pages: tuple[Box, ...] = ()
    texts: list[Text] = field(default_factory=list)
    frames: list[Box] = field(default_factory=list)


ACCESSIBLE, COMPONENT = "org.a11y.atspi.Accessible", "org.a11y.atspi.Component"
COLLECTION, PROPERTIES = "org.a11y.atspi.Collection", "org.freedesktop.DBus.Properties"
ACTION, VALUE, TEXT = "org.a11y.atspi.Action", "org.a11y.atspi.Value", "org.a11y.atspi.Text"
REGISTRY = Node("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
NO_NODE, CACHE = "/org/a11y/atspi/null", "/org/a11y/atspi/cache"


@functools.cache
def _tree() -> Tree:
    return Tree()


class Tree:
    """Reads controls straight over D-Bus.

    libatspi waits for each answer before asking the next question (4 or more round trips a
    node). Here all questions of a stage are sent at once, and the app does the searching.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.bus: Gio.DBusConnection | None = None
        self.context: GLib.MainContext | None = None
        self.pids: dict[str, int] = {}  # bus names are never reused, so this cannot go stale
        self.deadline = 0.0
        self.roles: dict[Node, int] = {}   # an object keeps its role, and asking is what takes the time
        self.asks_value = False
        self.front: tuple[str, Node] | None = None  # the window read last
        self.pages: list[tuple[Node, Box]] = []     # the web pages in it
        self.woken: set[Node] = set()               # pages that were given the keyboard to make them speak
        self.tops: dict[Node, int] = {}             # the apps, each with its process
        self.labels: set[Node] = set()     # text that only repeats the control it is in

    @contextlib.contextmanager
    def _session(self, seconds: float = MAX_SECONDS) -> Iterator[None]:
        from gi.repository import GLib
        with self.lock:
            self.deadline = time.monotonic() + seconds
            self.context = self.context or GLib.MainContext.new()
            self.context.push_thread_default()  # answers arrive here, on whichever thread called
            try:
                if self.bus is None or self.bus.is_closed():
                    self._connect()
                yield
            finally:
                self.context.pop_thread_default()

    def read(self, window: Window, alone: bool = True, brief: bool = False, places: bool = False) -> View:
        try:
            from gi.repository import GLib
        except ImportError:
            return View()
        try:
            with self._session():
                frame = self._frame(window, alone)
                return self._view(window, *frame, brief, places) if frame else View()
        except GLib.Error:
            return View()

    def _connect(self) -> None:
        from gi.repository import Gio, GLib
        session = Gio.bus_get_sync(Gio.BusType.SESSION)
        address = session.call_sync("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", None,
                                    GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]
        flags = Gio.DBusConnectionFlags
        self.bus = Gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        self.pids.clear()
        self.roles.clear()
        self.labels.clear()

    def _ask(self, calls: list[Call]) -> list[Any]:
        """Send everything, then collect. The reply body of each call, or None if it failed."""
        from gi.repository import Gio, GLib
        replies: list[Any] = [None] * len(calls)
        waiting = len(calls)
        left = max(1, int(1000 * (self.deadline - time.monotonic())))

        def on_reply(bus: Gio.DBusConnection, result: Gio.AsyncResult, i: int) -> None:
            nonlocal waiting
            waiting -= 1
            try:
                body = bus.call_finish(result).unpack()
                replies[i] = body[0] if body else None
            except GLib.Error:
                pass  # the control vanished, or the app does not support this question

        for i, c in enumerate(calls):
            self.bus.call(c.node.bus, c.node.path, c.interface, c.method, c.args, None,
                          Gio.DBusCallFlags.NONE, left, None, on_reply, i)
        while waiting:
            self.context.iteration(True)
        return replies

    def _frame(self, window: Window, alone: bool = True) -> tuple[Node, Box] | None:
        """The accessible object for this window."""
        from gi.repository import GLib
        found = [Node(*n) for n in self._ask([Call(REGISTRY, ACCESSIBLE, "GetChildren")])[0] or []]
        new = [n.bus for n in found if n.bus not in self.pids]
        driver = Node("org.freedesktop.DBus", "/org/freedesktop/DBus")
        for bus, pid in zip(new, self._ask([Call(driver, "org.freedesktop.DBus", "GetConnectionUnixProcessID",
                                                 GLib.Variant("(s)", (b,))) for b in new])):
            if pid:
                self.pids[bus] = pid
        self.tops = {n: self.pids.get(n.bus, 0) for n in found}
        mine = [n for n in found if self.tops[n] == window.pid]
        frames = [Node(*n) for kids in self._ask([Call(n, ACCESSIBLE, "GetChildren") for n in mine])
                  for n in kids or [] if n[1] != NO_NODE]
        facts = self._ask([q for f in frames for q in (_name(f), _state(f), _box(f))])
        known = [(f, facts[3 * i] or "", (facts[3 * i + 1] or [0])[0], Box(*facts[3 * i + 2] or (0,) * 4))
                 for i, f in enumerate(frames)]
        # One process can own several windows, and not every one of them is listed here.
        if len(known) > 1 or not alone:
            same = [k for k in known if k[1] == window.title]
            # Some browsers add a note after the title: "Inbox – Work".
            known = same or [k for k in known if window.title and re.match(
                re.escape(window.title) + r" [–—-] ", k[1])]
        if len(known) > 1:
            known = [k for k in known if k[2] & ACTIVE] or known
        if len(known) > 1:  # twins with one title: only the front one may have its size
            known = [k for k in known if k[3][2:] == (window.width, window.height)]
        # Still unclear: better no controls than clicking at another window's positions.
        return (known[0][0], known[0][3]) if len(known) == 1 else None

    # --- doing something without the pointer ---

    def act(self, element: Element) -> bool:
        node = element.node
        if not node or "disabled" in element.states or element.role in NOT_PRESSED:
            return False
        with self._session(1.0):
            name, state = self._ask([_name(node), _state(node)])
            # It must still be the control that was seen and approved.
            if not state or not state[0] & SENSITIVE or state[0] & GONE or self._other(element, name):
                return False
            if element.role in FIELDS:
                return self._focus(node)
            if not self.asks_value and state[1] & HAS_MENU and element.box \
                    and not any(area.holds((element.x, element.y)) for _, area in self.pages):
                return False  # the menus of Chromium's own bars say yes and stay shut
            from gi.repository import GLib
            return self._ask([Call(node, ACTION, "DoAction", GLib.Variant("(i)", (0,)))])[0] is True

    def _other(self, element: Element, name: str | None) -> str:
        """Why this is not the control that was seen, or "". Lists reuse one button for many rows."""
        if not (now := clean(name or "")):
            hint, parent = self._ask([_get(element.node, "Description"), _get(element.node, "Parent")])
            now = clean(hint or parent and parent[1] != NO_NODE and self._ask([_name(Node(*parent))])[0] or "")
            now = now or (element.name if element.role in NAMELESS_OK else "")
        if now != element.name:
            return f"it is now called “{now}”"
        names = self._ask([_text(n) if self.roles.get(n) == PARAGRAPH else _name(n) for n, _ in element.beside])
        for (_, old), new in zip(element.beside, names):
            if CLOCK.sub("", clean(new or "")) != CLOCK.sub("", clean(old)):  # "Invoice 1" is not "Invoice 2"
                return f"beside it is now “{clean(new or 'nothing')}”, not “{old}”"
        return ""

    def verify(self, element: Element, window: Window) -> str:
        node = element.node
        if not self.front or self.front[0] != window.address:
            return "another window is in front"
        from gi.repository import GLib
        with self._session(0.5):
            name, role, state, box = self._ask([_name(node), Call(node, ACCESSIBLE, "GetRole"), _state(node), _box(node)])
            if not state or not role or state[0] & GONE:
                return "it is gone"
            if CLICKABLE.get(role) != element.role:
                return f"it is now {CLICKABLE.get(role, 'something else')} “{clean(name or '')}”"
            if other := self._other(element, name):
                return other
            if not state[0] & SENSITIVE:
                return "it is disabled now"
            if element.offscreen or not element.box:
                return ""
            if not state[0] & SHOWING or not box:
                return "it is hidden now"
            now, scale = Box(*box), max(box[2], 1) / max(element.box.width, 1)
            if not Box(*(v / scale for v in now)).holds((element.x - window.x, element.y - window.y)):
                return "it moved"
            if self.asks_value or abs(scale - 1) > 0.02:  # only Chromium's answer in plain pixels is reliable
                return ""
            point = GLib.Variant("(iiu)", (*(round(v) for v in now.middle), 1))
            # Electron only looks into the page if the page itself is asked.
            page = next((n for n, area in self.pages if area.holds((element.x, element.y))), self.front[1])
            asked = Call(page, COMPONENT, "GetAccessibleAtPoint", point)
            hit = None
            for wait in (0.03, 0.03, 0):  # each answer is that of the test before it, so the first one is worthless
                last, hit = hit, self._ask([asked])[0]
                if not hit or hit[1] == NO_NODE or last and self._same_control(Node(*hit), node, now):
                    return ""
                time.sleep(wait)
            return f"“{clean(self._ask([_name(Node(*hit))])[0] or 'something')}” lies over it"

    def _same_control(self, hit: Node, node: Node, box: Box) -> bool:
        above, own = self._line(hit), self._line(node)
        shared = next((n for n in above if n in own), None)
        if shared in (None, hit, node):
            return shared is not None
        # Icons and ripples are often beside the button, in one wrapper of about the same size.
        around = self._ask([_box(shared)])[0]
        return bool(around) and around[2] <= 1.5 * box.width + 16 and around[3] <= 1.5 * box.height + 16

    def _line(self, node: Node) -> list[Node]:
        """This object, the one it is in, and so on."""
        line = [node]
        while len(line) < 60 and (above := self._ask([_get(line[-1], "Parent")])[0]) and above[1] != NO_NODE:
            line.append(Node(*above))
        return line

    def focus(self, element: Element) -> bool:
        if not element.node or "disabled" in element.states:
            return False
        with self._session(1.0):
            return self._focus(element.node)

    def _focus(self, node: Node) -> bool:
        self._ask([Call(node, COMPONENT, "GrabFocus")])
        return self._until(lambda: (self._ask([_state(node)])[0] or [0])[0] & FOCUSED)

    def set_value(self, element: Element, value: float) -> bool:
        node, span = element.node, element.range
        if not node or element.role not in {"slider", "spin button"} or "disabled" in element.states:
            return False
        from gi.repository import GLib
        value = min(span.high, max(span.low, value)) if span and span.high > span.low else value
        with self._session(1.0):
            self._ask([Call(node, PROPERTIES, "Set", GLib.Variant(
                "(ssv)", (VALUE, "CurrentValue", GLib.Variant("d", value))))])

            def reached() -> bool:
                if span:
                    now = _range(self._ask([_all(node, VALUE)])[0])
                    return now is not None and abs(now.now - value) <= max(1e-6, 0.02 * (now.high - now.low))
                facts, text = self._ask([Call(node, ACCESSIBLE, "GetAttributes"), _text(node)])
                said = re.fullmatch(r"-?\d+(?:\.\d+)?", str((facts or {}).get("valuetext", "")) or text or "")
                return said is not None and abs(float(said[0]) - value) <= 0.5
            return self._until(reached)

    def scroll_to(self, element: Element) -> bool:
        if not (node := element.node):
            return False
        from gi.repository import GLib
        anywhere = 6
        with self._session(1.0):
            self._ask([Call(node, COMPONENT, "ScrollTo", GLib.Variant("(u)", (anywhere,)))])
            return self._until(lambda: (self._ask([_state(node)])[0] or [0])[0] & SHOWING)

    def locate(self, text: str, bring: bool) -> Box | None:
        from gi.repository import GLib
        if not self.pages or not (wanted := " ".join(text.casefold().split())):
            return None
        page, area = self.pages[0]
        with self._session(1.5):
            nodes = self._search(page, 0, (HEADING, *WORDS)) or []
            names = [" ".join((n or "").casefold().split()) for n in self._ask([_name(n) for n in nodes])]
            # The whole text, else a whole word or number in it: "120" is not in "1200".
            fits = [(name != wanted, len(name), i) for i, name in enumerate(names) if re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", name)]
            if not fits:
                return None
            node = nodes[min(fits)[2]]
            if bring:
                self._ask([Call(node, COMPONENT, "ScrollTo", GLib.Variant("(u)", (6,)))])
                self._until(lambda: (self._ask([_state(node)])[0] or [0])[0] & SHOWING)
            whole, box, state = self._ask([_box(page), _box(node), _state(node)])
            if not whole or not box or not state or not state[0] & SHOWING or whole[2] <= 0:
                return None
            by = whole[2] / area.width
            return Box(area.x + round((box[0] - whole[0]) / by), area.y + round((box[1] - whole[1]) / by), round(box[2] / by), round(box[3] / by))

    @staticmethod
    def _until(true: Callable[[], object], seconds: float = 0.4) -> bool:
        """Apps apply these a moment after they answer."""
        end = time.monotonic() + seconds
        while not true():
            if time.monotonic() > end:
                return False
            time.sleep(0.02)
        return True


    # --- from the app's objects to what the planner reads ---

    def _view(self, window: Window, frame: Node, size: Box, brief: bool = False, places: bool = False) -> View:
        self.front = window.address, frame
        began = time.monotonic()
        nodes = self._search(frame, SHOWING, ROLES)
        long = time.monotonic() - began > LONG_PAGE
        # Chrome CRASHES if asked for the value or limits of something that has none at that moment: a
        # number field without a maximum, any slider behind a dialog. libatk-bridge sends a broken
        # answer then. Apps that can search use that library, so they are only asked for "valuetext".
        self.asks_value = nodes is None
        if nodes is None:
            nodes, unseen = self._browse(frame), {}
        elif brief or long:
            unseen = {}
        else:
            unseen = self._unseen(nodes, self._search(frame, VISIBLE, tuple(CLICKABLE)) or [])
        cut = len(nodes) > MAX_ASKED or long and not brief
        if len(nodes) > MAX_ASKED and not places:  # what is open on top usually comes last
            nodes = nodes[:MAX_ASKED * 2 // 3] + nodes[-MAX_ASKED // 3:]
        inner = self._search(frame, SHOWING, (FRAME,)) or [] if places else []
        items = self._describe([*nodes[:2500], *inner], unseen, window, _scale(size, window), brief, places)
        self.pages = [(i.node, i.box) for i in items if i.role == WEB_PAGE and i.box]
        if window.active and self._woke(items):
            return self._view(window, frame, size, brief, places)
        covered = self._covered(items)
        menus = [] if self.asks_value or not window.active else self._menus(frame, window)
        if menus:
            items += self._describe(menus, {}, replace(window, x=ELSEWHERE, y=ELSEWHERE), 1.0, brief)
        view = _arrange(items, covered, window)
        return replace(view, nodes=frozenset([*nodes, *menus]), texts=_joined(items) if places else [],
                       frames=[*(i.box for i in items if i.role == FRAME and i.box), *(b for _, b in self.pages[1:])] if places else [], pages=tuple(b for _, b in self.pages),
                       truncated=view.truncated or cut or time.monotonic() > self.deadline)

    def _woke(self, items: list[Item]) -> bool:
        """Chromium says nothing about the first page after its start, not even its size, until that gets the
        keyboard. Once for each page, and never while the user may be typing in the address bar."""
        asleep = [node for node, box in self.pages if not box.width and node not in self.woken]
        if not asleep or any(i.kind == "entry" and i.state[0] & FOCUSED and i.name and i.value for i in items):
            return False
        self.woken.update(asleep)
        self._ask([Call(asleep[0], COMPONENT, "GrabFocus")])
        return self._until(lambda: (self._ask([_box(asleep[0])])[0] or [0, 0, 0])[2])

    def _menus(self, frame: Node, window: Window) -> list[Node]:
        """What an open menu of the app itself offers. Chromium shows each in a nameless window of its own."""
        apps = [n for n, pid in self.tops.items() if pid == window.pid and n.bus == frame.bus]
        frames = [Node(*k) for kids in self._ask([Call(n, ACCESSIBLE, "GetChildren") for n in apps]) for k in kids or []]
        others = [n for n in frames if n != frame and n.path != NO_NODE]
        nameless = [n for n, name in zip(others, self._ask([_name(n) for n in others])) if name == ""]
        found = [self._search(n, SHOWING, ROLES) or [] for n in nameless]
        self._learn([n for part in found for n in part])
        return [n for part in found if any(self.roles.get(n) in MENUS for n in part) for n in part]

    def _search(self, root: Node, state: int, roles: tuple[int, ...]) -> list[Node] | None:
        """Let the app itself find these, in reading order. None if it cannot (GTK 4)."""
        from gi.repository import GLib
        bits = [0] * 5
        for r in roles:
            bits[r // 32] |= 1 << r % 32
        signed = [b - (1 << 32) if b >> 31 else b for b in bits]
        ALL, ANY, IN_ORDER = 1, 2, 1
        rule = ([state, 0], ALL, {}, ALL, signed, ANY, [], ALL, False)
        found = self._ask([Call(root, COLLECTION, "GetMatches", GLib.Variant(
            "((aiia{ss}iaiiasib)uib)", (rule, IN_ORDER, 0, True)))])[0]
        return None if found is None else [Node(*n) for n in found]

    @staticmethod
    def _unseen(shown: list[Node], every: list[Node]) -> dict[Node, Node]:
        """Controls that are scrolled away or wait for the pointer, each with the visible one before it.

        The nearest ones: the rest of a row, and the next rows of a list.
        """
        visible, ranked = set(shown), []
        last, distance = None, 0
        for n in every:
            if n in visible:
                last, distance = n, 0
            elif last:
                distance += 1
                ranked.append((distance, len(ranked), n, last))
        keep = sorted(sorted(ranked)[:MAX_UNSEEN], key=lambda r: r[1])
        return {n: last for _, _, n, last in keep}

    def _describe(self, nodes: list[Node], unseen: dict[Node, Node], window: Window, scale: float,
                  brief: bool = False, places: bool = False) -> list[Item]:
        self._learn([*nodes, *unseen])
        if not brief:
            unseen = {**self._choices(nodes), **unseen}
        nodes = _weave(nodes, unseen, {n for n in nodes if self.roles.get(n) in WORDS})
        # Chromium has every word as static text too; other apps only have paragraphs.
        skip = {PARAGRAPH} if any(self.roles.get(n) == STATIC for n in nodes) else set()
        nodes = [n for n in nodes if self.roles.get(n, PARAGRAPH) not in skip and (places or n not in self.labels)]
        questions: list[Call] = []
        for n in nodes:
            role = self.roles.get(n, 0)
            questions.append(_text(n, WHOLE_TEXT) if role == PARAGRAPH else _name(n))
            if places or role not in WORDS:
                questions.append(_box(n))
            if n not in unseen and role in HAS_STATE:
                questions.append(_state(n))
            if role in HAS_VALUE:
                questions.append(_all(n, VALUE) if self.asks_value else Call(n, ACCESSIBLE, "GetAttributes"))
            if role in HAS_TEXT:
                questions.append(_text(n, IN_FIELD))
        answers = iter(self._ask(questions))
        items: list[Item] = []
        for n in nodes:
            role = self.roles.get(n, 0)
            said = next(answers) or ""
            item = Item(n, role, clean(said, 100 if role in WORDS else 80), seen=n not in unseen, raw=said if role in WORDS else "")
            if places or role not in WORDS:
                box = next(answers)
                item = replace(item, box=Box(*box) if box else None)
            if item.seen and role in HAS_STATE:
                item = replace(item, state=tuple(next(answers) or item.state))
            if role in HAS_VALUE:
                facts = next(answers) or {}
                item = replace(item, range=_range(facts), value=clean(str(facts.get("valuetext", ""))))
            if role in HAS_TEXT:
                item = self._written(item, next(answers) or "")
            items.append(item)
        above: Item | None = None
        for i in items:
            if i.role not in WORDS:
                above = i if i.kind or i.role == HEADING else None
            elif above and _repeats(i.name, above.name) or i.name and not any(c.isalnum() for c in i.name):
                self.labels.add(i.node)
        return self._place(self._name_all(items), window, scale)

    def _written(self, item: Item, text: str) -> Item:
        """What a field holds. The model is shown its beginning, but whether typed text arrived can only be told from all of it."""
        whole = clean(self._with_parts(item.node, text), IN_FIELD)
        if len(text) >= IN_FIELD:  # then its end, where most typing goes, and its length, which any typing changes
            size = int((self._ask([_all(item.node, TEXT)])[0] or {}).get("CharacterCount", 0))
            whole += f" … {clean(self._ask([_text(item.node, size, max(0, size - IN_FIELD))])[0] or '', IN_FIELD)} ({size})"
        return replace(item, value=clean(whole) or item.value, whole=whole if len(whole) > len(clean(whole)) else "")

    def _with_parts(self, node: Node, text: str, deep: int = 3) -> str:
        """An editor keeps each line in an object of its own, and its text only has a mark where that is."""
        if "\ufffc" not in text or not deep:
            return text.replace("\ufffc", " ")
        parts = [Node(*c) for c in self._ask([Call(node, ACCESSIBLE, "GetChildren")])[0] or []][:20]
        self._learn(parts)
        parts = [p for p in parts if self.roles.get(p) != STATIC]  # plain words are in the text already
        inner = iter([self._with_parts(p, said or "", deep - 1) for p, said in zip(parts, self._ask([_text(p) for p in parts]))])
        return re.sub("\ufffc", lambda _: f" {next(inner, '')} ", text)

    def _learn(self, nodes: list[Node]) -> None:
        if len(self.roles) > 50_000:
            self.roles.clear()
            self.labels.clear()
        new = [n for n in nodes if n not in self.roles]
        self.roles.update((n, r) for n, r in zip(new, self._ask([Call(n, ACCESSIBLE, "GetRole") for n in new])) if r)

    def _choices(self, nodes: list[Node]) -> dict[Node, Node]:
        """What a closed drop-down offers; activate() picks one without opening it."""
        found: dict[Node, Node] = {}
        for box in [n for n in nodes if self.roles.get(n) == 11][:6]:
            choices = [n for n in self._search(box, 0, (32, 35)) or [] if n not in nodes][:30]
            found |= dict.fromkeys(choices, box)
        self._learn(list(found))
        return found

    def _name_all(self, items: list[Item]) -> list[Item]:
        """An icon button often has its name in a hint, or on the element just around it."""
        nameless = [i.node for i in items if i.kind and i.role not in ROWS and not i.name]
        asked = self._ask([q for n in nameless for q in (_get(n, "Description"), _get(n, "Parent"))])
        hints = dict(zip(nameless, asked[::2]))
        around = {n: Node(*p) for n, p in zip(nameless, asked[1::2]) if p and p[1] != NO_NODE and not hints[n]}
        outer = {n: name for n, name, role in zip(around, self._ask([_name(p) for p in around.values()]),
                 self._ask([Call(p, ACCESSIBLE, "GetRole") for p in around.values()])) if role not in PARTS}
        return [replace(i, name=clean(hints.get(i.node) or outer.get(i.node) or "")) if i.node in hints else i
                for i in items]

    def _place(self, items: list[Item], window: Window, scale: float) -> list[Item]:
        """Turn every box into desktop pixels."""
        web: dict[Node, float] = {}
        for page in [i for i in items if i.role == WEB_PAGE and i.box]:
            # Chromium gives web content in physical pixels but its own toolbar in logical ones.
            # The view holding the page is measured both ways, which gives the exact ratio between those two. A larger
            # text size in the system's settings makes the toolbar's own unit differ from a desktop pixel as well.
            parent = self._ask([_get(page.node, "Parent")])[0]
            around = self._ask([_box(Node(*parent))])[0] if parent and parent[1] != NO_NODE else None
            ratio = _ratio(page.box, Box(*around)) if around else 1.0
            if ratio != 1.0:
                inside = self._search(page.node, VISIBLE, (*ROLES, FRAME)) or []
                web |= dict.fromkeys([page.node, *inside], _exact(ratio * scale, window))

        def place(i: Item) -> Item:
            by, (x, y, w, h) = web.get(i.node, scale), i.box
            return replace(i, box=Box(window.x + round(x / by), window.y + round(y / by), round(w / by), round(h / by)))
        return [place(i) if i.box else i for i in items]

    def _covered(self, items: list[Item]) -> set[Node]:
        """Controls behind an open menu, list or dialog."""
        opened = any(i.kind == "combo box" and i.state[0] & EXPANDED for i in items)
        tops = [i for i in items if i.box and i.box.width > 0 and i.seen
                and (i.role in POPUPS or i.role == LIST_BOX and opened)]
        pages = [i.box for i in items if i.role == WEB_PAGE and i.box]

        def reach(top: Item) -> Box:
            """A modal dialog blocks all of its page, but not the browser around that."""
            if top.role != DIALOG or not top.state[0] & MODAL:
                return top.box
            return next((p for p in pages if p.holds(top.box.middle)), Box(-99_999, -99_999, 199_998, 199_998))
        behind = [[i.node for i in items if i.kind and i.box and i.node != top.node and reach(top).holds(i.box.middle)]
                  for top in tops]
        inside: list[set[Node]] = []
        for top, others in zip(tops, behind):
            found = self._search(top.node, VISIBLE, ROLES) if others else []
            inside.append({top.node, *(self._browse(top.node) if found is None else found)})
        hidden: set[Node] = set()
        for at, others in enumerate(behind):  # what opened later lies on top, wherever it is in the tree
            hidden |= set(others).difference(*inside[at:])
        return hidden

    def _browse(self, frame: Node) -> list[Node]:
        """Visible controls in reading order, searching on our side."""
        branches, unknown = self._cached(frame)
        branches |= self._walk(unknown, branches)
        found: list[Node] = []
        stack = [frame]
        while stack and len(found) <= MAX_ASKED:
            branch = branches.get(node := stack.pop())
            if branch:
                stack += branch.children[::-1]
                self.roles[node] = branch.role
                if branch.role in ROLES and node != frame:
                    found.append(node)
        return found

    def _cached(self, frame: Node) -> tuple[dict[Node, Branch], list[Node]]:
        """The whole tree in one answer, plus the nodes whose children are not all in it."""
        items = self._ask([Call(Node(frame.bus, CACHE), "org.a11y.atspi.Cache", "GetItems")])[0]
        if not items or len(items[0]) != 10:  # older toolkits use another layout
            return {}, [frame]
        order: dict[Node, list[tuple[int, Node]]] = {}
        shown: dict[Node, tuple[int, int]] = {}
        for ref, _, parent, index, count, _, _, role, _, state in items:
            node = Node(*ref)
            order.setdefault(Node(*parent), []).append((index, node))
            if state[0] & SHOWING or node == frame:
                shown[node] = role, count
        branches = {n: Branch(role, [c for _, c in sorted(order.get(n, []))])
                    for n, (role, _) in shown.items()}
        # GTK 4 only makes objects once they are asked for: until then a container claims to be empty.
        unknown = [n for n, (role, count) in shown.items() if len(branches[n].children) != count
                   or not count and (role not in ROLES or role in PARTS or role in ROWS)]
        return branches, unknown if frame in shown else [frame]

    def _walk(self, level: list[Node], known: dict[Node, Branch]) -> dict[Node, Branch]:
        """Go down level by level from these nodes, skipping hidden branches and known ones."""
        found: dict[Node, Branch] = {}
        top = set(level)
        while level and len(found) < MAX_NODES and time.monotonic() < self.deadline:
            facts = self._ask([q for n in level for q in (
                Call(n, ACCESSIBLE, "GetChildren"), _state(n), Call(n, ACCESSIBLE, "GetRole"))])
            below: list[Node] = []
            for i, n in enumerate(level):
                children, state, role = facts[3 * i:3 * i + 3]
                if state and (state[0] & SHOWING or n in top):
                    found[n] = Branch(role or 0, [Node(*c) for c in (children or [])[:200]
                                                  if c[1] != NO_NODE])
                    below += [c for c in found[n].children if c not in known and c not in found]
            level = below
        return found


def _name(n: Node) -> Call:
    return _get(n, "Name")


def _get(n: Node, what: str) -> Call:
    from gi.repository import GLib
    return Call(n, PROPERTIES, "Get", GLib.Variant("(ss)", (ACCESSIBLE, what)))


def _all(n: Node, interface: str) -> Call:
    from gi.repository import GLib
    return Call(n, PROPERTIES, "GetAll", GLib.Variant("(s)", (interface,)))


def _text(n: Node, limit: int = 200, start: int = 0) -> Call:
    from gi.repository import GLib
    return Call(n, TEXT, "GetText", GLib.Variant("(ii)", (start, limit)))


def _state(n: Node) -> Call:
    return Call(n, ACCESSIBLE, "GetState")


def _box(n: Node) -> Call:
    from gi.repository import GLib
    window_relative = 1  # Wayland apps do not know where they are on the desktop
    return Call(n, COMPONENT, "GetExtents", GLib.Variant("(u)", (window_relative,)))


def _ratio(a: Box, b: Box) -> float:
    """How much larger a is than b, if it is the same shape; otherwise 1."""
    if min(a.width, a.height, b.width, b.height) <= 0:
        return 1.0
    x, y = a.width / b.width, a.height / b.height
    return x if abs(x - y) < 0.03 * x and abs(x - 1) > 0.02 else 1.0


def _scale(frame: Box, window: Window) -> float:
    """X11 apps on a scaled monitor measure in their own, larger pixels."""
    return _ratio(frame, Box(window.x, window.y, window.width, window.height))


def _exact(scale: float, window: Window) -> float:
    """Both sizes it was measured from are rounded, which is pixels off at the far side of a page. If it is the scale of
    the monitor, the compositor knows that exactly. Apps that are not scaled like their monitor keep what was measured."""
    return window.scale if window.scale and abs(window.scale - scale) < 0.01 * window.scale else scale


def _range(facts: dict[str, Any] | None) -> Range | None:
    try:
        return Range(*(float(facts[k]) for k in ("CurrentValue", "MinimumValue", "MaximumValue")))
    except (KeyError, TypeError, ValueError):
        return None


def _repeats(text: str, name: str) -> bool:
    return text == name or len(text) > 2 and text in name


def _weave(nodes: list[Node], unseen: dict[Node, Node], words: set[Node]) -> list[Node]:
    """Put each unseen control after the visible one it follows, and after the text of that."""
    after: dict[Node, list[Node]] = {}
    for n, before in unseen.items():
        after.setdefault(before, []).append(n)
    out: list[Node] = []
    waiting: list[Node] = []
    for n in nodes:
        if n not in words:
            out += waiting
            waiting = after.get(n, [])
        out.append(n)
    return out + waiting


def _states(i: Item) -> tuple[str, ...]:
    first, second = i.state
    on = first & (CHECKED | PRESSED)
    facts = (("mixed", second & MIXED), ("on", on and not second & MIXED),
             ("off", i.kind in TWO_STATES and not on and i.seen), ("selected", first & SELECTED),
             ("expanded", first & EXPANDED), ("collapsed", first & EXPANDABLE and not first & EXPANDED),
             ("focused", first & FOCUSED), ("invalid", second & INVALID), ("disabled", not first & SENSITIVE))
    return tuple(word for word, true in facts if true)


def _value(i: Item) -> str:
    if i.value:
        return "" if i.value == i.name else i.value
    if not i.range or i.range.high <= i.range.low:
        return ""
    now, low, high = (f"{round(v, 2):g}" for v in i.range)
    return f"{now} of {high}" if i.range.low == 0 else f"{now} ({low} to {high})"


@dataclass
class _Part:
    """A piece of the window: a tool bar, a dialog, the page."""
    title: str
    box: Box | None
    number: int = 0
    heading: str = ""
    dialog: int = 0  # the number of the dialog that this is, or is in

    @property
    def label(self) -> str:
        return self.heading or self.title


@dataclass
class _Row:
    box: Box
    label: str = ""
    read_from: tuple[tuple[Node, str], ...] = ()

    def add(self, i: Item) -> None:
        self.label = " ".join(filter(None, (self.label, i.name)))
        self.read_from += ((i.node, i.name),)


@dataclass
class _Found:
    element: Element
    section: tuple[int, str]  # which part, and the heading above it
    row: _Row | None


def _joined(items: list[Item]) -> list[Text]:
    """The texts with their places. Letters that a page gave a piece each are words again."""
    found: list[Text] = []
    for i in items:
        if not i.raw or not i.box or not i.seen or i.box.width <= 0:
            continue
        text = "".join(c if c.isprintable() else " " for c in i.raw)[:3000]
        last = found[-1] if found else None
        if last and abs(last.box.y - i.box.y) < i.box.height / 2 and abs(last.box.x + last.box.width - i.box.x) <= 2 + i.box.height / 10 \
                and len(last.text) + len(text) < 3000:
            found[-1] = Text(last.text + text, Box(last.box.x, last.box.y, i.box.x + i.box.width - last.box.x, max(last.box.height, i.box.height)))
        elif text.strip():
            found.append(Text(text, i.box))
    return found


def _arrange(items: list[Item], covered: set[Node], window: Window) -> View:
    """Number the controls and say which part and row each is in."""
    everywhere = Box(window.x, window.y, window.width, window.height)
    parts = [_Part("", None)]
    titles = [""]
    row: _Row | None = None
    out: list[_Found | Words] = []
    shown = ""
    taken: set[tuple[str, int, int]] = set()  # GTK wraps some buttons in a second one
    last_name = ""

    def enter(middle: tuple[float, float]) -> None:
        while parts[-1].box and not parts[-1].box.holds(middle):
            parts.pop()

    def section() -> tuple[int, str]:
        """Say where we are, if that is new."""
        nonlocal shown
        label = parts[-1].label
        if label != shown:
            out.append(Words(label or "(other)", 0, heading=True, dialog=parts[-1].dialog))
            shown = label
        return parts[-1].number, parts[-1].heading

    for i in items:
        middle = i.box.middle if i.box else None
        real = bool(i.box and i.box.width > 0 and i.box.height > 0)
        if i.role in PARTS and not (i.kind and i.name):
            if real and i.seen:
                enter(middle)
                word = PARTS[i.role]
                title = f"{word}: {i.name}" if i.name else word if i.role in POPUPS else parts[-1].title
                parts.append(_Part(clean(title), i.box, len(titles), dialog=len(titles) if i.role == DIALOG else parts[-1].dialog))
                titles.append(clean(title))
                if i.role == WEB_PAGE and i.name:  # so the browser's own controls stay apart
                    section()
            continue
        if i.role == HEADING:
            if i.name:
                if real and everywhere.holds(middle):
                    enter(middle)
                row = row if row and real and row.box.holds(middle) else None
                parts[-1].heading = last_name = i.name
                if row and not row.label:
                    row.add(i)
                section()
            continue
        if i.role in WORDS:
            if i.name and not _repeats(i.name[:70], last_name):
                section()
                if row and len(row.label) < 40:
                    row.add(i)
                whole = clean(i.raw or i.name, WHOLE_TEXT)
                if out and isinstance(out[-1], Words) and not out[-1].heading and out[-1].dialog == parts[-1].dialog:
                    out[-1] = replace(out[-1], text=clean(f"{out[-1].text} · {i.name}", 160),
                                      read_from=(*out[-1].read_from, (i.node, i.name)), whole=f"{out[-1].whole} · {whole}"[-4 * WHOLE_TEXT:])
                else:
                    out.append(Words(i.name, 0, read_from=((i.node, i.name),), whole=whole, dialog=parts[-1].dialog))
            continue
        if not real:
            continue
        inside = everywhere.holds(middle)
        if inside and i.seen:
            enter(middle)
        if (i.role in ROWS or i.role == TAB) and i.seen:
            row = _Row(i.box, i.name, ((i.node, i.name),) if i.name else ())
        elif row and not row.box.holds(middle):
            row = None
        x, y = round(middle[0]), round(middle[1])
        if not i.name and i.kind in NAMELESS_OK - {"text"} and out and isinstance(out[-1], Words) and not out[-1].heading:
            i = replace(i, name=out[-1].text.rpartition(" · ")[2])  # the label just before it
        if not i.kind or not (i.name or i.kind in NAMELESS_OK) or (i.name, x, y) in taken:
            continue
        taken.add((i.name, x, y))
        if row and not row.label:
            row.add(i)
        last_name = i.name if i.seen else last_name
        if out and isinstance(out[-1], Words) and not out[-1].heading and i.seen:  # a label just before its field
            rest, whole = ([t for t in text.split(" · ") if not _repeats(t, i.name)] for text in (out[-1].text, out[-1].whole))
            out[-1:] = [replace(out[-1], text=" · ".join(rest), whole=" · ".join(whole))] if rest else []
        states = _states(i) + (("covered",) if i.node in covered else ())
        box = i.box
        if i.box.x < ELSEWHERE // 2:  # in a menu whose place is unknown: it can only be activated
            (x, y), box = (round(v) for v in everywhere.middle), None
        element = Element(0, i.kind, i.name, x, y, states, _value(i), "", not (inside and i.seen), i.range, box, i.node,
                          dialog=parts[-1].dialog, whole=i.whole)
        out.append(_Found(element, section(), row))
    return _number(out, titles)


def _number(out: list[_Found | Words], titles: list[str]) -> View:
    found = [f for f in out if isinstance(f, _Found)]
    cut = len(found) > MAX_ELEMENTS
    if cut:  # what is open on top usually comes last
        gone = {id(f) for f in found[MAX_ELEMENTS * 2 // 3:-MAX_ELEMENTS // 3]}
        out = [f for f in out if id(f) not in gone]
    alike = Counter((f.section, f.element.role, f.element.name) for f in found)
    # On a keypad or a calendar, "click 3" must not mean the third control when there is a key "3". So that one is number 3.
    own = {n for n, times in Counter(f.element.name for f in out if isinstance(f, _Found)).items()
           if times == 1 and n.isascii() and n.isdecimal() and str(int(n)) == n and int(n) <= 1000}
    first = next((first for first in range(1, 802, 200) if not {int(n) for n in own} & {*range(first, first + MAX_ELEMENTS)}), 0)
    first, own = (first, own) if first else (1, set())
    elements: list[Element] = []
    words: list[Words] = []
    previous: _Found | None = None  # the last name that is there only once
    texts: Counter[bool] = Counter()  # in dialogs, and elsewhere: a long page must not leave out what a dialog says
    said: Words | None = None  # plain text since the last control
    for at, f in enumerate(out):
        if isinstance(f, Words):
            texts[f.dialog > 0] += not f.heading
            said = None if f.heading else f
            if f.heading or texts[f.dialog > 0] <= MAX_WORDS:
                words.append(replace(f, after=len(elements)))
            continue
        e = f.element
        by_row = f.row if f.row and f.row.label != e.name else None
        context, beside = (by_row.label, by_row.read_from) if by_row else ("", ())
        if alike[f.section, e.role, e.name] == 1:
            context, beside = context or f.section[1] or titles[f.section[0]], ()
            if e.name:
                previous = f
        elif not context:
            following = out[at + 1] if at + 1 < len(out) else None
            if said:
                context, beside = said.text, said.read_from
            elif previous and previous.section == f.section:
                context = f"after {previous.element.name}"
                beside = ((previous.element.node, previous.element.name),)
            elif isinstance(following, Words) and not following.heading:
                context, beside = f"before {following.text}", following.read_from
        said = None
        elements.append(replace(e, id=int(e.name) if e.name in own else first + len(elements), context=clean(context),
                                beside=tuple(b for b in beside if b[0] != e.node)[:4]))
    return View(elements, words, cut or max(texts.values(), default=0) > MAX_WORDS)
