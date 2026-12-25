"""Playback, sound and mute in two players at once, judged by playerctl, pactl and the window, never by our own words.

    T=150 bash soundlab.sh tests/live/media_control.py            media.control() itself, no models
    LIVE=1 T=150 bash soundlab.sh tests/live/media_control.py ask    the same wishes, spoken to the agent

Needs a lab with its own PipeWire: volume is changed on the sound server.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

import lab
from lab import player
from music_desk import settle_desktop
from music_scenarios import muted, player_page, playing, sounding
from music_look import named
from pydantic import BaseModel, Field, TypeAdapter

from hyperdive import media

MUSIC, OTHER = "youtube-music", "mpv"


class _Level(BaseModel):
    value_percent: str


class _Properties(BaseModel):
    program: str = Field("", alias="application.process.binary")


class _Client(BaseModel):
    index: int
    properties: _Properties


class _Input(BaseModel):
    client: str
    mute: bool
    volume: dict[str, _Level]


@dataclass(frozen=True)
class Heard:
    percent: int
    muted: bool


def heard() -> dict[str, Heard]:
    """What the sound server does with each program."""
    def ask(what: str) -> str:
        return subprocess.run(["pactl", "-f", "json", "list", what], capture_output=True, text=True, check=True).stdout
    programs = {str(c.index): c.properties.program for c in TypeAdapter(list[_Client]).validate_json(ask("clients"))}
    return {programs[i.client]: Heard(max(int(v.value_percent.rstrip("%")) for v in i.volume.values()), i.mute)
            for i in TypeAdapter(list[_Input]).validate_json(ask("sink-inputs"))}


def own_mute() -> bool:
    """The app's own speaker button is off."""
    return any(s.name == "Unmute" for s in named("Unmute"))


FAILED: list[str] = []


def note(what: str, good: bool, said: str, seconds: float) -> None:
    if not good:
        FAILED.append(what)
    print(f"{'ok ' if good else 'BAD'} {seconds:5.2f}s {what:28} {said}   {heard().get(MUSIC)}", flush=True)


def do(text: str, good: Callable[[], bool], refused: str = "") -> None:
    """Ask for it, then look. `refused` is part of the reason if it must not claim to have done it."""
    before, began = heard().get(OTHER), time.monotonic()
    try:
        said, right = media.control(media.parse(text)), not refused
    except RuntimeError as e:
        said, right = f"refused: {e}", bool(refused) and refused in str(e)
    seconds = time.monotonic() - began
    note(text, right and good() and heard().get(OTHER) == before, said, seconds)


def at(second: float) -> Callable[[], bool]:
    return lambda: abs(player().position - second) < 3


def is_now(percent: int, silent: bool = False) -> Callable[[], bool]:
    return lambda: heard()[MUSIC] == Heard(percent, silent)


def direct() -> None:
    playing()
    here = " in youtube music"
    do("pause" + here, lambda: player().status == "Paused")
    do("play" + here, lambda: player().status == "Playing")
    do("seek 1:30" + here, at(90))
    do("seek +10" + here, at(100))
    do("seek -10" + here, at(90))
    do("seek 59:00" + here, at(90), "long")
    song = player().title
    do("next" + here, lambda: player().title not in ("", song))
    do("restart" + here, at(0))
    do("previous" + here, lambda: player().title == song)
    do("shuffle on" + here, lambda: True, "shuffle")
    film = subprocess.Popen(["mpv", "--no-video", "--loop", "av://lavfi:sine=frequency=200:duration=100"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)
    sounding()
    do("volume 30" + here, is_now(30))
    do("volume +10" + here, is_now(40))
    do("unmute" + here, is_now(40), "not muted here")
    do("mute" + here, is_now(40, True))
    do("mute" + here, is_now(40, True))
    do("unmute" + here, is_now(40))
    muted()  # with the app's own button, which the sound server cannot see
    do("unmute" + here, lambda: is_now(40)() and own_mute(), "look for a mute button in its window")
    do("volume 60" + here, lambda: is_now(60)() and own_mute())
    do("mute" + here, is_now(60, True))
    do("unmute" + here, lambda: is_now(60)() and own_mute())  # ours is gone; it must not say that it can be heard
    sounding()
    film.kill()


async def ask() -> None:
    async def say(goal: str, good: Callable[[], bool]) -> None:
        run = await lab.do(goal, seconds=45)
        note(goal, good(), f"{run.result}  {run.actions}", run.seconds)
    player_page()
    await say("set the volume to 30", is_now(30))
    await say("mute the music", lambda: heard()[MUSIC].muted or own_mute())
    await say("I can't hear anything, unmute it", lambda: not heard()[MUSIC].muted and not own_mute())
    muted()
    await say("I can't hear anything, unmute it", lambda: not heard()[MUSIC].muted and not own_mute())


if __name__ == "__main__":
    print("sound server", os.environ["PULSE_SERVER"], "real one hidden:", not os.listdir("/run/user"))
    settle_desktop()
    asyncio.run(ask()) if "ask" in sys.argv else direct()
    print("FAILED", FAILED or "nothing")
    sys.exit(bool(FAILED))
