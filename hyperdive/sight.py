"""Pictures of the window in front for one request: single ones at first, a live view once pictures are the way to work."""
from __future__ import annotations

import time
from collections.abc import Callable

from . import picture
from .types import Window
from .watch import Box, Frame, Watcher, WatchError, jpeg

REACT = 1.6  # seconds an app gets to show the first effect of a click
BESIDE = 28  # pixels around a point that have to look the same


class Sight:
    def __init__(self, take: Callable[[Window], bytes | None]) -> None:
        self.single = take
        self.live = False                    # wanted, which does not mean that it works
        self.watcher: Watcher | None = None
        self.shown: tuple[bytes, Frame] | None = None  # the picture the model was given, and what it was made of
        self.refused: set[str] = set()       # windows that cannot be watched

    def take(self, window: Window) -> bytes | None:
        frame = self._frame(window)
        return jpeg(frame) if frame else self.single(window)

    def show(self, window: Window) -> bytes | None:
        """For the model, so places in it will be asked about."""
        self.shown = None
        if not (frame := self._frame(window)):
            return self.single(window)
        image = jpeg(frame)
        self.shown = image, frame
        return image

    def _frame(self, window: Window) -> Frame | None:
        watcher = self._watch(window)
        return watcher.latest(wait=0.3) if watcher else None

    def _watch(self, window: Window) -> Watcher | None:
        if self.watcher and (self.watcher.window.address != window.address or self.watcher.problem):
            if self.watcher.problem:
                self.refused.add(self.watcher.window.address)
            self._stop()
        if not self.watcher and self.live and window.address not in self.refused:
            try:
                self.watcher = Watcher(window).__enter__()
            except (WatchError, OSError):
                self.refused.add(window.address)
        return self.watcher

    def _of(self, window: Window) -> Watcher | None:
        found = self.watcher
        return found if found and found.window.address == window.address and not found.problem else None

    def reacted(self, window: Window, since: float) -> bool | None:
        """Whether the window changed after that moment, waiting until it is calm again. None: not watched."""
        if not (watcher := self._of(window)):
            return None
        watcher.settle(timeout=3, react=REACT, since=since)
        return None if watcher.problem else watcher.changed(since)

    def same_spot(self, window: Window, seen: bytes, x: int, y: int) -> bool:
        """Whether the place on the desktop still looks as it did in the picture the model was given."""
        if self.shown and self.shown[0] is seen and (watcher := self._of(window)):
            old = self.shown[1]
            real = old.width / max(window.width, 1)  # scaled screens have more pixels than places
            left, top = round((x - window.x) * real), round((y - window.y) * real)
            around = Box(left - BESIDE, top - BESIDE, 2 * BESIDE, 2 * BESIDE)
            # On something that never rests, such as a video, pictures cannot tell.
            return watcher.find(old, around).kind in {"same", "restless"}
        new = self.single(window)
        return bool(new) and picture.same_spot(seen, new, *picture.to_picture(window, x, y))

    def _stop(self) -> None:
        if self.watcher:
            self.watcher.close()
        self.watcher = self.shown = None

    def close(self) -> None:
        self.live = False
        self.refused.clear()
        self._stop()
