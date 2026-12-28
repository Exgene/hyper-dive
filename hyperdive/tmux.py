"""What tmux itself says about its keys, windows and panes. See shortcuts.py."""
from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .hands import combo_of
from .types import Window

FRESH = 5.0  # seconds
_known: tuple[float, list[tuple[str, str]], str | None] = 0.0, [], None
BINDING = re.compile(r"bind-key\s+(?:-r\s+)?-T\s+(\S+)\s+(\S+)\s+(.*)")


@dataclass(frozen=True)
class Client:
    """The tmux that a window shows."""
    name: str
    session: str


def _ask(*words: str) -> list[str]:
    try:
        done = subprocess.run(["tmux", *words], capture_output=True, text=True, timeout=1)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return done.stdout.splitlines() if done.returncode == 0 else []


def _runs_in(pid: int, window: int) -> bool:
    while pid > 1 and pid != window:
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            return False
    return pid == window and pid > 1


def client(window: Window | None) -> Client | None:
    """One terminal program can have several windows; then it is the tmux that was used last."""
    if not window:
        return None
    found = [line.split("\t") for line in _ask("list-clients", "-F", "#{client_activity}\t#{client_pid}\t#{client_name}\t#{session_name}")]
    mine = [f for f in found if len(f) == 4 and _runs_in(int(f[1]), window.pid)]
    return Client(*max(mine, key=lambda f: int(f[0]))[2:]) if mine else None


def _press(key: str) -> str:
    return combo_of(re.sub(r"^\\(?=.)", "", key))


def bindings() -> list[tuple[str, str]]:
    """What to press, and the tmux command that this runs. Asked again after a few seconds: they hardly change within one request."""
    global _known
    if not _known[1] or time.monotonic() - _known[0] > FRESH or _known[2] != os.environ.get("TMUX_TMPDIR"):
        _known = time.monotonic(), list(_bindings()), os.environ.get("TMUX_TMPDIR")
    return _known[1]


def _bindings() -> Iterator[tuple[str, str]]:
    # In one go: on a busy computer every start of a program takes its time.
    said = _ask("show-options", "-gv", "prefix", ";", "show-options", "-gv", "prefix2", ";", "list-keys")
    prefixes = [p for line in said[:2] if (p := _press(line))][:1]
    lines = [m.groups() for line in said if (m := BINDING.match(line))]
    ways = {"root": ""} | ({"prefix": prefixes[0]} if prefixes else {})
    for table, key, command in lines:  # keys that lead to more keys
        if table in ways and (more := re.fullmatch(r"switch-client -T (\S+)", command)) and (combo := _press(key)):
            ways.setdefault(more[1], f"{ways[table]} {combo}".strip())
    for table, key, command in lines:
        if table in ways and (combo := _press(key)) and not command.startswith("switch-client -T"):
            yield f"{ways[table]} {combo}".strip(), command


@dataclass(frozen=True)
class Pane:
    """The part of it that has the keyboard."""
    pid: int  # of its first program, mostly a shell
    program: str
    directory: Path


def pane(shown: Client) -> Pane | None:
    said = next(iter(_ask("display-message", "-p", "-t", f"={shown.session}:", "#{pane_pid}\t#{pane_current_command}\t#{pane_current_path}")), "").split("\t")
    return Pane(int(said[0]), said[1], Path(said[2])) if len(said) == 3 and said[0].isdigit() and said[2] else None


def run(shown: Client, command: list[str], directory: Path) -> None:
    """In a window (its tab) of its own, beside what is in front."""
    done = subprocess.run(["tmux", "new-window", "-t", f"={shown.session}:", "-c", str(directory), *command], capture_output=True, text=True, timeout=3)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or "tmux opened no window")


def state(shown: Client) -> str:
    """Which windows and panes there are. Never what is in them."""
    windows = _ask("list-windows", "-t", f"={shown.session}", "-F",
                   "#{window_index} “#{window_name}”#{?window_active, (in front#{?window_zoomed_flag,#, zoomed,}#, pane #{pane_index} of #{window_panes}),}")
    return f"session “{shown.session}”, windows (its tabs): {', '.join(windows)}"


def places(shown: Client) -> dict[str, str]:
    """Every window of every session, and what runs there."""
    found = (line.split("\t") for line in _ask("list-windows", "-a", "-F", "#{session_name}\t#{window_index}\t#{window_active}\t#{window_name}\t#{pane_current_command}"))
    return {f"{f[0]}:{f[1]}": (f[3] if f[3] == f[4] else f"{f[3]}, running {f[4]}") + (", in front now" if f[0] == shown.session and f[2] == "1" else "")
            for f in found if len(f) == 5}


def go(shown: Client, place: str) -> None:
    done = subprocess.run(["tmux", "switch-client", "-c", shown.name, "-t", f"={place}"], capture_output=True, text=True, timeout=2)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or f"no {place}")


def where(shown: Client, text: str) -> str:
    """Where a text that we typed ourselves stands last, and where the cursor is. Empty if it is not to be seen.
    What else the terminal shows is looked through here and goes nowhere."""
    at = f"={shown.session}:"
    needle = "".join(text.split())[:24]
    rows = ["".join(line.split()) for line in _ask("capture-pane", "-p", "-J", "-t", at)]
    row = max((i for i, line in enumerate(rows) if needle and needle in line), default=-1)
    cursor = _ask("display-message", "-p", "-t", at, "#{pane_id} #{cursor_x},#{cursor_y} #{history_size}")
    return f"{row} {cursor[0]} {sum(needle in line for line in rows)}" if row >= 0 and cursor else ""


def program(shown: Client) -> str:
    """What runs in the pane in front."""
    return next(iter(_ask("display-message", "-p", "-t", f"={shown.session}:", "#{pane_current_command}")), "")
