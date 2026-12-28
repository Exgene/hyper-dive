"""The keys that the user has set in the program in front. Planners know only the usual ones, which then do something else.

Each source reads them where the program itself keeps them, whenever they are needed, so a change counts at once.
Adding a program takes no code if it has a line for each key. Describe it in ~/.config/hyper-dive/shortcuts.toml:

    [Helix]
    runs = "hx"                               # a program in a terminal; or window = "...", the class of its windows
    file = "~/.config/helix/keys.txt"         # or command = ["some-program", "--list-keys"]
    line = '^(?P<keys>\\S+) = (?P<does>.+)$'   # a regular expression; may also have (?P<when>...)
    between = " "                             # what stands between keys that are pressed one after another
    prefix = ""                               # what is pressed before each of them
    all = false                               # true: the usual keys do not work any more

For anything else write a function like those below, and add it to SOURCES."""
from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import tomllib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import editors, files, terminal, tmux
from .hands import combo_of, key_names
from .processes import below
from .types import Window

type Press = Callable[[list[str]], None]
MOST, LONGEST = 130, 70  # keys, and characters of what one does


@dataclass(frozen=True)
class Shortcut:
    press: str      # as after `key`: ctrl+s c
    does: str       # in the program's own words
    when: str = ""


@dataclass(frozen=True)
class Own:
    program: str
    keys: tuple[Shortcut, ...]
    all_of_them: bool = False   # otherwise only what the user has changed; the usual ones still work
    state: str = ""             # what it shows, if it tells
    places: Callable[[], dict[str, str]] = dict              # what else it has open: how to name it for `go`, and what it is
    go: Callable[[str], None] | None = None                 # show one of them
    where: Callable[[str], str] = lambda text: ""            # a mark of where this text of ours stands; changes when it is entered
    how: str = ""                                            # what else has to be known to use it
    text: str = ""                                           # which file and version of it is there; another one after each edit
    error: str = ""                                          # what it complained about last
    send: Callable[[str, Press], None] | None = None         # type a command of its own; pasted, it would be text
    read: Callable[[str], str] | None = None                 # the lines of what it has open that mention something, or those in front
    run: Callable[[list[str], Path], None] | None = None     # start a program beside it


def _config() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _presses(keys: str, between: str = " ") -> str:
    """Several keys, one after another. Empty if one of them cannot be pressed."""
    found = [combo_of(k) for k in keys.split(between) if k]
    return " ".join(found) if found and all(found) else ""


def _shortcuts(pairs: Iterator[tuple[str, str, str]]) -> tuple[Shortcut, ...]:
    return tuple(Shortcut(press, does, when) for press, does, when in pairs if press)


# --- Sources -------------------------------------------------------------------------------------

def _tmux(window: Window) -> Own | None:
    shown = tmux.client(window)
    keys = _shortcuts((press, does, "") for press, does in tmux.bindings()) if shown else ()
    return Own("tmux", keys, True, tmux.state(shown), lambda: tmux.places(shown), lambda place: tmux.go(shown, place),
               lambda text: tmux.where(shown, text), run=lambda command, directory: tmux.run(shown, command, directory)) if shown and keys else None


EDITING = ("type with a text that begins with : / or ? gives it a command, such as type :e notes.md or type :%s/old/new/g, and then key enter. type with any other text writes it where the cursor is. "
           "Its keys go with key, several in a row with a single command, such as key g g or key 5 G. To write, first use a key that starts it, such as key i or key o. read shows the text with line numbers, read WORDS the lines with these words. "
           "Files are given as seen from its directory.")


def _editor(window: Window) -> Own | None:
    from .guard import is_terminal  # it needs this module itself
    now = terminal.front(window) if is_terminal(window) else None
    return (_neovim(now) or _vim(now)) if now else None


def _neovim(now: terminal.Front) -> Own | None:
    if not (socket := editors.socket(now)):
        return None
    if not (it := editors.neovim(socket)):
        return Own("Neovim", (), state="a command that waits for its next key, or a message that waits for key enter. key esc gives it up")

    def read(about: str) -> str:
        if it.file and not it.kind and editors.private(Path(it.file)):
            raise RuntimeError("this file is private: only you may read it, or git leaves it out")
        return editors.parts(editors.neovim_text(socket), about, it.line)

    def send(text: str, press: Press) -> None:
        editors.neovim_send(socket, text)
    return Own("Neovim", _shortcuts(iter(editors.neovim_keys(it))), state=it.told(), text="" if it.kind else f"{it.lines} lines, version {it.tick} of {it.file}", how=EDITING, error=it.error, read=read,
               send=send)


