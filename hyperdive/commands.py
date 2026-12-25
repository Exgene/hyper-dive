"""The short line language the planner writes, parsed while it is still streaming."""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import media

ARITY = {
    "click": 1, "double": 1, "right": 1, "focus": 1,   # element or window id
    "scroll": 1, "key": 1, "type": 1, "open": 1, "wait": 1,
    "workspace": 1, "move": 1, "place": 1, "float": 1, "fullscreen": 1, "close": 1,  # windows
    "tap": 1, "see": 0, "media": 1,
    "run": 1,                                           # a command in a visible terminal
    "say": 1, "ask": 1, "done": 0, "look": 0,
}
WINDOW_VERBS = {"focus", "move", "place", "float", "fullscreen", "close"}
CLICKS = {"click", "double", "right"}
READ_ONLY = {"say", "ask", "done", "look", "see", "wait"}
WORKSPACE = re.compile(r"[1-9][0-9]{0,2}|next|previous|last|empty|special")


class CommandError(ValueError):
    pass


@dataclass(frozen=True)
class Command:
    verb: str
    arg: str = ""

    def __str__(self) -> str:
        return f"{self.verb} {self.arg}".strip()

    @property
    def mutates(self) -> bool:
        return self.verb not in READ_ONLY


def parse_line(line: str) -> Command | None:
    line = line.strip()
    if not line or line.startswith(("```", "#")):
        return None
    verb, _, arg = line.partition(" ")
    verb, arg = verb.lower(), arg.strip()
    if verb not in ARITY:
        raise CommandError(f"unknown command: {line[:80]!r}")
    if ARITY[verb] and not arg:
        raise CommandError(f"{verb} needs an argument")
    if verb in CLICKS:
        arg = arg.split()[0].strip("[]")
        if not arg.isdigit():
            raise CommandError(f"{verb} needs an element number, got {arg!r}")
    if verb in {"workspace", "move", "place"}:
        arg = arg.lower().replace(" to workspace ", " ").replace(" to ", " ")
        words = arg.split()
        if len(words) != (1 if verb == "workspace" else 2):
            raise CommandError(f"cannot read {line[:80]!r}")
        if verb == "place" and words[1] not in {"left", "right", "up", "down"}:
            raise CommandError("place needs left, right, up or down")
        if verb != "place" and not WORKSPACE.fullmatch(words[-1]):
            raise CommandError(f"no workspace {words[-1]!r}")
        arg = " ".join(words)
    if verb == "tap":
        words = arg.replace(",", " ").split(maxsplit=2)
        try:
            x, y = float(words[0]), float(words[1])
        except (ValueError, IndexError):
            raise CommandError("tap needs X Y NAME") from None
        if len(words) < 3:
            raise CommandError("tap needs the name of the control")
        arg = f"{x:g} {y:g} {words[2]}"
    if verb == "media":
        arg = " ".join(arg.split())
        try:
            media.parse(arg)
        except ValueError as e:
            raise CommandError(f"media: {e}") from None
    if verb == "type" and re.fullmatch(r'"[^"]+"|“[^”]+”', arg):
        arg = arg[1:-1]  # quoted by the planner, not meant to be typed
    if verb == "open":
        arg = " ".join(arg.split())
    if verb == "scroll" and arg.split()[0] not in {"up", "down"}:
        raise CommandError("scroll needs up or down")
    if verb == "wait":
        try:
            ms = int(arg.removesuffix("ms"))
        except ValueError:
            raise CommandError("wait needs milliseconds") from None
        arg = str(max(0, min(ms, 5000)))
    return Command(verb, arg)


class LineParser:
    """Feed text deltas, get whole commands. A partial line is never returned."""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, text: str) -> list[Command]:
        self._buf += text
        *lines, self._buf = self._buf.split("\n")
        return [c for c in map(parse_line, lines) if c]

    def close(self) -> list[Command]:
        rest, self._buf = self._buf, ""
        command = parse_line(rest)
        return [command] if command else []
