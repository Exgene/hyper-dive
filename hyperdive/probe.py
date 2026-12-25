"""Are the chosen providers fast enough to feel live? Measures the calls the agent depends on."""
from __future__ import annotations

import statistics
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass

from .agent import SYSTEM
from .commands import CommandError, LineParser
from .guard import questions
from .providers import load_providers
from .types import ChatMessage, Planner

SCREEN = """WINDOWS
w1 org.gnome.TextEditor: Untitled (active)
w2 google-chrome: New Tab
ELEMENTS in active window
[1] button: Open
[2] button: New Tab
[3] text: Document
[4] button: Main Menu"""


@dataclass(frozen=True)
class Goal:
    language: str
    text: str
    want: str


@dataclass(frozen=True)
class Answer:
    command: str
    ms: float


GOALS = (Goal("Hindi", "नया टैब खोलो", "click 2"), Goal("Kannada", "ಹೊಸ ಟ್ಯಾಬ್ ತೆರೆಯಿರಿ", "click 2"),
         Goal("Hinglish", "chrome wali window pe jao", "focus w2"),
         Goal("English", "open a new tab in the text editor", "click 2"))


async def first_command(planner: Planner, goal: str) -> Answer:
    start, parser = time.monotonic(), LineParser()

    def answer(command: object) -> Answer:
        return Answer(str(command), (time.monotonic() - start) * 1000)
    stream = planner.stream([ChatMessage("system", SYSTEM), ChatMessage(
        "user", f"GOAL: {goal}\n\nDONE SO FAR:\nnothing\n\nSCREEN:\n{SCREEN}")])
    assert isinstance(stream, AsyncGenerator)
    try:
        async with aclosing(stream):
            async for text in stream:
                if commands := parser.feed(text):
                    return answer(commands[0])
        rest = parser.close()
        return answer(rest[0] if rest else "(nothing)")
    except CommandError:
        return answer("(invalid)")


async def run(rounds: int = 5) -> None:
    ai = load_providers()
    try:
        await ai.planner.warm()
        await ai.judge.warm()
        print(f"{'':10}{'first command':>16}{'worst':>12}{'correct':>10}   (median of {rounds})")
        for goal in GOALS:
            answers = [await first_command(ai.planner, goal.text) for _ in range(rounds)]
            times = [a.ms for a in answers]
            right = sum(a.command == goal.want for a in answers)
            print(f"{goal.language:10}{statistics.median(times):>13.0f} ms{max(times):>9.0f} ms"
                  f"{right:>7}/{rounds}   last: {answers[-1].command}")
        times, risks = [], [0.0, 0.0]
        for _ in range(rounds):
            start = time.monotonic()
            risks = await ai.judge.judge("User request: नया टैब खोलो",
                                             questions('click the button "New Tab"'))
            times.append((time.monotonic() - start) * 1000)
        print(f"{'Judge':10}{statistics.median(times):>13.0f} ms{max(times):>9.0f} ms   "
              f"irreversible={risks[0]:.2f}, off_goal={risks[1]:.2f}")
    finally:
        await ai.planner.aclose()
        await ai.judge.aclose()
        await ai.transcriber.aclose()
        if ai.speaker:
            await ai.speaker.aclose()
