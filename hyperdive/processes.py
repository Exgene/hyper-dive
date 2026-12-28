"""Which programs run in a terminal, and which of them has the keyboard."""
from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Process:
    pid: int
    name: str    # cut after 15 letters by the kernel
    front: bool  # it has the keyboard of its terminal
    group: int = 0  # those that were started together, as by one line in a shell

    @property
    def directory(self) -> Path | None:
        try:
            return Path(os.readlink(f"/proc/{self.pid}/cwd"))
        except OSError:
            return None

    @property
    def used(self) -> float:
        """When something was typed or shown in its terminal last."""
        try:
            seen = os.stat(f"/proc/{self.pid}/fd/0")
        except OSError:
            return 0.0
        return max(seen.st_atime, seen.st_mtime)

    @property
    def listens(self) -> bool:
        """It gets what is typed. Helpers that a program starts for itself do not."""
        try:
            return os.readlink(f"/proc/{self.pid}/fd/0").startswith(("/dev/pts/", "/dev/tty"))
        except OSError:
            return False

    @property
    def files(self) -> list[Path]:
        """Those it was started with. The rest of its command line may hold secrets, and is not looked at further."""
        try:
            words = Path(f"/proc/{self.pid}/cmdline").read_bytes().split(b"\0")[1:]
        except OSError:
            return []
        at = self.directory or Path("/")
        return [path for word in words if word and not word.startswith(b"-") and (path := at / os.fsdecode(word)).is_file()]


def below(pid: int) -> Iterator[Process]:
    """All that this one has started, the nearest first."""
    children: dict[int, list[Process]] = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            head, _, rest = stat.read_text().rpartition(")")
        except OSError:  # it has just ended
            continue
        own, _, name = head.partition(" (")
        facts = rest.split()  # state, parent, group, session, terminal, group in front
        children.setdefault(int(facts[1]), []).append(Process(int(own), name, facts[2] == facts[5] == own, int(facts[2])))
    waiting = [pid]
    while waiting:
        for process in children.get(waiting.pop(0), []):
            yield process
            waiting.append(process.pid)
