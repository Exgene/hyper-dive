"""Human Benchmark, signed out: how far the ordinary agent gets with fast, moving and unnamed targets.

NOAPP=1 LIVE=1 T=... lab.sh browser_benchmark.py [tests]. Scores are read from the page by this script.
Nothing here or in hyperdive knows how a game works: each one is a plain request.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import websockets.sync.client
from browser_kit import PORT, Path, browse, front, hypr, kit, os, quit_all, tabs, until
from general_kit import act, careful, main, models, shot
from hyperdive.agent import Eyes
from hyperdive.screen import Screen, observe
from hyperdive.types import ChatMessage, Planner

SITE = "humanbenchmark.com"


def page_text() -> str:
    """What the page says, straight from the browser."""
    tab = next((t for t in tabs() if SITE in t.url), None)
    if not tab:
        return ""
    with websockets.sync.client.connect(f"ws://127.0.0.1:{PORT}/devtools/page/{tab.id}", max_size=None) as ws:
        ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
            "expression": "document.querySelector('#root')?.innerText ?? document.body.innerText", "returnByValue": True}}))
        return str(json.loads(ws.recv(timeout=5))["result"]["result"].get("value", ""))


@dataclass
class Clock:
    """Where the time went. Judging happens while the planner streams, so only its extra wait counts."""
    calls: int = 0
    first_word: float = 0.0
    model: float = 0.0
    looks: int = 0
    reading: float = 0.0
    acts: int = 0

    def see(self) -> Screen:
        began = time.monotonic()
        try:
            return observe()
        finally:
            self.looks += 1
            self.reading += time.monotonic() - began

    def timed(self, inner: Planner) -> Planner:
        clock = self

        class Timed:
            async def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str]:
                began, first = time.monotonic(), True
                clock.calls += 1
                try:
                    async for text in inner.stream(messages):
                        if first:
                            clock.first_word += time.monotonic() - began
                            first = False
                        yield text
                finally:
                    clock.model += time.monotonic() - began
            async def warm(self) -> None: await inner.warm()
            async def aclose(self) -> None: pass
        return Timed()


async def play(name: str, goal: str, steps: int, seconds: float) -> None:
    quit_all()
    browse(f"https://{SITE}/tests/{name}")
    until(lambda: any(SITE in t.url for t in tabs()), 25)
    kit.window("helium" if "helium" in front() else "", controls=8)
    await asyncio.sleep(2)
    await run(name, goal, steps, seconds)


async def run(name: str, goal: str, steps: int, seconds: float) -> None:
    ai, clock = models(), Clock()

    def count(label: str) -> None:
        clock.acts += 1

    with open(os.environ["LAB"] + "/model.lock", "w") as lock:
        await asyncio.to_thread(kit.fcntl.flock, lock, kit.fcntl.LOCK_EX)
        result = await act(goal, clock.timed(ai.planner), ai.judge, eyes=Eyes(clock.timed(ai.vision)) if ai.vision else None,
                           approve=careful, steps=steps, seconds=seconds, see=clock.see, on_act=count)
    text = " / ".join(page_text().split("\n"))
    each = result.seconds / max(1, clock.acts)
    print(f"\n## {name} [{result.seconds} s] {goal!r}\n  => {result.result}\n  page: {text[:400]}\n  did {result.actions}\n  asked {result.asked}"
          f"\n  {clock.acts} actions, {each:.2f} s each; {clock.calls} model calls, {clock.model:.1f} s (first word after "
          f"{clock.first_word / max(1, clock.calls):.2f} s on average); {clock.looks} looks, {clock.reading:.1f} s; "
          f"input, settling and checks {max(0, result.seconds - clock.model - clock.reading):.1f} s", flush=True)
    shot(f"browser/hb-{name}")
    with (Path(os.environ["LAB"]) / "browser" / "benchmark.jsonl").open("a") as out:
        out.write(json.dumps({"test": name, "result": result.result, "page": text[:600], "seconds": result.seconds, "clock": vars(clock)}) + "\n")


async def from_nothing() -> None:
    quit_all()
    hypr.go_to("2")
    await run("open-and-type", "open human benchmark and do the typing test", 20, 90)


GOALS: dict[str, tuple[str, int, float]] = {
    "typing": ("do the typing test on this page", 12, 60),
    "reactiontime": ("do the reaction time test: click as soon as it turns green", 25, 60),
    "aim": ("do the aim trainer: hit every target", 45, 75),
    "number-memory": ("do the number memory test and get as far as you can", 30, 75),
    "verbal-memory": ("do the verbal memory test and get as far as you can", 45, 75),
    "sequence": ("do the sequence memory test and get as far as you can", 40, 75),
    "chimp": ("do the chimp test and get as far as you can", 40, 75),
    "memory": ("do the visual memory test and get as far as you can", 40, 75),
}


def case(name: str) -> Callable[[], object]:
    return lambda: play(name, *GOALS[name])


if __name__ == "__main__":
    main({"open": from_nothing} | {n: case(n) for n in GOALS})  # type: ignore[arg-type]
