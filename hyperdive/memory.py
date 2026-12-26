"""What worked before, kept on this computer: the plan for a request, and the program that played a page.

Nothing here is trusted more than when it was new: a kept program runs with the same limits, and the page is judged again.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError

DAYS = 30          # sites change
PLANS, PROGRAMS = 40, 100


class Part(BaseModel):
    title: str = Field(max_length=200)
    goal: str = Field(max_length=600)
    how: str = Field("", max_length=1500)
    done_when: str = Field("", max_length=600)
    address: str = Field("", max_length=300)
    fast: bool = False  # a game or drill: played by a program, not by asking a model before every click


class Program(BaseModel):
    source: str = Field(max_length=20_000)
    place: tuple[int, int, int, int]  # of the page on the screen: programs often have positions in them
    at: float = 0.0


class KeptPlan(BaseModel):
    goal: str
    parts: list[Part] = Field(min_length=1)
    at: float


class Kept(BaseModel):
    plans: list[KeptPlan] = []  # the latest one last
    programs: dict[str, Program] = {}


def page_of(address: str) -> str:
    """"" for an address with more than a path, which may be private or stand for only one visit."""
    try:
        parts = urlsplit(address)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.query or parts.fragment or "@" in parts.netloc:
        return ""
    return parts.netloc.lower().removeprefix("www.") + parts.path.rstrip("/")


def _words(goal: str) -> list[str]:
    return [w for word in goal.casefold().split() if (w := word.strip(".,!?;:।\"'“”"))]


class Memory:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "hyper-dive" / "learned.json"

    def _read(self) -> Kept:
        try:
            kept = Kept.model_validate_json(self.path.read_bytes())
        except (OSError, ValidationError):  # as good as new
            return Kept()
        oldest = time.time() - DAYS * 86400
        return Kept(plans=[p for p in kept.plans if p.at > oldest], programs={k: p for k, p in kept.programs.items() if p.at > oldest})

    def _write(self, kept: Kept) -> None:
        kept.plans = kept.plans[-PLANS:]
        kept.programs = dict(sorted(kept.programs.items(), key=lambda p: p[1].at)[-PROGRAMS:])
        new = self.path.with_suffix(".new")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                f.write(kept.model_dump_json())
            new.replace(self.path)
        except OSError as e:
            print(f"could not remember this: {e}", flush=True)

    def plans(self) -> list[KeptPlan]:
        """The latest one first."""
        return self._read().plans[::-1]

    def plan(self, goal: str) -> KeptPlan | None:
        return next((p for p in self.plans() if _words(p.goal) == _words(goal)), None)

    def keep_plan(self, goal: str, parts: list[Part]) -> None:
        kept = self._read()
        kept.plans = [p for p in kept.plans if _words(p.goal) != _words(goal)] + [KeptPlan(goal=goal, parts=parts, at=time.time())]
        self._write(kept)

    def forget_plan(self, goal: str) -> None:
        kept = self._read()
        kept.plans = [p for p in kept.plans if _words(p.goal) != _words(goal)]
        self._write(kept)

    def program(self, address: str) -> Program | None:
        return self._read().programs.get(page) if (page := page_of(address)) else None

    def keep_program(self, address: str, program: Program) -> None:
        if page := page_of(address):
            kept = self._read()
            kept.programs[page] = program.model_copy(update={"at": time.time()})
            self._write(kept)
