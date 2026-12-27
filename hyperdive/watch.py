"""A live view of one window, for apps that do not list their controls.

The compositor copies just that window, without what lies in front of it, into memory shared with us, and only
when something in it was drawn again: a still window costs nothing. Pictures live in memory only and are gone
with the watcher. The few Wayland messages needed are written here by hand; a binding would be a new dependency
and libwayland would call back into Python from C.
"""
from __future__ import annotations

import array
import ctypes
import mmap
import os
import select
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Literal, Self

from . import guard, picture
from .hypr import Client
from .screen import is_blocked
from .types import Window

TILE = 64          # changes are noted per tile of this many pixels wide
BAND = 32          # and high
KEYS = 4           # pictures kept because something short-lived may be on them
BUFFERS = KEYS + 5  # plus the newest, the one being filled, and a few in the hands of callers
CALM = 0.25        # nothing new for this long: the window has come to rest
STEADY = 2.0       # a tile that has kept changing for this long does so by itself:
FLOW = 0.4         # a video or a spinner, with never more than this between two changes
TICK = 1.2         # or a caret or a clock, with never more than this
SMALL = 100        # pixels: less than this, such as a caret, is not worth a second picture
PULSE = 0.3        # while things keep moving, keep a picture this often
REMEMBER = 15.0    # seconds that kept pictures are of any use
IDLE = "nobody looked for a while"
UNUSED = 60.0      # seconds without a question: whoever wanted this is gone, so stop looking
STRIP = 320        # pixels to both sides of a target that must also look the same: the rest of its row

_libc = ctypes.CDLL(None)
_libc.memcmp.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t)


class WatchError(RuntimeError):
    """This window cannot be watched. Take single pictures instead."""


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def within(self, width: int, height: int) -> Box:
        x, y = min(max(0, self.x), width), min(max(0, self.y), height)
        return Box(x, y, max(0, min(self.right, width) - x), max(0, min(self.bottom, height) - y))


class _Buffer:
    """Memory that the compositor writes a picture into."""

    def __init__(self, size: tuple[int, int]) -> None:
        self.size, self.stride = size, size[0] * 4
        self.bytes = self.stride * size[1]
        self.file = os.memfd_create("hyper-dive", os.MFD_CLOEXEC)
        try:
            os.ftruncate(self.file, self.bytes)
            self.memory = mmap.mmap(self.file, self.bytes)
        except OSError:
            os.close(self.file)
            raise
        self.address = ctypes.addressof(ctypes.c_char.from_buffer(self.memory))
        self.id = 0  # in the conversation with the compositor
        self.free = True


class _Lease:
    """The buffer is used again once the last picture made of it is forgotten."""

    def __init__(self, buffer: _Buffer) -> None:
        self.buffer = buffer

    def __del__(self) -> None:
        self.buffer.free = True


@dataclass(frozen=True, eq=False)
class Frame:
    """The window at one moment, in real pixels, which on a scaled screen are more than those of Window."""
    at: float  # time.monotonic()
    width: int
    height: int
    changed: Box | None  # what differs from the picture before; None if there was none
    _lease: _Lease = field(repr=False)
    news: int = 0  # tiles that changed, other than those that never stop

    @property
    def pixels(self) -> memoryview:
        """Rows of width * 4 bytes: blue, green, red and one to ignore."""
        return memoryview(self._lease.buffer.memory).toreadonly()

    def row(self, x: int, y: int, width: int) -> bytes:
        start = (y * self.width + x) * 4
        return self._lease.buffer.memory[start:start + width * 4]


@dataclass(frozen=True)
class Match:
    """`restless`: it lies in something that never stops changing, such as a video, so pictures cannot tell."""
    kind: Literal["same", "moved", "changed", "restless"]
    box: Box  # where it is now, or was


# --- Comparing -------------------------------------------------------------------------------------

