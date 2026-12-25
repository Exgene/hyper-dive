"""The short line language the planner writes, parsed while it is still streaming."""
from __future__ import annotations

from dataclasses import dataclass

ARITY = {
    "click": 1, "double": 1, "right": 1, "focus": 1,   # element or window id
    "scroll": 1, "key": 1, "type": 1, "open": 1, "wait": 1,
    "say": 1, "ask": 1, "done": 0, "look": 0,
}
READ_ONLY = {"say", "ask", "done", "look", "wait"}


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
    if verb in {"click", "double", "right"}:
        arg = arg.split()[0].strip("[]")
        if not arg.isdigit():
            raise CommandError(f"{verb} needs an element number, got {arg!r}")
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