def _vim(now: terminal.Front) -> Own | None:
    if not (program := next((p.name for p in now.all if p.name in {"vim", "vi", "vimx", "view"}), "")):
        return None
    opened = editors.vim_files(now)

    def read(about: str) -> str:
        if not opened or editors.private(opened[0]):
            raise RuntimeError("it does not tell which file it shows" if not opened else "this file is private: only you may read it, or git leaves it out")
        return editors.parts(opened[0].read_text(errors="replace"), about)
    return Own("Vim", _shortcuts(iter(editors.vim_keys(program))), state=editors.vim_told(now, opened),
               how=EDITING, read=read, send=editors.vim_send)


def _ghostty(window: Window) -> Own | None:
    if "ghostty" not in window.app.casefold():
        return None
    files = [f for f in ((_config() / "ghostty").glob("config*")) if f.is_file()]
    return Own("Ghostty", _ghostty_keys(tuple(sorted((str(f), f.stat().st_mtime_ns) for f in files))))


@functools.lru_cache(maxsize=1)
def _ghostty_keys(_files: tuple[tuple[str, int], ...]) -> tuple[Shortcut, ...]:
    def listed(*more: str) -> set[str]:
        done = subprocess.run(["ghostty", "+list-keybinds", "--plain", *more], capture_output=True, text=True, timeout=3)
        return set(done.stdout.splitlines()) if done.returncode == 0 else set()
    try:
        changed = listed() - listed("--default")
    except (OSError, subprocess.TimeoutExpired):
        return ()
    lines = (re.sub(r"^keybind = (?:\w+:)*", "", line) for line in sorted(changed))
    return _shortcuts((_presses(m[1], ">"), m[2], "") for line in lines if (m := re.fullmatch(r"(.+?[^=]|.*=)=(.+)", line)))


def _kitty(window: Window) -> Own | None:
    if window.app.casefold() != "kitty":
        return None
    try:
        lines = (_config() / "kitty" / "kitty.conf").read_text().splitlines()
    except OSError:
        return None
    held = next((line.split()[1] for line in reversed(lines) if re.match(r"kitty_mod\s+\S", line)), "ctrl+shift")
    found = (re.fullmatch(r"map\s+(?:--\S+\s+)*(\S+)\s+(.+)", line.strip()) for line in lines)
    return Own("kitty", _shortcuts((_presses(m[1].replace("kitty_mod", held), ">"), m[2], "") for m in found if m))


def _vscode(window: Window) -> Own | None:
    """VS Code and all that is made from it keep them in a folder with their own name."""
    name = re.sub(r"[^a-z]", "", window.app.casefold())
    for file in _config().glob("*/User/keybindings.json"):
        folder = re.sub(r"[^a-z]", "", file.parts[-3].casefold())
        if folder and (folder == name or folder in {"code", "codeoss"} and name in {"code", "codeoss", "codeurlhandler"}):
            rows, found = _json(file), list[tuple[str, str, str]]()
            for r in (rows if isinstance(rows, list) else []):
                if isinstance(r, dict):
                    press, does = _presses(str(r.get("key", ""))), str(r.get("command", ""))
                    if does.startswith("-"):  # takes that one away again
                        found = [f for f in found if f[1] != does[1:] or press and f[0] != press]
                    else:
                        found.append((press, does, str(r.get("when", ""))))
            return Own(file.parts[-3], _shortcuts(iter(found)))
    return None


def _zed(window: Window) -> Own | None:
    if "zed" not in re.split(r"\W", window.app.casefold()):
        return None
    blocks = _json(_config() / "zed" / "keymap.json")

    def pairs() -> Iterator[tuple[str, str, str]]:
        for block in blocks if isinstance(blocks, list) else []:
            for keys, does in (block.get("bindings") or {}).items() if isinstance(block, dict) else ():
                yield _presses(keys), str(does[0] if isinstance(does, list) and does else does), str(block.get("context", ""))
    return Own("Zed", _shortcuts(pairs()))


