"""Real keyboard and mouse always win: Esc twice, a click or a deliberate mouse movement stops."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from .hands import RealHands


class StopWatch:
    """Counts physical input. Pure logic, so it can be tested without devices."""

    def __init__(self, move_limit: int = 300) -> None:
        self.reason: str | None = None
        self._esc = -10.0
        self._moved, self._moved_at = 0, 0.0
        self.move_limit = move_limit

    def escape(self, now: float) -> None:
        if now - self._esc <= 1.0:
            self.reason = "Esc pressed twice"
        self._esc = now

    def motion(self, delta: int, now: float) -> None:
        if now - self._moved_at > 0.5:
            self._moved = 0
        self._moved_at = now
        self._moved += abs(delta)
        if self.move_limit and self._moved > self.move_limit:
            self.reason = self.reason or "you moved the mouse"

    def button(self) -> None:
        self.reason = self.reason or "you clicked"


LOOK_AGAIN = 1.0  # seconds between two looks for devices that were plugged in
GONE = 5.0  # seconds that the last keyboard may be away, as when a wireless one wakes up


async def watch(stop: StopWatch, on_stop: Callable[[], object]) -> None:
    import evdev
    from evdev import ecodes as e

    async def follow(dev: evdev.InputDevice) -> None:
        absolute: dict[int, int] = {}
        async for ev in dev.async_read_loop():
            now = time.monotonic()
            if ev.type == e.EV_KEY and ev.value == 1:
                if ev.code == e.KEY_ESC:
                    stop.escape(now)
                elif ev.code in (e.BTN_LEFT, e.BTN_RIGHT):
                    stop.button()
            elif ev.type == e.EV_REL and ev.code in (e.REL_X, e.REL_Y):
                stop.motion(ev.value, now)
            elif ev.type == e.EV_KEY and ev.code == e.BTN_TOUCH:
                absolute.clear()  # finger lifted: next touch is a jump, not motion
            elif ev.type == e.EV_ABS and ev.code in (e.ABS_X, e.ABS_Y):
                if e.BTN_TOUCH in dev.capabilities().get(e.EV_KEY, []):
                    last = absolute.setdefault(ev.code, ev.value)
                    if steps := int((ev.value - last) / 4):  # what is left over counts with the next one, in both directions
                        absolute[ev.code] = last + 4 * steps
                        stop.motion(steps, now)
            if stop.reason:
                return

    following: dict[str, tuple[evdev.InputDevice, asyncio.Task[None]]] = {}
    keyboards: set[str] = set()
    ignored: set[str] = set()  # our own
    keyboard_at: float | None = None
    try:
        while True:
            for path, (dev, task) in list(following.items()):
                if task.done():  # unplugged, so it may come back under the same name
                    task.exception()
                    dev.close()
                    del following[path]
                    keyboards.discard(path)
            there = set(evdev.list_devices())
            ignored &= there
            for path in there - following.keys() - ignored:
                try:
                    dev = evdev.InputDevice(path)
                except OSError:  # gone again, or not ours to read yet
                    continue
                if dev.name == RealHands.NAME:
                    dev.close()
                    ignored.add(path)
                else:
                    following[path] = dev, asyncio.create_task(follow(dev))
                    if e.KEY_ESC in dev.capabilities().get(e.EV_KEY, []):
                        keyboards.add(path)
            now = time.monotonic()
            if keyboards:
                keyboard_at = now
            elif keyboard_at is None or now - keyboard_at > GONE:
                raise RuntimeError("cannot read your keyboard, so emergency stop would not work")
            if following:
                await asyncio.wait({task for _, task in following.values()}, timeout=LOOK_AGAIN, return_when=asyncio.FIRST_COMPLETED)
            else:
                await asyncio.sleep(LOOK_AGAIN)
            if stop.reason:
                on_stop()
                return
    finally:
        for dev, task in following.values():
            task.cancel()
        await asyncio.gather(*(task for _, task in following.values()), return_exceptions=True)
        for dev, _ in following.values():
            dev.close()
