"""The short line language the planner writes, parsed while it is still streaming."""
from __future__ import annotations

import math
import re
import shlex
from dataclasses import dataclass

from . import media

ARITY = {
    "click": 1, "double": 1, "right": 1, "focus": 1,   # element or window id
    "set": 1,                                           # a slider, to a value
    "hover": 1, "drag": 1, "copy": 1,
    "scroll": 1, "key": 1, "type": 1, "open": 1, "wait": 1,
    "workspace": 1, "move": 1, "place": 1, "float": 1, "fullscreen": 1, "close": 1,  # windows
    "tap": 1, "see": 0, "media": 1,
    "web": 1, "tab": 1, "read": 0,                                 # pages and tabs of the user's browser
    "go": 1,                                            # something else that is open in the program in front, or in a terminal
    "file": 1,                                          # in a file dialog: open or save, and which
    "find": 1,                                          # files by their name
    "run": 1,                                           # a command in a visible terminal
    "say": 1, "ask": 1, "done": 0, "look": 0,
    "note": 1, "pick": 1, "picked": 1,                  # only for errands
}
WINDOW_VERBS = {"focus", "move", "place", "float", "fullscreen", "close"}
CLICKS = {"click", "double", "right"}
BY_NUMBER = CLICKS | {"set", "hover", "drag"}  # these name an element of the latest look
READ_ONLY = {"say", "ask", "note", "pick", "picked", "done", "look", "see", "wait", "read", "find"}
TAB = re.compile(r"t[1-9][0-9]{0,2}")
WORKSPACE = re.compile(r"[1-9][0-9]{0,2}|next|previous|last|empty|special")


class CommandError(ValueError):
    pass


@dataclass(frozen=True)
class Command:
    verb: str
    arg: str = ""
    step: str = ""  # "next", "previous" or "copy", if a tab was asked for that way
    aside: bool = False  # a click on a link that opens it in a tab of its own

    def __str__(self) -> str:
        return f"{self.verb} {self.arg}".strip()

    @property
    def within(self) -> str:
        """The window that `go` names, as in "go w4 0:1". Places can have spaces in their names too."""
        return found[1] if self.verb == "go" and (found := re.fullmatch(r"(w\d+) \S.*", self.arg)) else ""

    @property
    def tab(self) -> int | None:
        """Which entry of TABS this is about, counting from 0."""
        about = self.verb in {"tab", "close"} and TAB.fullmatch(self.arg.lower())
        return int(self.arg[1:]) - 1 if about else None

    @property
    def mutates(self) -> bool:
        return self.verb not in READ_ONLY


