"""What was asked and what was done about it, for finding out later why something went wrong.

Off unless `keep_log = true` is set. One file a day in ~/.local/state/hyper-dive/log, which only the user can read.
Nothing of it is sent anywhere. `hyperdive log` prints it, and marks what was done more than once."""
from __future__ import annotations

import os
import time
from collections import Counter
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ValidationError

DAYS = 7
LONGEST = 600  # characters of one entry
SHORTEST = 3   # of a password that is looked for: less would be in every other word


class Entry(BaseModel):
    at: datetime
    request: int      # counted since the server was started; 0 is outside of any
    kind: str         # asked, plan, act, note, say, deny, error, time, question, answer, interrupted, result, closed
    text: str = ""


def folder() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "hyper-dive" / "log"


class Journal:
    def __init__(self) -> None:
        self.on = False
        self.request = 0
        self.secrets: set[str] = set()

    def asked(self, goal: str, how: str) -> None:
        self.request += 1
        self.add("asked", f"{goal}  ({how})")

    def add(self, kind: str, text: str = "") -> None:
        if not self.on:
            return
        now = datetime.now()
        line = Entry(at=now, request=self.request, kind=kind, text=self._without_secrets(text)[:LONGEST]).model_dump_json()
        try:
            path = folder() / f"{now:%Y-%m-%d}.jsonl"
            if not path.exists():
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
                f.write(line + "\n")
        except OSError as e:  # a full disk must not stop a request
            print(f"the log could not be written: {e}", flush=True)
            self.on = False

    def tidy(self) -> None:
        """Old ones go, also when nothing new is written down any more."""
        for old in folder().glob("*.jsonl"):
            try:
                if time.time() - old.stat().st_mtime > DAYS * 86400:
                    old.unlink()
            except OSError as e:
                print(f"an old log could not be deleted: {e}", flush=True)

    def _without_secrets(self, text: str) -> str:
        for secret in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(secret, "(hidden)")
        return text

    def hide(self, secret: str) -> None:
        """A password: it is not written down from now on, and taken out where it stands already, as in the request or an answer."""
        if len(secret := secret.strip()) < SHORTEST or secret in self.secrets:
            return
        self.secrets.add(secret)
        path = folder() / f"{datetime.now():%Y-%m-%d}.jsonl"
        if not self.on or not path.exists():
            return
        lines = [e.model_copy(update={"text": self._without_secrets(e.text)}).model_dump_json() for e in _read(path)]
        new = path.with_suffix(".new")
        try:
            with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                f.write("".join(line + "\n" for line in lines))
            new.replace(path)
        except OSError as e:
            print(f"a password could not be taken out of the log: {e}", flush=True)


def _read(path: Path) -> Iterator[Entry]:
    for line in path.read_text().splitlines():
        try:
            yield Entry.model_validate_json(line)
        except ValidationError:  # the computer was turned off in the middle of it
            continue


def entries() -> Iterator[Entry]:
    for path in sorted(folder().glob("*.jsonl")):
        yield from _read(path)


def told(last: int = 20, repeats: bool = False) -> str:
    """The last requests as text, or only those in which something was done more than once."""
    parts: list[list[Entry]] = []
    for e in entries():
        if e.kind == "asked" or not parts:
            parts.append([])
        parts[-1].append(e)
    lines = []
    for part in parts:
        times = Counter(e.text for e in part if e.kind == "act")
        again = {t for t, n in times.items() if n > 1}
        if repeats and not again:
            continue
        lines.append("\n".join([f"{part[0].at:%d %b %H:%M:%S}  {part[0].text if part[0].kind == 'asked' else '(before any request)'}",
                                *(f"  {e.at:%S.%f}"[:-3] + f"  {e.kind:11} {e.text}" + (f"   <- {times[e.text]} times" if e.kind == "act" and e.text in again else "")
                                  for e in part if e.kind != "asked")]))
    return "\n\n".join(lines[-last:]) or "nothing was written down"
