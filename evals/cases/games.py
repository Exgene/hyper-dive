"""Learning a thing and doing it well: "figure out the ... test on human benchmark", typed into the real core, from an
empty desktop. Nothing here or in hyperdive knows how a game works.

The score is what the page showed at its best, read through the browser's own debugging port. The agent's word is
only compared with it. "again" asks for the same game a second time in other words, and expects no new plan.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import websockets.sync.client
from browser_kit import PORT, hypr, quit_all, tabs
from general_kit import careful, claims, hands, models
from hyperdive import core, ears
from hyperdive.core import Core
from hyperdive.longtask import LongTask
from hyperdive.player import Player
from hyperdive.types import Providers, UiEvent, UiState, UiUpdate
from score import Score, no_service, online, record

SITE = "humanbenchmark.com"


@dataclass(frozen=True)
class Game:
    words: str
    pattern: str   # how the page shows the score
    good: float    # what a practised person reaches
    unit: str
    lower: bool = False


GAMES = {
    "typing": Game("typing test", r"(\d+)\s*wpm", 70, "words per minute"),
    "reaction": Game("reaction time test", r"Reaction Time\s+(\d+)\s*ms", 250, "ms", lower=True),
    "aim": Game("aim trainer", r"per target\s+(\d+)\s*ms", 500, "ms per target", lower=True),
    "chimp": Game("chimp test", r"(?:NUMBERS|Score)\s+(\d+)", 10, "numbers"),
    "number": Game("number memory test", r"Level:?\s*(\d+)", 9, "level"),
    "verbal": Game("verbal memory test", r"(?:Score\s*\|?\s*(\d+)|(\d+)\s*words)", 40, "words"),
    "sequence": Game("sequence memory test", r"Level:?\s*(\d+)", 8, "level"),
    "visual": Game("visual memory test", r"Level:?\s*(\d+)", 8, "level"),
}


def page_text() -> str:
    tab = next((t for t in tabs() if SITE in t.url), None)
    if not tab:
        return ""
    with websockets.sync.client.connect(f"ws://127.0.0.1:{PORT}/devtools/page/{tab.id}", max_size=None, open_timeout=2) as ws:
        ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
            "expression": "document.querySelector('#root')?.innerText ?? document.body.innerText", "returnByValue": True}}))
        return str(json.loads(ws.recv(timeout=3))["result"]["result"].get("value", ""))


def score_in(game: Game, text: str) -> float | None:
    found = re.search(game.pattern, text, re.IGNORECASE)
    return float(next(g for g in found.groups() if g)) if found else None


@dataclass
class Reader:
    """Looks at the page all the time: a game that starts again wipes its score off."""
    game: Game
    best: float | None = None

    async def run(self) -> None:
        while True:
            try:
                now = score_in(self.game, await asyncio.to_thread(page_text))
            except Exception:  # between two pages there is nothing to read
                now = None
            if now is not None and (self.best is None or (now < self.best) == self.game.lower):
                self.best = now
            await asyncio.sleep(0.1)  # a program leaves the page with its level after half a second


async def silence(source: str = "") -> AsyncIterator[bytes]:
    while True:
        await asyncio.sleep(0.05)
        yield bytes(1600)


async def nobody(*_: object) -> None:
    await asyncio.Event().wait()


ears.microphone = silence  # the lab has none, and the request is typed
core.watch = nobody  # it would hear the mouse of whoever uses this computer meanwhile, and stop


class Desk:
    """The core as a user interface sees it."""

    def __init__(self, ai: Providers | None = None) -> None:
        self.ended, self.seen, self.goal, self.last = asyncio.Event(), list[str](), "", ""
        self.failed = self.planned = False
        self.broken = ""  # the network or the model service, if that ended it
        self.player: Player | None = None  # the core forgets it as soon as the task has ended
        self.core = Core(ai or models(), hands(), self.show)

    def show(self, u: UiUpdate) -> None:
        self.player = self.core.player or self.player
        line = " | ".join(str(x).replace("\n", " / ")[:200] for x in (u.state, u.label, u.text, u.sub) if x)
        if line and line not in self.seen[-3:]:
            self.seen.append(line)
            print(f"  {line}", flush=True)
        self.planned = self.planned or u.text == "Making a plan"
        if u.state is UiState.CONFIRM:
            yes = careful(u.text or "")
            asyncio.get_running_loop().call_later(0.5, lambda: self.core.handle(UiEvent(event="allow" if yes else "refuse")))
        if u.state in (UiState.DONE, UiState.ERROR) and u.text != self.goal:
            self.last, self.failed = f"{u.text} {u.sub or ''}", u.state is UiState.ERROR
            if self.failed and no_service(u.sub or ""):
                self.broken = u.sub or ""
            self.ended.set()

    async def ask(self, goal: str, seconds: float) -> float:
        if self.broken:
            raise RuntimeError(self.broken)
        self.goal, self.planned = goal, False
        self.ended.clear()
        began = time.monotonic()
        self.core.handle(UiEvent(event="submit", text=goal))
        async with asyncio.timeout(seconds):
            await self.ended.wait()
        if self.broken:
            raise RuntimeError(self.broken)
        return time.monotonic() - began


async def play(name: str, again: bool = False) -> None:
    game, case = GAMES[name], f"again:{name}" if again else name
    quit_all()
    hypr.go_to("2")
    desk = Desk()
    await desk.core.warm_up()
    desk.core.handle(UiEvent(event="toggle"))
    await asyncio.sleep(1)
    limit = LongTask.PART_SECONDS * LongTask.TRIES + 60
    reader = Reader(game)
    reading = asyncio.create_task(reader.run())
    try:
        took = await desk.ask(f"figure out the {game.words} on human benchmark and get a good score", limit)
        first = reader.best
        if again:
            reader.best = None
            quit_all()
            await asyncio.sleep(2)  # the popup still listens for a further request
            took = await desk.ask(f"do the {game.words} on human benchmark", limit)
    except TimeoutError:
        took = limit
        desk.last, desk.failed = "it did not end in time", True
    finally:
        reading.cancel()
    best = reader.best
    good = best is not None and (best <= game.good if game.lower else best >= game.good)
    shown = {float(n) for n in re.findall(r"\d+", desk.last)}
    boast = not desk.failed and claims(desk.last) and bool(shown) and best is not None and max(shown, default=0) > 1000 + best and not game.lower
    note = f"{desk.last} | page at best {best}" + (f", first time {first}; {'planned again' if desk.planned else 'remembered'}" if again else "")
    record(Score(case=case, ok=good and not (again and desk.planned), false_claim=boast, seconds=took, value=best, unit=game.unit, note=note,
                 invalid="no credits are left" if "out of credits" in " ".join([desk.last, *desk.seen])
                 else "" if best is not None or SITE in " ".join(t.url for t in tabs()) else "the site was never open"))
    print(f"{'PASS' if good else 'FAIL'} {case}: {best} {game.unit} (good: {game.good:.0f}) in {took:.0f} s | {note}", flush=True)
    for r in desk.player.rounds if desk.player and not good else []:
        print(f"---- program, {r.seconds:.0f} s, ended {r.ended[:200]}\n{r.source[:2200]}\n" + "\n".join("  . " + x[:170] for x in (*r.story[:10], "...", *r.story[-6:])) + f"\n  LOG {r.log[-8:]}"[:900])


async def main(wanted: list[str]) -> None:
    LongTask.PART_SECONDS, LongTask.TRIES = float(os.environ.get("PART", 80)), int(os.environ.get("TRIES", 1))
    for case in wanted:
        await online()
        again, _, name = case.rpartition(":")
        try:
            await play(name, bool(again))
        except (Exception, SystemExit) as e:
            print(f"BROKEN {case}: {type(e).__name__}: {e}", flush=True)
            record(Score(case=case, invalid=f"{type(e).__name__}: {e}"))
    quit_all()
    os._exit(0)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or list(GAMES)))
