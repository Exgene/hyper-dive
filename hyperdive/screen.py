"""Describe the screen as numbered text, because the planner cannot see images.

observe() blocks on D-Bus (usually well under 30 ms, at most about MAX_SECONDS). It may be
called from any thread, one call runs at a time; from asyncio use asyncio.to_thread(observe).

Chromium browsers and Electron apps list nothing unless they were STARTED with
ACCESSIBILITY_ENABLED=1 and --force-renderer-accessibility. Neither can be turned on later.
"""
from __future__ import annotations

import functools
import re
import threading
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, NamedTuple

from . import hypr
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
             33: "menu", 35: "menu item", 37: "page tab", 40: "password text", 43: "button",
             44: "radio button", 45: "radio menu item", 51: "slider", 52: "spin button",
             56: "table cell", 60: "terminal", 61: "text", 62: "toggle button", 79: "entry",
             88: "link", 91: "tree item", 129: "menu button", 130: "switch"}
NAMELESS_OK = {"entry", "text", "password text"}
WEB_PAGE = 95
ACTIVE, SHOWING = 1 << 1, 1 << 25
MAX_ELEMENTS, MAX_NODES, MAX_SECONDS = 120, 3000, 0.6


@dataclass(frozen=True)
class Element:
    id: int
    role: str
    name: str
    x: int
    y: int


@dataclass
class Screen:
    windows: list[Window]
    elements: list[Element] = field(default_factory=list)
    blocked: bool = False
    truncated: bool = False
    workspaces: list[Workspace] = field(default_factory=list)
    spotted: list[Element] = field(default_factory=list)  # found by looking at a picture, not listed by the app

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
        lines += [f"[{e.id}] {e.role}: {e.name}" for e in self.elements]
        if not self.elements:
            lines.append("(none readable: this app exposes no accessible controls)")
        if self.truncated:
            lines.append("(list cut short)")
        return "\n".join(lines)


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
    return "\n".join(f"{i} ({n})" for i, n in sorted(found.items()) if not _private(i))


def observe(active: str | None = None) -> Screen:
    """Read the screen. Pass the active window if our own popup currently has the keyboard."""
    all_windows = hypr.windows(active)
    screen = Screen([w for w in all_windows if not is_blocked(w)], workspaces=hypr.workspaces())
    front = next((w for w in all_windows if w.active), None)
    if front and is_blocked(front):
        screen.blocked = True
    elif front:
        screen.elements, screen.truncated = _tree().read(front, alone=sum(w.pid == front.pid for w in all_windows) == 1)
    return screen


# --- accessibility tree -----------------------------------------------------------------------

class Node(NamedTuple):
    """An accessible object: the app's bus name and the object's path."""
    bus: str
    path: str


class Box(NamedTuple):
    x: int
    y: int
    width: int
    height: int


class Branch(NamedTuple):
    role: int
    children: list[Node]


class Call(NamedTuple):
    node: Node
    interface: str
    method: str
    args: GLib.Variant | None = None


@dataclass(frozen=True)
class Control:
    node: Node
    role: str
    name: str
    box: Box
    scale: float = 1.0  # divide its position by this to get desktop pixels