def same_at(old: Frame, new: Frame, box: Box) -> bool:
    """Whether this part looks as it did. Faint differences, such as a soft shadow, do not count."""
    if (old.width, old.height) != (new.width, new.height):
        return False
    box = box.within(new.width, new.height)
    different = 0
    for y in range(box.y, box.bottom):
        a, b = old.row(box.x, y, box.width), new.row(box.x, y, box.width)
        if a != b:
            different += sum(abs(p - q) > 24 for p, q in zip(a, b))
    return different <= box.width * box.height * 3 // 100


def _bands(old: _Buffer, new: _Buffer) -> Iterator[tuple[int, int]]:
    """The rows, in groups, that are not the same."""
    for top in range(0, new.size[1], BAND):
        rows = min(BAND, new.size[1] - top)
        if _libc.memcmp(old.address + top * old.stride, new.address + top * new.stride, rows * new.stride):
            yield top, rows


def _tiles(old: _Buffer, new: _Buffer) -> set[tuple[int, int]]:
    """Which tiles, as (column, band), differ."""
    found: set[tuple[int, int]] = set()
    step, stride = TILE * 4, new.stride
    for top, rows in _bands(old, new):
        band = top // BAND
        differ: set[int] = set()
        # Every fourth row shows nearly every change. Only if none does, look at all of them.
        for every in (4, 1):
            for y in range(top, top + rows, every):
                a, b = old.memory[y * stride:(y + 1) * stride], new.memory[y * stride:(y + 1) * stride]
                if a != b:
                    differ.update(x for x in range(0, stride, step) if x not in differ and a[x:x + step] != b[x:x + step])
                    if len(differ) * step >= stride:
                        break
            if differ:
                break
        found.update((x // step, band) for x in differ)
    return found


def _around(tiles: set[tuple[int, int]], size: tuple[int, int]) -> Box | None:
    if not tiles:
        return None
    columns, bands = [c for c, _ in tiles], [b for _, b in tiles]
    x, y = min(columns) * TILE, min(bands) * BAND
    return Box(x, y, (max(columns) + 1) * TILE - x, (max(bands) + 1) * BAND - y).within(*size)


def _locate(old: Frame, new: Frame, box: Box) -> Box | None:
    """The one place where exactly this patch is now, if there is just one."""
    if (old.width, old.height) != (new.width, new.height) or box.width < 8 or box.height < 4:
        return None
    lines = [(len(set(memoryview(line).cast("I"))), y) for y in range(box.height)
             if (line := old.row(box.x, box.y + y, box.width))]
    colours, best = max(lines)
    if colours < 2:  # plain colour is everywhere
        return None
    memory, needle, stride = new._lease.buffer.memory, old.row(box.x, box.y + best, box.width), new.width * 4
    found: Box | None = None
    at = memory.find(needle)
    while at >= 0:
        x, y = at % stride // 4, at // stride - best
        if at % 4 == 0 and x + box.width <= new.width and 0 <= y <= new.height - box.height and all(
                old.row(box.x, box.y + r, box.width) == new.row(x, y + r, box.width) for r in range(box.height)):
            if found:
                return None
            found = Box(x, y, box.width, box.height)
        at = memory.find(needle, at + 4 - at % 4)
    return found


def jpeg(frame: Frame) -> bytes:
    """For a model: exactly like picture.take()."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib

    def image(data: bytearray, alpha: bool, width: int, height: int, stride: int) -> GdkPixbuf.Pixbuf:
        return GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(bytes(data)), GdkPixbuf.Colorspace.RGB, alpha, 8, width, height, stride)

    data = bytearray(frame.pixels)
    data[3::4] = b"\xff" * (len(data) // 4)
    small = picture.square(image(data, True, frame.width, frame.height, frame.width * 4))
    wide, high, stride = small.get_width(), small.get_height(), small.get_rowstride()
    data = bytearray(small.get_pixels().ljust(stride * high, b"\0"))
    for y in range(high):  # from blue, green, red to red, green, blue: making it small does not mind the order
        row = data[y * stride:y * stride + wide * 3]
        row[0::3], row[2::3] = row[2::3], row[0::3]
        data[y * stride:y * stride + wide * 3] = row
    ok, written = image(data, False, wide, high, stride).save_to_bufferv("jpeg", ["quality"], ["75"])
    if not ok:
        raise WatchError("could not write the picture")
    return bytes(written)


# --- Talking to the compositor ---------------------------------------------------------------------

_LIST, _SOURCES = "ext_foreign_toplevel_list_v1", "ext_foreign_toplevel_image_capture_source_manager_v1"
_COPIES = "ext_image_copy_capture_manager_v1"
_XRGB = 1  # wl_shm: blue, green, red, unused
_BAD_BUFFER = 1  # the reason a copy fails when the window has a new size


class _Stopped(Exception):
    """close() was called."""


@dataclass(frozen=True)
class _Event:
    sender: int
    code: int
    body: bytes

    def numbers(self) -> tuple[int, ...]:
        return struct.unpack(f"={len(self.body) // 4}I", self.body)

    def text(self, at: int = 0) -> str:
        size, = struct.unpack_from("=I", self.body, at)
        return self.body[at + 4:at + 3 + size].decode(errors="replace")


def _string(text: str) -> bytes:
    raw = text.encode() + b"\0"
    return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


class _Wire:
    """Requests out, events in."""

    def __init__(self, stop: int, patience: Callable[[], float]) -> None:
        self.patience = patience  # how long to wait for the next change; raises WatchError when it is over
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        name = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
        self.socket.connect(os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), name))  # an absolute name wins
        self.stop, self.waiting, self.last = stop, b"", 1
        self.poll = select.poll()
        self.poll.register(self.socket, select.POLLIN)
        self.poll.register(stop, select.POLLIN)

    def new(self) -> int:
        self.last += 1
        return self.last

    def send(self, target: int, code: int, *numbers: int, body: bytes = b"", file: int | None = None) -> None:
        body = body or struct.pack(f"={len(numbers)}I", *numbers)
        message = struct.pack("=IHH", target, code, 8 + len(body)) + body
        extra = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [file]))] if file is not None else []
        self.socket.sendmsg([message], extra)

    def create(self, target: int, code: int, *numbers: int) -> int:
        """Requests whose first argument is the new object."""
        made = self.new()
        self.send(target, code, made, *numbers)
        return made

    def event(self, seconds: float | None = None) -> _Event:
        while True:
            if len(self.waiting) >= 8:
                sender, code, size = struct.unpack_from("=IHH", self.waiting)
                if size < 8:
                    raise WatchError("the compositor answered nonsense")
                if len(self.waiting) >= size:
                    event = _Event(sender, code, self.waiting[8:size])
                    self.waiting = self.waiting[size:]
                    if sender == 1 and code == 0:
                        raise WatchError(f"the compositor refused: {event.text(8)}")
                    return event
            ready = self.poll.poll(1000 * (self.patience() if seconds is None else seconds))
            if any(fd == self.stop for fd, _ in ready):
                raise _Stopped
            if not ready and seconds is not None:
                raise WatchError("the compositor did not answer")
            if not ready:
                continue
            if not (more := self.socket.recv(65536)):
                raise WatchError("the compositor went away")
            self.waiting += more

    def until_done(self) -> Iterator[_Event]:
        """The events that everything sent so far leads to."""
        done = self.create(1, 0)
        while (event := self.event(2)).sender != done:
            yield event


class _Session:
    """Copies of one window, each into a buffer of ours."""

    def __init__(self, wire: _Wire, capture_id: str) -> None:
        self.wire, self.size, self.xrgb = wire, (0, 0), False
        registry = wire.create(1, 1)
        offered = {e.text(4): e.numbers()[0] for e in wire.until_done() if e.sender == registry and e.code == 0}

        def bind(name: str) -> int:
            if name not in offered:
                raise WatchError(f"the compositor has no {name}")
            made = wire.new()
            wire.send(registry, 0, body=struct.pack("=I", offered[name]) + _string(name) + struct.pack("=II", 1, made))
            return made
        sources, copies, self.shared, windows = bind(_SOURCES), bind(_COPIES), bind("wl_shm"), bind(_LIST)
        self.window = 0
        for event in wire.until_done():
            if event.code == 4 and event.sender >= 0xff000000 and event.text() == capture_id:
                self.window = event.sender
        if not self.window:
            raise WatchError("the compositor does not know this window")
        self.id = wire.create(copies, 0, wire.create(sources, 0, self.window), 0)  # 0: without the pointer
        self._offer = (0, 0)
        while not self.size[0]:
            self.heard(wire.event(2))
        if not self.xrgb:
            raise WatchError("the compositor offers no usable picture format")

    def heard(self, event: _Event) -> None:
        """What may come at any time: the window closed or has a new size."""
        if event.sender == self.window and event.code == 0 or event.sender == self.id and event.code == 5:
            raise WatchError("the window closed")
        if event.sender == self.id:
            if event.code == 0:
                width, height = event.numbers()
                self._offer = (width, height)
            elif event.code == 1:
                self.xrgb |= event.numbers()[0] == _XRGB
            elif event.code == 4:
                self.size = self._offer

    def buffer(self) -> _Buffer:
        made = _Buffer(self.size)
        pool = self.wire.new()
        self.wire.send(self.shared, 0, pool, made.bytes, file=made.file)
        os.close(made.file)
        made.id = self.wire.create(pool, 0, 0, *made.size, made.stride, _XRGB)
        self.wire.send(pool, 1)
        return made

    def forget(self, buffer: _Buffer) -> None:
        self.wire.send(buffer.id, 0)

    def copy(self, buffer: _Buffer) -> float | None:
        """Waits until the window has been drawn again. Returns when that was, or None if its size changed."""
        frame = self.wire.create(self.id, 0)
        self.wire.send(frame, 1, buffer.id)
        self.wire.send(frame, 2, 0, 0, *buffer.size)
        self.wire.send(frame, 3)
        drawn = 0.0
        try:
            while self.size == buffer.size:
                event = self.wire.event()
                self.heard(event)
                if event.sender != frame:
                    continue
                if event.code == 2:
                    high, low, nanos = event.numbers()
                    drawn = (high << 32 | low) + nanos / 1e9
                elif event.code == 3:
                    now = time.monotonic()
                    return drawn if now - 1 < drawn <= now else now
                elif event.code == 4:
                    if event.numbers()[0] != _BAD_BUFFER:
                        raise WatchError("the compositor could not copy the window")
                    while self.size == buffer.size:  # it says the new size before or just after
                        self.heard(self.wire.event(1))
            return None
        finally:
            self.wire.send(frame, 0)


# --- Watching --------------------------------------------------------------------------------------

@dataclass
class _Pulse:
    """Of one tile: since when it has been changing without a longer pause."""
    ticking: float
    flowing: float
    last: float

    def beat(self, now: float) -> None:
        self.ticking = now if now - self.last > TICK else self.ticking
        self.flowing = now if now - self.last > FLOW else self.flowing
        self.last = now

    def ticks(self, now: float) -> bool:
        return self.last - self.ticking >= STEADY and now - self.last <= TICK

    def flows(self, now: float) -> bool:
        return self.last - self.flowing >= STEADY and now - self.last <= FLOW


@dataclass(frozen=True)
class _Key:
    frame: Frame
    weight: int


class Watcher:
    """with Watcher(window) as eyes: ...   Its own thread keeps the newest picture ready."""

    def __init__(self, window: Window, fps: int = 30) -> None:
        if not isinstance(window, Client) or not window.capture_id:
            raise WatchError("this window has no number to watch it by")
        if guard.is_terminal(window) or is_blocked(window):
            raise WatchError("this app is private")
        self.window, self.pause = window, 1 / max(1, fps)
        self.problem = ""  # why there are no pictures (any more)
        self.copied = self.dropped = 0
        self._asked = time.monotonic()
        self._news = threading.Condition()
        self._latest: Frame | None = None
        self._keys: list[_Key] = []
        self._gathered = 0      # tiles changed since the last kept picture
        self._last_news = 0.0   # when something changed that does not tick or flow
        self._last_moved = 0.0  # the same, or something ticked
        self._last_key = 0.0
        self._pulses: dict[tuple[int, int], _Pulse] = {}
        self._buffers: list[_Buffer] = []
        self._closed = self._over = False
        self._stop = os.eventfd(0, os.EFD_CLOEXEC | os.EFD_NONBLOCK)
        self._thread = threading.Thread(target=self._run, name="watch", daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        """Stops at once and forgets every picture. May be called twice and from any thread."""
        with self._news:
            if self._closed:
                return
            self._closed = True
            self._forget("closed")
            if self._over or self._thread.ident is None:
                os.close(self._stop)
            else:
                os.eventfd_write(self._stop, 1)  # the thread closes it

    # What callers ask

    def latest(self, wait: float = 0) -> Frame | None:
        """The newest picture. `wait` only matters just after the start. None: take a single picture instead."""
        with self._news:
            self._asked = time.monotonic()
            self._news.wait_for(lambda: self._latest or self.problem, wait)
            return self._latest

    def settle(self, timeout: float = 3, react: float = 0.5, since: float | None = None) -> Frame | None:
        """Call right after an action. Waits up to `react` for the first change, then until all is calm.
        What never stops moving, such as a video, does not hold it up. `since`: when the action began."""
        began = time.monotonic()
        since = began if since is None else since
        with self._news:
            self._asked = time.monotonic()
            while not self.problem:
                now = time.monotonic()
                until = self._last_moved + CALM if self._last_moved >= since else began + react
                until = min(until, began + timeout)
                if now >= until:
                    break
                self._news.wait(until - now)
            return self._latest

    def changed(self, since: float) -> bool:
        """Whether anything was drawn after that, other than what never stops changing."""
        with self._news:
            self._asked = time.monotonic()
            return self._last_news > 0 and self._last_news >= since

    def key_frames(self, since: float, limit: int = KEYS) -> list[Frame]:
        """Pictures of what has been on the screen since then and is gone now, oldest first."""
        with self._news:
            self._asked = time.monotonic()
            seen = [self._latest] if self._latest else []
            kept: list[Frame] = []
            for key in reversed(self._keys):
                if key.frame.at >= since and not any(_alike(key.frame, other) for other in seen):
                    seen.append(key.frame)
                    kept.append(key.frame)
            return kept[:limit][::-1]

    def find(self, old: Frame, box: Box) -> Match:
        """Just before a tap: is what was there in the old picture still there, and if not, where?"""
        with self._news:
            self._asked = time.monotonic()
            new, now = self._latest, time.monotonic()
            steady = {tile for tile, p in self._pulses.items() if p.ticks(now)}
        box = box.within(old.width, old.height)
        if not new or (old.width, old.height) != (new.width, new.height):
            return Match("changed", box)
        if same_at(old, new, box):
            # Rows of a list can have equal buttons, so what stands beside it has to be the same too.
            beside = [Box(x, box.y, TILE, box.height).within(new.width, new.height)
                      for x in range(max(0, box.x - STRIP) // TILE * TILE, min(new.width, box.right + STRIP), TILE)]
            still = all(same_at(old, new, part) or _covers(part) <= steady for part in beside)
            return Match("same" if still else "changed", box)
        if there := _locate(old, new, box):
            return Match("moved", there)
        return Match("restless" if _covers(box) & steady else "changed", box)

    # In the thread

    def _patience(self) -> float:
        if (left := self._asked + UNUSED - time.monotonic()) <= 0:
            raise WatchError(IDLE)
        return left

    def _forget(self, problem: str) -> None:
        self.problem = self.problem or problem
        self._latest = None
        self._keys.clear()
        self._buffers.clear()
        self._pulses.clear()
        self._news.notify_all()

    def _run(self) -> None:
        wire: _Wire | None = None
        problem = "stopped"
        try:
            wire = _Wire(self._stop, self._patience)
            self._watch(_Session(wire, self.window.capture_id))
        except _Stopped:
            pass
        except (WatchError, OSError, struct.error, ValueError) as e:
            problem = str(e) or type(e).__name__
        finally:
            if wire:
                wire.socket.close()
            with self._news:
                self._forget(problem)
                self._over = True
                if self._closed:
                    os.close(self._stop)

    def _watch(self, session: _Session) -> None:
        due = time.monotonic()
        while True:
            buffer = self._empty(session)
            if not buffer:  # callers hold them all
                self.dropped += 1
            else:
                drawn = session.copy(buffer)
                if drawn is None:
                    continue  # a new size: begin again with other buffers
                self.copied += 1
                self._take(buffer, drawn)
            self._patience()
            now = time.monotonic()
            due = max(due + self.pause, now)
            if select.select([self._stop], [], [], due - now)[0]:
                raise _Stopped

    def _empty(self, session: _Session) -> _Buffer | None:
        with self._news:
            for old in [b for b in self._buffers if b.size != session.size]:
                session.forget(old)
                self._buffers.remove(old)
            for _ in range(2):
                if found := next((b for b in self._buffers if b.free), None):
                    return found
                if len(self._buffers) < BUFFERS and not self._closed:
                    self._buffers.append(session.buffer())
                    return self._buffers[-1]
                if self._keys:
                    self._keys.pop(0)
            return None

    def _take(self, buffer: _Buffer, drawn: float) -> None:
        old = self._latest
        fits = old is not None and (old.width, old.height) == buffer.size
        tiles = _tiles(old._lease.buffer, buffer) if fits else set[tuple[int, int]]()
        if fits and not tiles:
            return  # drawn again, but the same
        buffer.free = False
        lease = _Lease(buffer)
        with self._news:
            if self._closed:
                return
            fresh, real = 0, False
            for tile in tiles:
                pulse = self._pulses.setdefault(tile, _Pulse(drawn, drawn, drawn))
                pulse.beat(drawn)
                fresh += not pulse.flows(drawn)
                real = real or not pulse.ticks(drawn)
            frame = Frame(drawn, *buffer.size, _around(tiles, buffer.size), lease, fresh)
            if not fits:
                self._pulses.clear()
                self._keys.clear()
                self._last_news = self._last_moved = drawn if old else 0.0
            elif fresh:
                if drawn - self._last_moved >= CALM / 2:  # it was at rest until now
                    self._keep(old)
                    self._gathered = fresh
                    self._keep(frame)
                else:
                    self._gathered += fresh
                    if drawn - self._last_key >= PULSE:
                        self._keep(frame)
                self._last_moved = drawn
                self._last_news = drawn if real else self._last_news
            self._latest = frame
            self._news.notify_all()

    def _keep(self, frame: Frame) -> None:
        self._last_key, weight, self._gathered = frame.at, self._gathered, 0
        self._keys = [k for k in self._keys if frame.at - k.frame.at < REMEMBER and k.frame is not frame]
        self._keys.append(_Key(frame, weight))
        if len(self._keys) > KEYS:
            self._keys.remove(min(self._keys[:-1], key=lambda k: k.weight))


def _alike(a: Frame, b: Frame) -> bool:
    if (a.width, a.height) != (b.width, b.height):
        return False
    different = 0
    for top, rows in _bands(a._lease.buffer, b._lease.buffer):
        for y in range(top, top + rows):
            one, two = a.row(0, y, a.width), b.row(0, y, b.width)
            if one != two:
                different += sum(p != q for p, q in zip(memoryview(one).cast("I"), memoryview(two).cast("I")))
                if different >= SMALL:
                    return False
    return True


def _covers(box: Box) -> set[tuple[int, int]]:
    return {(x, y) for x in range(box.x // TILE, (max(box.right, box.x + 1) - 1) // TILE + 1)
            for y in range(box.y // BAND, (max(box.bottom, box.y + 1) - 1) // BAND + 1)}
