"""The whole way of a long task: typed into the core as a UI does it, with nothing open, up to the answer on the popup.
NOAPP=1 LIVE=1 T=190 PART=100 lab.sh core_long_task.py ["request" ["the same again, in other words"]]"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import AsyncIterator

from browser_kit import hypr, quit_all
from general_kit import careful, hands, models
from hyperdive import ears
from hyperdive.core import Core
from hyperdive.longtask import LongTask
from hyperdive.player import Player
from hyperdive.types import UiEvent, UiState, UiUpdate


async def silence(source: str = "") -> AsyncIterator[bytes]:
    """The lab has no microphone, and the request is typed."""
    while True:
        await asyncio.sleep(0.05)
        yield bytes(1600)


ears.microphone = silence


async def main() -> None:
    quit_all()
    hypr.go_to("2")
    began, ended, seen = time.monotonic(), asyncio.Event(), []
    LongTask.PART_SECONDS, LongTask.TRIES = float(os.environ.get("PART", 100)), int(os.environ.get("TRIES", 1))
    core: Core

    def show(u: UiUpdate) -> None:
        line = " | ".join(str(x).replace("\n", " / ")[:230] for x in (u.state, u.label, u.text, u.sub) if x)
        if line and line not in seen[-3:]:
            seen.append(line)
            print(f"  {time.monotonic() - began:6.1f} {line}", flush=True)
        if u.state is UiState.CONFIRM:
            asyncio.get_running_loop().call_later(0.5, lambda: core.handle(UiEvent(event="allow" if careful(u.text or "") else "refuse")))
        if u.state in (UiState.DONE, UiState.ERROR) and u.text not in goals:
            ended.set()

    core = Core(models(), hands(), show)
    goals = sys.argv[1:] or ["figure out the chimp test on human benchmark and get a good score"]
    await core.warm_up()
    core.handle(UiEvent(event="toggle"))
    await asyncio.sleep(1)
    players: list[Player] = []
    write = Player._write

    async def noted(self: Player, *a: str) -> str | None:
        print(f"  {time.monotonic() - began:6.1f} THINKER writes a program", flush=True)
        return await write(self, *a)
    Player._write = noted
    Player.__post_init__ = lambda self: players.append(self)
    for n, goal in enumerate(goals):
        if n:
            ended.clear()
            quit_all()
            await asyncio.sleep(2)  # the popup still listens for a further request
        start = time.monotonic()
        core.handle(UiEvent(event="submit", text=goal))
        await ended.wait()
        print(f"TOOK {time.monotonic() - start:.0f} s: {goal}", flush=True)
        await asyncio.sleep(1)
    for n, r in enumerate([r for p in players for r in p.rounds], 1):
        print(f"---- program {n}, {r.seconds:.0f} s, ended {r.ended[:200]}\n{r.source[:2600]}\n" + "\n".join("  > " + x[:200] for x in r.log[:12])
              + "\n" + "\n".join("  . " + x[:170] for x in (*r.story[:14], "...", *r.story[-8:])))
    print("ENDED", " // ".join(seen[-2:]), flush=True)
    os._exit(0)


asyncio.run(main())
