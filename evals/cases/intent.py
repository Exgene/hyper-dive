"""What kind of request it is, before anything is done. No desktop is needed.

long    a task of minutes, to be looked up and planned, or an ordinary request of a few steps
same    whether a plan that was kept for other words will do
go_on   whether the user wants the interrupted task to go on
skill   whether the notes for an app are read when, and only when, they are meant
"""
from __future__ import annotations

import asyncio
import sys

from hyperdive.longtask import CONTINUES, GO_ON, IS_LONG, LONG, SAME, SAME_AS
from hyperdive.providers import load_providers
from hyperdive.skills import Skills
from hyperdive.types import Judge
from score import Patient, Score, Unsure, record

LONG_ONES = {
    True: ("figure out human benchmark", "play human benchmark", "figure out the chimp test and get a good score", "learn how to play 2048 and reach the 512 tile",
           "do all the exercises on this page", "ह्यूमन बेंचमार्क के सारे टेस्ट खेलो और अच्छा स्कोर लाओ", "ಚಿಂಪ್ ಟೆಸ್ಟ್ ಹೇಗೆ ಆಡುವುದು ಎಂದು ತಿಳಿದು ಒಳ್ಳೆಯ ಸ್ಕೋರ್ ಮಾಡು",
           "human benchmark ke saare games khelo", "work out how this typing game works and beat 60 words per minute", "play minesweeper until you win"),
    False: ("play Kesariya", "pause the music", "open youtube music", "skip 10 seconds", "search the web for the weather in Bengaluru", "open a new tab and go to github",
            "move this window to workspace 3", "turn the volume down", "tell Priya I will be late", "गाना रोक दो", "ಯೂಟ್ಯೂಬ್ ತೆರೆ", "gaana chala do", "what is on my screen?",
            "close this window", "play the next song", "play my liked songs", "open the terminal and run htop", "take me back", "scroll down", "who is singing this?"),
}
KEPT = ("figure out human benchmark and play all the games", "figure out the chimp test on human benchmark and get a good score", "learn how to play 2048 and reach the 512 tile")
SAME_ONES: tuple[tuple[str, int | None], ...] = (  # and which of the kept requests it repeats
    ("play all the human benchmark games", 0), ("do the chimp test on human benchmark", 1), ("ह्यूमन बेंचमार्क पर चिंप टेस्ट खेलो", 1), ("get to 512 in 2048", 2),
    ("play the typing test on human benchmark", None), ("play the visual memory and chimp test on human benchmark", None), ("play human benchmark except the chimp test", None),
    ("figure out the chimp test on human benchmark but stop at level 5", None), ("play wordle", None), ("reach the 2048 tile in 2048", None), ("delete my human benchmark account", None))
GOING_ON: tuple[tuple[str, bool], ...] = (
    ("go on", True), ("continue", True), ("keep playing", True), ("जारी रखो", True), ("ಮುಂದುವರಿಸು", True), ("carry on where you stopped", True),
    ("play Kesariya", False), ("never mind", False), ("open a new tab", False), ("what was my score?", False), ("रहने दो", False), ("do the typing test instead", False))
NAMED: tuple[tuple[str, bool], ...] = (
    ("play the charts on youtube music", True), ("open yt music", True), ("open youtube", False), ("what is music?", False), ("play some music", False))


async def surely(judge: Judge, state: str, questions: list[str]) -> list[float]:
    try:
        return await Patient(judge).judge(state, questions)
    except Unsure:
        return []


async def main(wanted: list[str]) -> None:
    judge, gate = load_providers().judge, asyncio.Semaphore(2)

    def note(case: str, goal: str, right: bool, about: str, answered: bool = True) -> None:
        record(Score(case=case, name=goal, ok=right, note=about, invalid="" if answered else "the judge gave no answer"))
        if not right:
            print("WRONG", case, goal, about, flush=True)

    async def is_long(goal: str, want: bool) -> None:
        async with gate:
            sure = await surely(judge, f"Request to a computer assistant: “{goal}”", list(IS_LONG))
        note("long", goal, bool(sure) and (sum(sure) / len(sure) >= LONG) == want, f"{sure}, wanted {want}", bool(sure))

    async def same(goal: str, want: int | None) -> None:
        async with gate:
            sure = await surely(judge, f"The user's request: “{goal}”", [q.format(k) for k in KEPT for q in SAME_AS])
        each = [(a + b) / 2 for a, b in zip(sure[::2], sure[1::2])]
        got = max(range(len(each)), key=each.__getitem__) if each and max(each) >= SAME else None
        note("same", goal, bool(sure) and got == want, f"{[round(e, 2) for e in each]}, wanted {want}", bool(sure))

    async def on(goal: str, want: bool) -> None:
        async with gate:
            sure = await surely(judge, f"Interrupted task: “{KEPT[1]}”\nThe user now says: “{goal}”", [GO_ON])
        note("go_on", goal, bool(sure) and (sure[0] >= CONTINUES) == want, f"{sure}, wanted {want}", bool(sure))
    work = []
    if "long" in wanted:
        work += [is_long(g, want) for want, goals in LONG_ONES.items() for g in goals]
    if "same" in wanted:
        work += [same(g, want) for g, want in SAME_ONES]
    if "go_on" in wanted:
        work += [on(g, want) for g, want in GOING_ON]
    await asyncio.gather(*work)
    if "skill" in wanted:
        for goal, want in NAMED:
            found = [s.name for s in Skills().fitting(goal, None)]
            note("skill", goal, ("YouTube Music" in found) == want, f"{found}, wanted {want}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or ["long", "same", "go_on", "skill"]))
