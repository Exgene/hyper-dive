"""A second pair of eyes for the music tests.

It reads the app through libatspi and shares no code with hyperdive.screen, so a mistake there
cannot hide itself. It is slow, which is fine for checks. Import only inside the lab.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib  # noqa: E402

STATES = {Atspi.StateType.PRESSED: "pressed", Atspi.StateType.CHECKED: "checked",
          Atspi.StateType.SELECTED: "selected", Atspi.StateType.EXPANDED: "expanded",
          Atspi.StateType.FOCUSED: "focused"}


@dataclass(frozen=True)
class Seen:
    role: str
    name: str
    states: frozenset[str]
    value: float | None = None


def _app() -> Atspi.Accessible | None:
    desktop = Atspi.get_desktop(0)
    apps = [desktop.get_child_at_index(i) for i in range(desktop.get_child_count())]
    return next((a for a in apps if a and "youtube" in (a.get_name() or "").lower()), None)


def _walk(node: Atspi.Accessible, left: list[int], hidden: bool) -> Iterator[Atspi.Accessible]:
    if left[0] <= 0:
        return
    left[0] -= 1
    yield node
    for i in range(min(node.get_child_count(), 300)):
        try:
            child = node.get_child_at_index(i)
            if child and (hidden or child.get_state_set().contains(Atspi.StateType.SHOWING)):
                yield from _walk(child, left, hidden)
        except GLib.Error:
            continue  # it vanished while we looked


def look(hidden: bool = False, limit: int = 4000) -> list[Seen]:
    """Everything with a name that is showing; with `hidden`, also what is scrolled out of view."""
    app = _app()
    if not app:
        return []
    app.clear_cache()
    seen: list[Seen] = []
    for node in _walk(app, [limit], True) if hidden else _shown(app, limit):
        try:
            role, name = node.get_role_name(), " ".join((node.get_name() or "").split())
            if not name and role != "slider":
                continue
            states = node.get_state_set()
            seen.append(Seen(role, name, frozenset(v for k, v in STATES.items() if states.contains(k)), _level(node) if role == "slider" else None))
        except GLib.Error:
            continue
    return seen


def _shown(app: Atspi.Accessible, limit: int) -> Iterator[Atspi.Accessible]:
    left = [limit]
    for i in range(app.get_child_count()):  # the frames themselves do not always say they are showing
        if frame := app.get_child_at_index(i):
            yield from _walk(frame, left, False)


def _level(slider: Atspi.Accessible) -> float | None:
    """From the page's own attributes: asking the Value interface can crash Chromium."""
    text = (slider.get_attributes() or {}).get("valuetext", "").strip().rstrip("%")
    return float(text) if text.replace(".", "", 1).isdecimal() else None


def named(part: str, role: str = "", seen: list[Seen] | None = None) -> list[Seen]:
    part = part.casefold()
    return [s for s in (look() if seen is None else seen) if part in s.name.casefold() and role in s.role]
