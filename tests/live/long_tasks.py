"""Long tasks for real: looked up on the web, planned, played and tried again. Nothing here knows how a game works.

NOAPP=1 LIVE=1 T=... lab.sh long_tasks.py [chimp typing number ... | all]. The scores are read from the page.
"""
from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable

from browser_benchmark import SITE, page_text
from browser_kit import browse, hypr, kit, quit_all
from general_kit import careful, hands, main, models, shot
from hyperdive.agent import Agent, Eyes, Talk
from hyperdive.longtask import LongTask, Part, Try, is_long
from hyperdive.player import Player, Round
from hyperdive.screen import observe

def report(r: Round) -> None:
    print("      ---- program\n" + "\n".join("      | " + line for line in r.source.splitlines()[:int(os.environ.get("SRC", 70))]) + "\n      ---- log")
    print("\n".join("      > " + line[:300] for line in r.log[:25]) + f"\n      \n      . " + "\n      . ".join(x[:260] for x in r.story[:14] + ["..."] + r.story[-14:]) + f"\n      ended {r.ended}\n      page {r.page[:300]}")


SECONDS = float(os.environ.get("PART", 60))


async def play(goal: str, page: str = "", tries: int = 1) -> None:
    quit_all()
    if page:
        browse(page)
        kit.window("helium", controls=8)
        await asyncio.sleep(2)
    else:
        hypr.go_to("2")
    ai, began = models(), time.monotonic()

    def say(kind: str, text: str) -> None:
        if kind != "time":
            print(f"   {time.monotonic() - began:6.1f} {kind} {text}"[:230], flush=True)

    async def confirm(label: str, why: str) -> bool:
        ok = await asyncio.to_thread(careful, label)
        say("ASKED", f"{label} ({why}) -> {ok}")
        return ok

    async def reply(question: str) -> str:
        say("QUESTION", question)
        return "you decide"

    players: dict[str, Player] = {}

    async def go(what: Part, part: str, notes: str, seconds: float) -> Try:
        say("PART", f"{part} fast={what.fast} {what.address}")
        say("NOTES", notes.replace("\n", " | "))
        if what.fast:
            player = players.setdefault(what.title, Player(ai.thinker, ai.judge, hands(), confirm, lambda t: None, what.title,
                find=lambda goal: Agent(ai.planner, ai.judge, hands(), say, confirm, reply, see=observe, max_steps=12, talk=Talk("English")).run(goal)))
            address = player.address or what.address
            if address and address.split("//")[-1].strip("/") not in page.split("//")[-1]:
                await asyncio.to_thread(hands().web, address)
                await asyncio.sleep(2)
            before = len(player.rounds)
            told = before

            def tell(what: str) -> None:
                nonlocal told
                if what.startswith(("Writing", "Improving")):
                    say("..", what)
                    for r in player.rounds[told:]:
                        report(r)
                    told = len(player.rounds)
            player.show = tell
            result = await player.play(part, notes, seconds)
            tell("Improving, for the last time")
            say("RESULT", result)
            print("        page:", " / ".join(page_text().split("\n"))[:300], flush=True)
            now = await asyncio.to_thread(observe)
            return Try(result, [x for r in player.rounds[-2:] for x in (*r.log[-10:], *r.story[-6:])] + [
                f"program {n} ended {r.ended[:160]}, and then the page said: {r.page[:140]}" for n, r in enumerate(player.rounds[-8:], 1)], now.text(), player.best_page(), player.shown)
        agent = Agent(ai.planner, ai.judge, hands(), say, confirm, reply, see=observe, max_steps=80, talk=Talk("English"),
                      eyes=Eyes(ai.vision, aim=ai.vision) if ai.vision else None, notes=notes)
        try:
            result = await asyncio.wait_for(agent.run(part), seconds)
        except TimeoutError:
            result = "stopped: this took too long"
        for line in agent.history[-int(os.environ.get("LOG", 14)):]:
            print("        .", line[:260])
        say("RESULT", result)
        print("        page:", " / ".join(page_text().split("\n"))[:300], flush=True)
        now = await asyncio.to_thread(observe)
        return Try(result, list(agent.history), now.text(), shown=set(agent.shown))

    long = await is_long(ai.judge, goal)
    task = LongTask(goal, ai.thinker, ai.judge, ai.searcher, go, lambda head, text: say("==", f"{head}: {text}"), "English")
    task.TRIES, task.PART_SECONDS = tries, SECONDS
    result = await task.run()
    for part in task.parts:
        print(f"   {part.part.title}: finished={part.finished} result={part.result!r} lessons={part.lessons}")
    print(f"\n## [{time.monotonic() - began:.0f} s] {goal!r} long={long}\n  => {result}", flush=True)
    shot("browser/long")


def case(name: str) -> Callable[[], object]:
    words = name.replace("-", " ").replace("reactiontime", "reaction time")
    words = "visual memory" if words == "memory" else words
    return lambda: play(f"figure out the {words} test on human benchmark and do as well as you can", f"https://{SITE}/tests/{name}",
                        int(os.environ.get("TRIES", 1)))


if __name__ == "__main__":
    names = ("typing", "reactiontime", "aim", "number-memory", "verbal-memory", "sequence", "chimp", "memory")
    main({"all": lambda: play("figure out human benchmark and play all the games")} | {n: case(n) for n in names})  # type: ignore[arg-type]
