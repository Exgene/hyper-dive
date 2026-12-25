"""Real keyboard and mouse always win: Esc twice, a click or a deliberate mouse movement stops."""
from __future__ import annotations

import asyncio
import time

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


async def watch(stop: StopWatch, on_stop) -> None:
    import evdev
    from evdev import ecodes as e

    async def follow(dev):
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
                    last = absolute.get(ev.code)
                    absolute[ev.code] = ev.value
                    if last is not None:
                        stop.motion((ev.value - last) // 4, now)
            if stop.reason:
                on_stop()
                return

    devices = [evdev.InputDevice(p) for p in evdev.list_devices()]
    devices = [d for d in devices if d.name != RealHands.NAME]
    if not any(e.KEY_ESC in d.capabilities().get(e.EV_KEY, []) for d in devices):
        raise RuntimeError("cannot read your keyboard, so emergency stop would not work")
    try:
        await asyncio.gather(*(follow(d) for d in devices), return_exceptions=True)
    finally:
        for d in devices:
            d.close()
