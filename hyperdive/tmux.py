"""What tmux itself says about its keys, windows and panes. See shortcuts.py."""
from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .hands import combo_of
from .types import Window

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


def bindings() -> Iterator[tuple[str, str]]:
    """What to press, and the tmux command that this runs."""
    prefixes = [p for name in ("prefix", "prefix2") for line in _ask("show-options", "-gv", name) if (p := _press(line))][:1]
    lines = [m.groups() for line in _ask("list-keys") if (m := BINDING.match(line))]
    ways = {"root": ""} | ({"prefix": prefixes[0]} if prefixes else {})
    for table, key, command in lines:  # keys that lead to more keys
        if table in ways and (more := re.fullmatch(r"switch-client -T (\S+)", command)) and (combo := _press(key)):
            ways.setdefault(more[1], f"{ways[table]} {combo}".strip())
    for table, key, command in lines:
        if table in ways and (combo := _press(key)) and not command.startswith("switch-client -T"):
            yield f"{ways[table]} {combo}".strip(), command


def state(shown: Client) -> str:
    """Which windows and panes there are. Never what is in them."""
    windows = _ask("list-windows", "-t", f"={shown.session}", "-F",
                   "#{window_index} “#{window_name}”#{?window_active, (in front#{?window_zoomed_flag,#, zoomed,}#, pane #{pane_index} of #{window_panes}),}")
    return f"session “{shown.session}”, windows: {', '.join(windows)}"


def program(shown: Client) -> str:
    """What runs in the pane in front."""
    return next(iter(_ask("display-message", "-p", "-t", f"={shown.session}:", "#{pane_current_command}")), "")