type Json = dict[str, "Json"] | list["Json"] | str | int | float | bool | None


def _json(file: Path) -> Json:
    """With the comments and last commas that people leave in their settings."""
    string = r'("(?:[^"\\]|\\.)*")'
    try:
        text = re.sub(string + r"|//[^\n]*|/\*.*?\*/", lambda m: m[1] or "", file.read_text(), flags=re.DOTALL)
        return json.loads(re.sub(string + r"|,(?=\s*[\]}])", lambda m: m[1] or "", text))
    except (OSError, ValueError):
        return None


class Described(BaseModel):
    """A program that the user has told us about, in shortcuts.toml."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    window: str = ""
    runs: str = ""
    file: str = ""
    command: tuple[str, ...] = ()
    line: re.Pattern[str]
    between: str = Field(" ", min_length=1)
    prefix: str = ""
    all: bool = False

    @model_validator(mode="after")
    def _complete(self) -> Described:
        if bool(self.window) == bool(self.runs) or bool(self.file) == bool(self.command):
            raise ValueError("it needs either window or runs, and either file or command")
        if not {"keys", "does"} <= self.line.groupindex.keys():
            raise ValueError("line needs (?P<keys>...) and (?P<does>...)")
        return self

    def fits(self, window: Window) -> bool:
        return window.app.casefold() == self.window.casefold() if self.window else runs(self.runs, window)

    def text(self) -> str:
        if self.file:
            return Path(os.path.expandvars(os.path.expanduser(self.file))).read_text()
        return subprocess.run(self.command, capture_output=True, text=True, timeout=1).stdout

    def keys(self) -> tuple[Shortcut, ...]:
        first = f"{_presses(self.prefix)} " if self.prefix else ""
        found = (m.groupdict() for m in map(self.line.search, self.text().splitlines()) if m)
        return _shortcuts(((press := _presses(m["keys"], self.between)) and first + press, m["does"], m.get("when") or "") for m in found)


def runs(name: str, window: Window) -> bool:
    """Whether a program of this name runs in a terminal window. The kernel cuts names after 15 letters, and tmux does not."""
    return bool({name, name[:15]} & programs_in(window))


def programs_in(window: Window) -> set[str]:
    """What runs in a terminal window, also inside tmux."""
    found = {p.name for p in below(window.pid)}
    return found | ({tmux.program(shown)} if (shown := tmux.client(window)) else set())


def _in_front(window: Window) -> list[str]:
    """The program that has the keyboard on each terminal of this window. Never what it shows."""
    return [p.name for p in below(window.pid) if p.front]


@dataclass(frozen=True)
class Inside:
    """A program in a terminal, and what `go` needs to show it. Empty if it is in front in its window."""
    program: str
    place: str = ""
    within: str = ""  # what divides the terminal into such places


def running(windows: Sequence[Window]) -> dict[str, list[Inside]]:
    """What runs in each of these terminals, by the address of the window. A title seldom says it."""
    found = {}
    for window in windows:
        shown = tmux.client(window)
        inside = [Inside(what, place, "tmux") for place, what in list(tmux.places(shown).items())[:MOST]] if shown else []
        inside += [Inside(name) for name in dict.fromkeys(_in_front(window)) if not name.startswith("tmux")]
        if inside:
            found[window.address] = inside
    return found


def _described(window: Window) -> list[Own]:
    path = _config() / "hyper-dive" / "shortcuts.toml"
    try:
        tables = tomllib.loads(path.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        print(f"{path} could not be read: {e}", flush=True)
        return []
    found = []
    for name, table in tables.items():  # a mistake in one leaves the others working
        try:
            known = Described.model_validate(table)
            if known.fits(window):
                found.append(Own(name, known.keys(), known.all))
        except (ValidationError, OSError, subprocess.TimeoutExpired) as e:
            print(f"{path}: {name} is not used: {e}", flush=True)
    return found


SOURCES: tuple[Callable[[Window], Own | None], ...] = (_editor, _tmux, _ghostty, _kitty, _vscode, _zed)  # the innermost program first


# --- For the rest of hyper-dive --------------------------------------------------------------------

def of(window: Window | None) -> list[Own]:
    if not window:
        return []
    return [own for own in (*_described(window), *(source(window) for source in SOURCES)) if own and (own.keys or own.state)]


def told(window: Window | None) -> str:
    """For the planner."""
    parts = []
    for own in of(window):
        rest = "Its usual keys do not work, only these" if own.all_of_them else "The user has set these keys, which count more than the usual ones"
        parts.append(f"{'KEYS OF ' if own.keys else ''}{own.program}{f', which shows {own.state}' if own.state else ''}\n"
                     + (f"{own.how}\n" if own.how else "")
                     + (f"{rest}. Press several in a row with a single command, such as key ctrl+a c.\n" if own.keys else "")
                     + ("What is open there; one of these commands shows it here:\n" + "\n".join(f"go {name}    ({what})" for name, what in list(own.places().items())[:MOST]) + "\n" if own.go and own.places() else "")
                     + "\n".join(f"key {k.press}: {k.does[:LONGEST]}{f' (when {k.when[:LONGEST]})' if k.when else ''}" for k in own.keys[:MOST]))
    return "\n\n".join(parts)


def _same(one: str, other: str) -> bool:
    """% and shift+5 are the same key."""
    try:
        return [{*key_names(k)} for k in one.split()] == [{*key_names(k)} for k in other.split()]
    except ValueError:
        return False


def meaning(window: Window | None, press: str) -> str:
    """What the user reads before allowing it."""
    return next((f"in {own.program}: {k.does[:LONGEST]}" for own in of(window) for k in own.keys if _same(k.press, press)), "")


def state(window: Window | None) -> str:
    return "; ".join(f"{own.program}: {own.state}" for own in of(window) if own.state)


def inside(window: Window | None) -> str:
    """What the program in front, if it can be given commands, shows."""
    return next((f"{own.program}: {own.state}" for own in of(window) if own.send), "")


def text(window: Window | None) -> str:
    return next((own.text for own in of(window) if own.text), "")


def error(window: Window | None) -> str:
    return next((own.error for own in of(window) if own.error), "")


def send(window: Window | None, text: str, press: Press) -> bool:
    """Give the program in front a command of its own. False: this text is to be pasted like any other."""
    keys = bool(editors.KEYS.fullmatch(text))
    if not keys and text[:1] not in {":", "/", "?"} or not (now := terminal.front(window)) or now.waits:
        return False
    if own := next((own for own in of(window) if own.send), None):
        if not keys and text[0] != ":" and "in insert mode" in own.state:
            return False
        own.send(text, press)
        return True
    if keys or not editors.COMMAND.match(text):
        return False
    press([combo_of(":")])  # whatever it is, a key is no pasted text. The rest can only go to where this has led
    return False


def only_moves(window: Window | None, press: str) -> bool:
    """Whether this moves the cursor in an editor and does nothing else. Not if the user has given the key another meaning."""
    return bool(editors.MOVES.fullmatch(press)) and any(own.send and "in normal mode" in own.state for own in of(window)) and not meaning(window, press)


def takes_text(window: Window | None) -> bool:
    """Whether a text can be written there now. In normal mode each letter would be a command."""
    return not any(own.send and "in normal mode" in own.state for own in of(window))


def read(window: Window | None, about: str) -> str:
    if not (own := next((own for own in of(window) if own.read), None)):
        raise RuntimeError("this window is not for reading")
    return own.read(about)


def runner(window: Window | None) -> Callable[[list[str], Path], None] | None:
    return next((own.run for own in of(window) if own.run), None)


def has(window: Window | None, place: str) -> bool:
    return any(place in own.places() for own in of(window))


def shows(window: Window | None, place: str) -> bool:
    return any(own.places().get(place, "").endswith(", in front now") for own in of(window))


def go(window: Window | None, place: str) -> str:
    """Show it, and say what it is."""
    for own in of(window):
        if own.go and (what := own.places().get(place)):
            own.go(place)
            return f"{own.program} shows {place} now: {what.removesuffix(', in front now')}"
    raise RuntimeError(f"nothing here is called {place}")


def front(window: Window | None) -> str:
    return next((f"{own.program} {name}, {what.removesuffix(', in front now')}" for own in of(window) for name, what in own.places().items() if what.endswith(", in front now")), "")


def where(window: Window | None, text: str) -> str:
    return next((at for own in of(window) if (at := own.where(text))), "")
