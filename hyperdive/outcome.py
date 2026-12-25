"""What is true on the desktop just before and after an action."""
from __future__ import annotations

from . import guard
from .screen import Element, Screen

NEAR = 24  # pixels: a list that shifted a little is still the same list


def still_there(target: Element, fresh: Screen, old: Screen) -> str:
    """Pages change while we think. "" if what we are about to click is still what was chosen and checked."""
    if (fresh.active.address if fresh.active else "") != (old.active.address if old.active else ""):
        return "a different window came to the front"
    if target.id > 1000:  # seen in a picture; there is nothing to compare with
        return ""
    if fresh.blocked:
        return "a private app came to the front"
    same = [e for e in fresh.elements if (e.role, e.name) == (target.role, target.name)]
    if not any(abs(e.x - target.x) <= NEAR and abs(e.y - target.y) <= NEAR for e in same):
        return "it moved" if same else "it is gone"
    known = {(e.role, e.name) for e in old.elements}
    if cover := next((e for e in fresh.elements if (e.role, e.name) not in known
                      and abs(e.x - target.x) <= NEAR and abs(e.y - target.y) <= NEAR), None):
        return f"“{guard.clean(cover.name)}” appeared over it"
    return ""
