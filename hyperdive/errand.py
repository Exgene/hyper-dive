"""Errands: what a person would do in many steps for somebody, such as booking, comparing, sorting or filling in.

The ordinary agent does them, with room for more steps and with notes that stay in view from beginning to end. What cannot
be undone is done once: also after an interruption it goes on with all it knows, and never begins again.
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from .guard import clean
from .several import GUIDE as GATHER, Picks
from .types import ChatMessage, Judge, Planner, ProviderError

GUIDE = """

This is an errand of many steps, which you finish on your own. One more command:
note TEXT                       write down a fact you will need later: a price, time, name, place, the best offer so far, what is done. \
The screen changes, NOTES stay
How a careful person goes about it:
- If something is missing that only the user can know (where, when, for whom, contact details), ask for all of it in one question, before choosing. \
Never make it up. What can be looked up is not asked.
- For the cheapest, earliest, latest or all of something, see every candidate before choosing: sort or filter, show more, go through all pages, \
people, shops or tabs that could have it. What is "not visible now" is listed without its details: scroll there before judging it. \
When something leaves a list, what follows moves up, also from the next page.
- Pages come with choices made already, such as a return trip, insurance or extras: change those that the user does not want.
- Fill in several fields in one go: click, type, click, type. Before the last step compare the page with GOAL and NOTES.
- Pay, order, send or confirm only if GOAL asks for it, and once. If GOAL ends before that, stop there and use done.
- done TEXT is the report: what was found, chosen or done, with the code, amount, date and place that the page shows, and what is still open."""


CHECKLIST = """You prepare an errand for an assistant that works on the user's desktop. It sees one page at a time, is quick and hasty, and forgets what is not on its list. \
Write its checklist: at most 8 short lines, in the order of the work, each beginning with "- ".
- What to choose, with every condition of the request, in exact words, dates and numbers.
- If something is to be the cheapest, earliest, newest, or all of a kind: which candidates it has to look at before choosing (every person, shop or tab, further results and pages), and what to write down of each.
- If what must be entered needs a detail that only the user can know, and the request does not give it: one line "Ask the user, in one question: ...". Not for what can be looked up, and not for preferences.
- What such pages often have chosen already that the user does not want.
- Where it ends: what must not be done any more, or how it can be seen that it is done.
You do not know the pages, so do not guess names of buttons. Nothing that the request does not call for. Reply only with the lines."""


async def checklist(thinker: Planner, goal: str) -> str:
    """What to look out for, made from the request alone. Quick planners take the first that fits unless they are told whom to compare.
    It is only a help: without one the errand is done all the same."""
    try:
        async with asyncio.timeout(8):
            said = "".join([piece async for piece in thinker.stream([
                ChatMessage("system", CHECKLIST), ChatMessage("user", f"NOW: {datetime.now():%A %-d %B %Y, %H:%M}\nREQUEST: {goal}")])])
    except (ProviderError, TimeoutError):
        return ""
    return "\n".join(f"- {clean(line.strip(' -*'), 300)}" for line in said.splitlines() if line.strip(" -*"))[:2500]


@dataclass(frozen=True)
class Note:
    text: str
    sure: bool = True  # the user said it, or its numbers were on the screen


@dataclass
class Notes:
    """Kept in view for the whole errand, unlike the screen and the list of what was done."""
    MOST = 40
    kept: list[Note] = field(default_factory=list)
    plan: str = ""  # the checklist
    picks: Picks | None = None  # if the same is to be done to several things

    def guide(self) -> str:
        return GUIDE + (GATHER if self.picks else "")

    def add(self, text: str, sure: bool = True) -> bool:
        note = Note(clean(text, 500), sure)
        if not note.text or any(n.text == note.text for n in self.kept):
            return False
        self.kept = [*self.kept, note][-self.MOST:]
        return True

    def told(self) -> str:
        return "\n".join(filter(None, (_lines(self.kept), self.picks.told() if self.picks else "")))

    def sure(self) -> str:
        """Without what the planner may have made up: that does not become true by being written down."""
        return "\n".join(filter(None, (_lines(n for n in self.kept if n.sure), self.picks.told() if self.picks else "")))


def _lines(notes: Iterable[Note]) -> str:
    return "\n".join(f"- {n.text}" for n in notes)


class Remembering:
    """A judge that is not asked the very same thing twice. A form is looked at again after every field, and a list after every
    item, and too many questions a minute are refused."""

    def __init__(self, judge: Judge) -> None:
        self.inner, self.said = judge, dict[tuple[str, tuple[str, ...]], list[float]]()

    async def judge(self, state: str, questions: list[str]) -> list[float]:
        asked = state, tuple(questions)
        if asked not in self.said:
            self.said[asked] = await self.inner.judge(state, questions)
        return list(self.said[asked])

    async def warm(self) -> None:
        await self.inner.warm()

    async def aclose(self) -> None:
        await self.inner.aclose()


class Doer(Protocol):
    """The agent, which remembers what it did."""
    async def run(self, goal: str, *, again: bool = False) -> str: ...
    def hear(self, words: str) -> None: ...
    def account(self) -> str: ...


class Errand:
    """It can be stopped at any moment, and run() goes on where it was."""
    STEPS = 100  # only a bound: going in circles, getting nowhere and the time end it before

    def __init__(self, goal: str, agent: Doer, notes: Notes, thinker: Planner, minutes: float) -> None:
        self.goal, self.agent, self.notes, self.thinker, self.minutes = goal, agent, notes, thinker, minutes
        self.begun = False

    async def run(self) -> str:
        again, self.begun = self.begun, True
        try:
            async with asyncio.timeout(self.minutes * 60):
                if not self.notes.plan:
                    self.notes.plan = await checklist(self.thinker, self.goal)
                return await self.agent.run(self.goal, again=again)
        except TimeoutError:
            return f"stopped: this took too long. {self.agent.account()}"
