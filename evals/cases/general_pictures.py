"""Apps that list no controls, so that only the picture of the window is left. The same tasks as with controls:
Run it through `python -m evals run`, which starts a private desktop for it.
ACC= FLAGS= LIVE=1 T=150 bash lab.sh tests/live/general_pictures.py app      (the music app, without accessibility)
"""
from __future__ import annotations

import asyncio
import subprocess
import time

from general_apps import PAGES, PLAYING, state
from general_kit import Site, chrome, clear, hypr, live, main, observe, report, shot, wake, window
from lab import Player, player


async def web() -> None:
    for case, goal, begin, wanted in (
            ("same-name", "play Blue Harbor by The Lanterns", "", lambda s: s["song"] == "Blue Harbor - The Lanterns" and s["on"]),
            ("pause", "pause the music", PLAYING, lambda s: s["on"] is False),
            ("volume", "set the loudness to about 30", PLAYING, lambda s: 20 <= s["volume"] <= 40),
            ("search", "search for Paper Moon and play the live version", "", lambda s: s["song"].startswith("Paper Moon (Live)") and s["on"])):
        site = Site({"tunes": PAGES["tunes"] + f"<script>{begin}</script>"})
        chrome(site.root + "tunes", profile=case, readable=False)
        window("Tunebox")
        await asyncio.sleep(1.5)
        listed = len(observe().elements)
        run = await live(goal)
        await asyncio.sleep(1)
        now = state(site)
        report(f"picture-web-{case}", run, bool(now) and bool(wanted(now)), f"{listed} controls listed; {now}")
        clear()


def moving() -> tuple[Player, float]:
    """The player, and how far it moved in 1.5 s."""
    before = player()
    time.sleep(1.5)
    after = player()
    return after, after.position - before.position


async def app() -> None:
    subprocess.run(["hyprctl", "eval", "hl.config({misc={enable_anr_dialog=false}})"], capture_output=True)
    window("youtube_music", 40)
    for _ in range(12):  # its page loads after its window
        await asyncio.sleep(1)
        for w in hypr.windows():
            if "youtube_music" not in w.app:
                hypr.close(w.address)
    window("youtube_music")
    wake()
    shot("hb/picture-app")
    listed = len(observe().elements)

    async def ask(case: str, goal: str) -> tuple[Player, float]:
        nonlocal listed
        run = await live(goal)
        await asyncio.sleep(3)
        now, moved = moving()
        good = {"play": now.status == "Playing" and moved > 0.5 and "kesariya" in now.title.lower(),
                "pause": now.status == "Paused" and abs(moved) < 0.2,
                "resume": now.status == "Playing" and moved > 0.5}[case]
        report(f"picture-app-{case}", run, good, f"{listed} controls listed; {now} moved {moved:.1f}")
        shot(f"hb/picture-app-{case}")
        return now, moved
    await ask("play", "search for Kesariya and play it")
    if player().status == "Playing":
        await ask("pause", "pause the song")
        await ask("resume", "play it again")


if __name__ == "__main__":
    main({"web": web, "app": app})
