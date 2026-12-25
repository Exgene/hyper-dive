"""Shows off the popup without the agent, the microphone or the network.

    .venv/bin/python -m hyperdive.ui_demo [--loop] [--slow 1.5]

Nothing on the screen is really clicked. Esc or Ctrl+C ends it.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import math
import sys
import time
from dataclasses import dataclass

from .types import Point, UiEvent, UiState, UiUpdate


@dataclass(frozen=True)
class Scene:
    seconds: float
    update: UiUpdate
    voice: bool = False


def speech(text: str, seconds: float = 2.4) -> list[Scene]:
    """The transcript arriving word by word."""
    words = text.split()
    return [Scene(seconds / len(words), UiUpdate(text=" ".join(words[:i + 1])), voice=True) for i in range(len(words))]


HINDI = "स्पॉटिफ़ाई खोलो और अरिजीत सिंह का नया गाना चलाओ"
KANNADA = "ನಾಳೆ ಬೆಳಿಗ್ಗೆ ಒಂಬತ್ತು ಗಂಟೆಗೆ ಅಮ್ಮನಿಗೆ ಫೋನ್ ಮಾಡಲು ನೆನಪಿಸು"

SCENES = [
    Scene(1.8, UiUpdate(state=UiState.LISTENING)),
    *speech(HINDI),
    Scene(1.6, UiUpdate(state=UiState.THINKING, text=HINDI)),
    Scene(1.0, UiUpdate(state=UiState.ACTING, text=HINDI, sub="Opening Spotify")),
    Scene(1.0, UiUpdate(sub="Clicking Search", ring=Point(x=420, y=420))),
    Scene(1.0, UiUpdate(sub="Clicking Play", ring=Point(x=980, y=640))),
    Scene(2.0, UiUpdate(state=UiState.DONE, text="Playing now")),
    Scene(0.9, UiUpdate(state=UiState.HIDDEN)),
    Scene(0.8, UiUpdate(state=UiState.LISTENING)),
    *speech(KANNADA),
    Scene(1.4, UiUpdate(state=UiState.THINKING, text=KANNADA)),
    Scene(4.0, UiUpdate(state=UiState.CONFIRM, text="Send “Running late, start without me” to Amma",
                        sub="This sends a message to someone else")),
    Scene(1.5, UiUpdate(state=UiState.ACTING, text=KANNADA, sub="Pressing Send", ring=Point(x=1200, y=760))),
    Scene(2.0, UiUpdate(state=UiState.ERROR, text="Stopped", sub="You moved the mouse")),
    Scene(1.0, UiUpdate(state=UiState.HIDDEN)),
]


def loudness(now: float) -> float:
    """Something like the rise and fall of a voice."""
    syllable = abs(math.sin(now * 9.0)) * (0.6 + 0.4 * math.sin(now * 2.3))
    return 0.15 + 0.75 * max(0.0, syllable)


async def play(loop: bool, slow: float) -> None:
    popup = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "hyperdive.ui", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    to_popup, from_popup = popup.stdin, popup.stdout
    if to_popup is None or from_popup is None:
        raise RuntimeError("the popup has no pipes")
    skip = asyncio.Event()

    def show(update: UiUpdate) -> None:
        to_popup.write(update.model_dump_json(exclude_none=True).encode() + b"\n")

    async def scenes() -> None:
        while True:
            for scene in SCENES:
                show(scene.update)
                end = time.monotonic() + scene.seconds * slow
                skip.clear()
                while (left := end - time.monotonic()) > 0 and not skip.is_set():
                    if scene.voice:
                        show(UiUpdate(level=loudness(time.monotonic())))
                    await asyncio.sleep(min(left, 0.04))
                if scene.voice:
                    show(UiUpdate(level=0.0))
            if not loop:
                return

    async def events() -> None:
        async for line in from_popup:
            event = UiEvent.model_validate_json(line)
            print(f"{event.event} {event.text}".rstrip())
            if event.event == "dismiss":
                return
            if event.event != "typing":
                skip.set()

    jobs = {asyncio.create_task(scenes()), asyncio.create_task(events())}
    try:
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for job in done:
            job.result()
    finally:
        for job in jobs:
            job.cancel()
        with contextlib.suppress(ProcessLookupError, ConnectionError):
            to_popup.close()  # the popup leaves when its input ends
        await popup.wait()


def main() -> None:
    parser = argparse.ArgumentParser(description="Cycle through every state of the popup.")
    parser.add_argument("--loop", action="store_true", help="repeat until Esc or Ctrl+C")
    parser.add_argument("--slow", type=float, default=1.0, help="stretch the timing, for example 2")
    args = parser.parse_args()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(play(args.loop, args.slow))


if __name__ == "__main__":
    main()
