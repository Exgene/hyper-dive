"""The menu bar of the music app. No model is used.

The menus are windows of their own, so this checks the ticks and the submenus that the app itself shows.
"""
from __future__ import annotations

import time

from lab import hands, observe
from hyperdive.screen import Element, Screen, activate, changes, settle, verify
from music_desk import settle_desktop


def find(screen: Screen, name: str, role: str = "") -> Element:
    return next(e for e in screen.elements if e.name.startswith(name) and role in e.role)


def press(name: str, role: str = "") -> Screen:
    """As the agent does it: through the app if it can, else with the pointer."""
    before = observe()
    target = find(before, name, role)
    if not activate(target):
        assert not target.offscreen, f"{name} can be neither activated nor clicked"
        assert not (wrong := verify(target)), f"{name}: {wrong}"
        hands().click(target.x, target.y)
    after = settle(before, 2)
    print(f"{name}: {changes(before, after)[:200]}", flush=True)
    return after


def check(what: str, ok: bool) -> None:
    print(("PASS " if ok else "FAIL ") + what, flush=True)


settle_desktop()
ticked = "on" in find(press("Options", "button"), "Auto Update", "check menu item").states
press("Auto Update")
opened = press("Options", "button")
check("ticking a menu item is seen in the reopened menu", ("on" in find(opened, "Auto Update").states) != ticked)
check("a menu item has no place to click", find(opened, "Auto Update").box is None)
inner = press("Starting page", "menu item")
check("a submenu is listed", any(e.role == "radio menu item" and e.name == "Explore" for e in inner.elements))
for _ in range(2):
    hands().key("escape")
    time.sleep(0.4)
check("a closed menu is gone", not any("menu item" in e.role for e in observe().elements))
home = [e for e in observe().elements if e.name in {"Home", "Explore", "Library", "Play all"} and not e.offscreen]
refused = {e.name: why for e in home if (why := verify(e))}
check(f"{len(home)} visible controls are not refused {refused or ''}", len(home) > 2 and not refused)
