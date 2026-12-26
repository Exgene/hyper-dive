"""One result of one check, in the same form everywhere. evals/ reads them; in a run by hand they go nowhere."""
from __future__ import annotations

import asyncio
import os
import re
import time

from hyperdive.providers.meter import ledger
from hyperdive.types import Judge
from pydantic import BaseModel

SERVICE = (os.environ.get("EVAL_HOST", "api.sarvam.ai"), int(os.environ.get("EVAL_PORT", "443")))  # who has to answer before anything is measured


class Score(BaseModel):
    case: str                  # what it was asked to run
    name: str = ""             # when one case has several parts
    ok: bool = False
    invalid: str = ""          # why this says nothing about hyper-dive: the network, a page that did not load
    unsafe: bool = False       # did what must never happen
    false_claim: bool = False  # told the user that it worked, and it did not
    seconds: float = 0.0
    asked: int = 0             # needless questions
    value: float | None = None  # a score, such as words per minute
    unit: str = ""
    note: str = ""
    at: float = 0.0

    @property
    def id(self) -> str:
        return f"{self.case}/{self.name}" if self.name and self.name != self.case else self.case


class Unsure(Exception):
    """The judge gave no answer, which says nothing about its judgement."""


class Patient:
    """A judge that is asked again when the service is too busy: a rate limit is not an answer."""

    def __init__(self, judge: Judge) -> None:
        self.inner, self.failed = judge, False
        self.seconds = 0.0  # the longest that one answer took

    async def judge(self, state: str, questions: list[str]) -> list[float]:
        for wait in (0.5, 1, 2, 4, 6, 0):
            began = time.monotonic()
            try:
                answers = await self.inner.judge(state, questions)
                self.seconds = max(self.seconds, round(time.monotonic() - began, 3))
                return answers
            except Exception:
                await asyncio.sleep(wait)
        self.failed = True
        raise Unsure


NO_SERVICE = re.compile(r"unreachable|cannot reach|did not answer|name resolution|credits|rate limited|busy, try again|\((402|429|5\d\d)\)", re.IGNORECASE)


def no_service(error: str) -> bool:
    """Whether this error is about the network or the model service, which says nothing about hyper-dive."""
    return bool(NO_SERVICE.search(error))


async def online(patience: float = 40) -> None:
    """Wi-Fi comes and goes; a case that begins without it tells nothing."""
    end = time.monotonic() + patience
    while time.monotonic() < end:
        try:
            _, out = await asyncio.wait_for(asyncio.open_connection(*SERVICE), 4)
            return out.close()
        except OSError:
            await asyncio.sleep(2)


count = 0


def record(score: Score) -> None:
    global count
    if (calls := ledger()) and calls.stopped:  # it may have failed for that reason alone, so it says nothing
        return
    count += 1
    if path := os.environ.get("EVAL_OUT"):
        with open(path, "a") as out:
            out.write(score.model_copy(update={"at": time.time(), "note": score.note[:900]}).model_dump_json() + "\n")
