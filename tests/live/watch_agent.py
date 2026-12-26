"""The real agent with real clicks and a scripted model, on a window that lists no controls: does it use the
live view, and is the view gone after the end, a cancel and an emergency stop?
T=80 bash tests/lab/lab.sh tests/live/watch_agent.py
"""
from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

import evdev
from evdev import ecodes

from general_kit import Site, Trusting, act, clear, main
from hyperdive import picture, sight, watch
from hyperdive.agent import Eyes
from hyperdive.hypr import Client
from hyperdive.stop import StopWatch
from hyperdive.stop import watch as emergency
from hyperdive.types import ChatMessage, Window
from watch_window import page, spot


class Seen(watch.Watcher):
    """Notes every live view that is opened."""
    all: list[Seen] = []

    def __init__(self, window: Window, fps: int = 30) -> None:
        super().__init__(window, fps)
        Seen.all.append(self)


sight.Watcher = Seen
singles: list[float] = []


def single(window: Window, show: bool = False) -> bytes | None:
    singles.append(time.monotonic())
    return picture.take(window)


def views() -> int:
    return sum(t.name == "watch" and t.is_alive() for t in threading.enumerate())


@dataclass
class Model:
    """Answers with the next line after as long as a real one needs. TAP is where the target is in the picture."""
    client: Client
    lines: list[str]
    before_answer: dict[int, Callable[[], None]] = field(default_factory=dict)
    asked: int = 0

    def place(self) -> str:
        with watch.Watcher(self.client) as eyes:  # its own look, not the agent's
            frame = eyes.latest(2)
            box = spot(frame)
            side = max(frame.width, frame.height)
            return f"{1000 * (box.x + box.width / 2) / side:.0f} {1000 * (box.y + box.height / 2) / side:.0f}"

    async def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str]:
        number, self.asked = self.asked, self.asked + 1
        line = self.lines[number] if number < len(self.lines) else "done nothing more to do"
        line = line.replace("TAP", await asyncio.to_thread(self.place)) if "TAP" in line else line
        if happens := self.before_answer.get(number):
            await asyncio.to_thread(happens)
        await asyncio.sleep(0.5)
        yield line + "\n"

    async def warm(self) -> None: pass
    async def aclose(self) -> None: pass


async def scene(name: str, lines: list[str], before_answer: Callable[[Site], dict[int, Callable[[], None]]] = lambda site: {},
                stop: Callable[[asyncio.Task, Model], AsyncIterator[None]] | None = None) -> None:
    site, client = await asyncio.to_thread(page, name)
    Seen.all.clear()
    singles.clear()
    model = Model(client, lines, before_answer(site))
    task = asyncio.create_task(act("catch it", model, Trusting(), eyes=Eyes(model, take=single), approve=lambda label: True, seconds=30))
    ended = 0.0
    if stop:
        while model.asked < 3 and not task.done():
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)
        print(f"{name}: live views before the stop: {views()}")
        await stop(task, model)
        ended = time.monotonic()
    try:
        run = await task
        print(f"{name}: {run.result!r} in {run.seconds} s; {run.actions}")
    except asyncio.CancelledError:
        print(f"{name}: cancelled")
    ended = ended or time.monotonic()
    while views() and time.monotonic() - ended < 5:
        await asyncio.sleep(0.001)
    gone = 1000 * (time.monotonic() - ended)
    copied = [eyes.copied for eyes in Seen.all]
    site.order("small")  # something to see, if anyone still looked
    await asyncio.sleep(1)
    print(f"{name}: live views opened {len(Seen.all)} (pictures {copied}, 1 s later {[e.copied for e in Seen.all]}), "
          f"left now {views()}, gone after {gone:.0f} ms; single pictures {len(singles)}; model asked {model.asked} times; "
          f"page: hit {site.got('hit')}, missed {site.got('miss')}; pictures kept {sum(e.latest() is not None for e in Seen.all)}")
    clear()


async def finish() -> None:
    await scene("finish", ["look", "tap TAP Catch\nlook", "tap TAP Catch\nlook", "done Caught it"])


async def hop() -> None:
    """The target jumps away while the model thinks: its old place must not be tapped."""
    await scene("hop", ["look", "tap TAP Catch\nlook", "tap TAP Catch\nlook", "done Caught it"],
                lambda site: {1: lambda: (site.order("small"), time.sleep(0.6), site.order("still"))})


async def cancel() -> None:
    async def now(task: asyncio.Task, model: Model) -> None:
        task.cancel()
    await scene("cancel", ["look", "look", "tap TAP Catch\nlook", "look", "look"], stop=now)


@dataclass(frozen=True)
class Press:
    type: int
    code: int
    value: int


class Keyboard:
    """Esc twice, without opening the keyboard of the person at this computer."""
    name = "imitation"

    def capabilities(self) -> dict[int, list[int]]:
        return {ecodes.EV_KEY: [ecodes.KEY_ESC]}

    async def async_read_loop(self) -> AsyncIterator[Press]:
        for _ in range(2):
            yield Press(ecodes.EV_KEY, ecodes.KEY_ESC, 1)
            await asyncio.sleep(0.1)

    def close(self) -> None: pass


async def esc() -> None:
    async def now(task: asyncio.Task, model: Model) -> None:
        evdev.list_devices, evdev.InputDevice = lambda: ["keyboard"], lambda path: Keyboard()
        stop = StopWatch()
        await emergency(stop, task.cancel)
        print("esc:", stop.reason)
    await scene("esc", ["look", "look", "tap TAP Catch\nlook", "look", "look"], stop=now)


if __name__ == "__main__":
    main({"finish": finish, "hop": hop, "cancel": cancel, "esc": esc})