ACCESSIBLE, COMPONENT = "org.a11y.atspi.Accessible", "org.a11y.atspi.Component"
COLLECTION, PROPERTIES = "org.a11y.atspi.Collection", "org.freedesktop.DBus.Properties"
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

    def read(self, window: Window, alone: bool = True) -> tuple[list[Element], bool]:
        try:
            from gi.repository import GLib
        except ImportError:
            return [], False
        with self.lock:
            self.deadline = time.monotonic() + MAX_SECONDS
            self.context = self.context or GLib.MainContext.new()
            self.context.push_thread_default()  # answers arrive here, on whichever thread called
            try:
                if self.bus is None or self.bus.is_closed():
                    self._connect()
                frame = self._frame(window, alone)
                return self._elements(window, *frame) if frame else ([], False)
            except GLib.Error:
                return [], False
            finally:
                self.context.pop_thread_default()

    def _connect(self) -> None:
        from gi.repository import Gio, GLib
        session = Gio.bus_get_sync(Gio.BusType.SESSION)
        address = session.call_sync("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", None,
                                    GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]
        flags = Gio.DBusConnectionFlags
        self.bus = Gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        self.pids.clear()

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
        mine = [n for n in found if self.pids.get(n.bus) == window.pid]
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
            known = [k for k in known if k[2] & ACTIVE]
        # Still unclear: better no controls than clicking at another window's positions.
        return (known[0][0], known[0][3]) if len(known) == 1 else None

    def _elements(self, window: Window, frame: Node, size: Box) -> tuple[list[Element], bool]:
        nodes = self._search(frame)
        if nodes is None:
            nodes = self._browse(frame)
        controls = self._describe(nodes, frame, _scale(size, window))
        out: list[Element] = []
        taken: set[tuple[str, int, int]] = set()  # GTK wraps some buttons in a second one
        for c in controls:
            x = round((c.box.x + c.box.width / 2) / c.scale)
            y = round((c.box.y + c.box.height / 2) / c.scale)
            if (c.box.width > 0 and c.box.height > 0 and 0 <= x < window.width and 0 <= y < window.height
                    and (c.name or c.role in NAMELESS_OK) and (c.name, x, y) not in taken):
                taken.add((c.name, x, y))
                out.append(Element(len(out) + 1, c.role, c.name, window.x + x, window.y + y))
        return out[:MAX_ELEMENTS], len(nodes) > MAX_ELEMENTS or time.monotonic() > self.deadline

    def _search(self, frame: Node) -> list[Node] | None:
        """Let the app itself find its visible controls. None if it cannot (GTK 4)."""
        from gi.repository import GLib
        bits = [0] * 5
        for r in (*CLICKABLE, WEB_PAGE):
            bits[r // 32] |= 1 << r % 32
        signed = [b - (1 << 32) if b >> 31 else b for b in bits]
        ALL, ANY, IN_ORDER = 1, 2, 1
        rule = ([SHOWING, 0], ALL, {}, ALL, signed, ANY, [], ALL, False)
        found = self._ask([Call(frame, COLLECTION, "GetMatches", GLib.Variant(
            "((aiia{ss}iaiiasib)uib)", (rule, IN_ORDER, MAX_ELEMENTS + 1, True)))])[0]
        return None if found is None else [Node(*n) for n in found]

    def _browse(self, frame: Node) -> list[Node]:
        """Visible controls in reading order, searching on our side."""
        branches, unknown = self._cached(frame)
        branches |= self._walk(unknown, branches)
        found: list[Node] = []
        stack = [frame]
        while stack and len(found) <= MAX_ELEMENTS:
            branch = branches.get(node := stack.pop())
            if branch:
                stack += branch.children[::-1]
                if branch.role in CLICKABLE:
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
        unknown = [n for n, (_, count) in shown.items() if len(branches[n].children) != count]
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

    def _describe(self, nodes: list[Node], frame: Node, scale: float) -> list[Control]:
        from gi.repository import GLib
        facts = self._ask([q for n in nodes for q in (_name(n), Call(n, ACCESSIBLE, "GetRole"), _box(n))])
        controls: list[Control] = []
        pages: list[tuple[Node, Box]] = []
        for i, n in enumerate(nodes):
            name, role, box = facts[3 * i:3 * i + 3]
            if role == WEB_PAGE and box:
                pages.append((n, Box(*box)))
            elif role in CLICKABLE and box:
                controls.append(Control(n, CLICKABLE[role], clean(name), Box(*box), scale))
        nameless = [c for c in controls if not c.name]
        hints = dict(zip((c.node for c in nameless), self._ask([Call(
            c.node, PROPERTIES, "Get", GLib.Variant("(ss)", (ACCESSIBLE, "Description"))) for c in nameless])))
        controls = [replace(c, name=clean(hints[c.node] or "")) if c.node in hints else c for c in controls]
        for node, box in pages:
            controls = self._fix_page(node, box, controls)
        return controls

    def _fix_page(self, page: Node, box: Box, controls: list[Control]) -> list[Control]:
        """Chromium gives web content in physical pixels but its own toolbar in logical ones.

        The view holding the page is measured both ways, which gives the exact ratio.
        """
        from gi.repository import GLib
        parent = self._ask([Call(page, PROPERTIES, "Get", GLib.Variant("(ss)", (ACCESSIBLE, "Parent")))])[0]
        around = self._ask([_box(Node(*parent))])[0] if parent and parent[1] != NO_NODE else None
        ratio = _ratio(box, Box(*around)) if around else 1.0
        if ratio == 1.0:
            return controls
        # Only web content carries an HTML tag; asking for that is far cheaper than a second search.
        facts = self._ask([Call(c.node, ACCESSIBLE, "GetAttributes") for c in controls])
        return [replace(c, scale=ratio) if f and "tag" in f else c for c, f in zip(controls, facts)]


def _name(n: Node) -> Call:
    from gi.repository import GLib
    return Call(n, PROPERTIES, "Get", GLib.Variant("(ss)", (ACCESSIBLE, "Name")))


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
