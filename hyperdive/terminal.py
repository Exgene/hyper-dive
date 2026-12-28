"""What is in front in a terminal: which program, and in which directory. Never what the terminal shows."""
from __future__ import annotations

import functools
from dataclasses import dataclass
from pathlib import Path

from . import files, tmux
from .processes import Process, below
from .screen import clean
from .types import Window

LISTED = 60  # names of a directory


@dataclass(frozen=True)
class Front:
    process: Process
    all: tuple[Process, ...]  # it, and what it has started
    directory: Path
    busy: bool = False

    @property
    def program(self) -> str:
        return self.process.name

    @property
    def waits(self) -> bool:
        """It is a shell that takes the next command, and not one that runs a script."""
        return self.program in _shells() and not self.busy


@functools.lru_cache(maxsize=1)
def _shells() -> frozenset[str]:
    try:
        return frozenset(Path(line).name for line in Path("/etc/shells").read_text().splitlines() if line.startswith("/"))
    except OSError:
        return frozenset({"sh", "bash"})


def front(window: Window | None) -> Front | None:
    if not window:
        return None
    pane = tmux.pane(shown) if (shown := tmux.client(window)) else None
    held = [p for p in below(pane.pid if pane else window.pid) if p.front]
    if pane and not held:  # the shell of the pane itself, as nothing runs in it
        held = [Process(pane.pid, pane.program, True)]
    if not held:
        return None
    process = max(held, key=lambda p: p.used)  # one program can have several windows and tabs; then it is the one that was used last
    # A script, or a program like git, may have started another one that has the keyboard with it, such as an editor.
    with_it = [p for p in below(process.pid) if p.group == (process.group or process.pid) and p.listens]
    process = with_it[-1] if with_it else process
    return Front(process, (process, *below(process.pid)), (pane.directory if pane else None) or process.directory or Path.home(), bool(with_it))


def told(window: Window | None) -> str:
    """For the planner."""
    if not (now := front(window)):
        return ""
    names = files.listed(now.directory)
    more = f" and {len(names) - LISTED} more" if len(names) > LISTED else ""
    opened = [f for f in now.process.files if not now.waits]
    return (f"THE TERMINAL IN FRONT\n{clean(now.program)} has the keyboard"
            + (", a shell that takes commands: type one, then key enter" if now.waits else ", so what is typed goes to it and not to a shell")
            + (f". It was started with {', '.join(files.short(f) for f in opened[:3])}" if opened else "")
            + f"\nIts directory is {files.short(now.directory)}: this is what “here” and “the current directory” mean."
            + (f" In it: {', '.join(clean(n) for n in names[:LISTED])}{more}" if names else ""))