def _native(command: str) -> str | None:
    """The command of ours that this shell command stands for. It works everywhere and needs no terminal."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    match words:
        case ["xdotool", "key", *flags, combo] if all(f.startswith("--clear") for f in flags): return f"key {combo.lower()}"
        case ["xdg-open", url] if re.match(r"https?://", url): return f"web {url}"
        case ["gtk-launch", app]: return f"open {app}"
        case ["lp" | "lpr", *flags] if all(f.startswith("-") for f in flags): return "key ctrl+p"  # with a file it prints that one
        case ["xclip" | "xsel" | "wl-copy", *_, "<<<", text] | ["wl-copy", text] if not text.startswith("-"): return f"copy {text}"
    return None


def parse_line(line: str) -> Command | None:
    line = line.strip()
    if not line or line.startswith(("```", "#")):
        return None
    verb, _, arg = line.partition(" ")
    verb, arg = verb.lower(), arg.strip()
    if verb not in ARITY:
        raise CommandError(f"unknown command: {line[:80]!r}")
    if ARITY[verb] and not arg:
        raise CommandError(f"{verb} needs an argument" + ("; to empty a field click it, then key ctrl+a, then key backspace" if verb == "type" else ""))
    if verb == "run" and (there := re.fullmatch(r"tmux (?:select-window|switch-client|switchc|selectw) -t ['\"]?=?([^\s'\";]+:[^\s'\";]+)['\"]?", arg)):
        return Command("go", there[1])  # which is what was meant
    if verb == "run" and re.match(r"tmux (send-keys|send|switch-client|select-window|select-pane|attach\S*)\b", arg):
        raise CommandError("a new terminal cannot do that for the one in front: show it with its command from IN THE TERMINALS or KEYS, then type, then key enter")
    if verb == "run" and (ours := _native(arg)):
        return parse_line(ours)
    if verb in CLICKS:
        arg = arg.split()[0].strip("[]")
        if not arg.isdigit():
            raise CommandError(f"{verb} needs an element number, got {arg!r}")
    if verb in {"hover", "pick"} and not (arg := arg.split()[0].strip("[]")).isdigit():
        raise CommandError(f"{verb} needs an element number, got {arg!r}")
    if verb == "drag":
        what, _, onto = arg.partition(" ")
        what, onto = what.strip("[]"), re.sub(r"^(to|onto|into|on) ", "", onto.strip()).strip('"“”[]')
        if not what.isdigit() or not onto:
            raise CommandError("drag needs an element number, and the number or text of what to drop it on")
        arg = f"{what} {onto}"
    if verb == "set":
        number, _, value = arg.replace("%", "").replace(" to ", " ").partition(" ")
        number = number.strip("[]")
        try:
            wanted = float(value)
        except ValueError:
            raise CommandError("set needs an element number and a value") from None
        if not number.isdigit() or not math.isfinite(wanted):
            raise CommandError("set needs an element number and a value")
        arg = f"{number} {wanted:g}"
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
    if verb == "go":
        arg = arg.strip("\"'“”").rstrip(" :.,")
    if verb == "tab" and (link := re.fullmatch(r"open \[?(\d+)\]?", arg.lower())):
        return Command("click", link[1], aside=True)
    if verb == "tab" and not TAB.fullmatch(arg := arg.lower()) and arg not in {"next", "previous", "copy"}:
        raise CommandError("tab needs a number from TABS, such as t2, or next, previous, copy, or open and the number of a link")
    if verb == "file":
        how, _, name = arg.partition(" ")
        name = re.sub(r"^as ", "", name.strip()).strip('"“”')
        if (how := how.lower()) not in {"open", "save"} or not name:
            raise CommandError("file needs open or save, and the name or path of the file")
        arg = f"{how} {name}"
    if verb == "tap":
        words = arg.replace(",", " ").split(maxsplit=2)
        try:
            x, y = float(words[0]), float(words[1])
        except (ValueError, IndexError):
            raise CommandError("tap needs X Y NAME") from None
        if len(words) > 2:
            words[2] = words[2].removeprefix("NAME ")  # models copy the placeholder along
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
    if verb == "type" and not arg.strip(' "“”'):  # it would only wipe what is selected
        raise CommandError("type needs text")
    if verb == "key":
        arg = re.sub(r"(?i)\breturn\b", "enter", " ".join(re.sub(r"(?<=\w)\s*\+\s*(?=\S)", "+", arg).split()))
        arg = " ".join(k if re.fullmatch("[0-9]*[a-z]*[A-Z]{1,2}", k) else k.lower() for k in arg.split())  # in a terminal, G is another key than g
    if verb == "open":
        arg = " ".join(arg.split())
    if verb == "scroll":
        way, *more = arg.lower().split()
        if way == "to" and more:
            return Command(verb, "to " + arg.split(" ", 1)[1].strip().strip('"“”'))
        if way not in {"up", "down", "left", "right", "top", "bottom"}:
            raise CommandError("scroll needs up, down, left, right, top or bottom")
        inside = arg.partition(" in ")[2].strip().strip('"“”[]') or next((w for w in more if w.isdigit()), "")
        arg = " ".join([way, *(["little"] if "little" in more[:2] else []), *(["in", inside] if inside else [])])
    if verb == "wait":
        try:
            ms = int(arg.removesuffix("ms"))
        except ValueError:
            raise CommandError("wait needs milliseconds") from None
        arg = str(max(0, min(ms, 5000)))
    return Command(verb, arg)


def _is_command(line: str, capitals: bool = False) -> bool:
    verb = line.split()[0]
    if (verb.lower() if capitals else verb) not in ARITY:
        return False
    try:
        return parse_line(line) is not None
    except CommandError:
        return False


class LineParser:
    """Feed text deltas, get whole commands. A partial line is never returned."""

    def __init__(self) -> None:
        self._buf = ""
        self._spoken: Command | None = None
        self._over = False  # after done, only its own text counts
        self._capitals = False  # the verbs come as "Say" and "Click". Otherwise a line such as "Open issues: 3" is text

    def feed(self, text: str) -> list[Command]:
        self._buf += text
        *lines, self._buf = self._buf.split("\n")
        return [c for line in lines for c in self._line(line)]

    def close(self) -> list[Command]:
        rest, self._buf = self._buf, ""
        found = self._line(rest)
        spoken, self._spoken = self._spoken, None
        return [*found, spoken] if spoken else found

    def _line(self, line: str) -> list[Command]:
        """What is told to the user may take several lines. It is whole once another command follows, or nothing."""
        words, spoken = line.split(), self._spoken
        if self._over:
            return []
        if spoken and words and spoken.verb == "done" and _is_command(line, self._capitals):
            self._spoken, self._over = None, True
            return [spoken]
        if spoken and words and (spoken.verb == "done" or words[0] not in ARITY and not (self._capitals and _is_command(line, True))):
            if not line.strip().startswith("```"):
                self._spoken = Command(spoken.verb, f"{spoken.arg}\n{line.strip()}".strip())
            return []
        if spoken and not words:
            return []
        self._spoken = None
        command = parse_line(line)
        if command and command.verb in {"say", "ask", "done"}:
            self._spoken, command, self._capitals = command, None, not words[0].islower()
        return [c for c in (spoken, command) if c]
