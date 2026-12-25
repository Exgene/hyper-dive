"""The live view, against a small imitation of the compositor that speaks the same messages."""
from __future__ import annotations

import mmap
import os
import socket
import struct
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from hyperdive import watch
from hyperdive.hypr import Client
from hyperdive.watch import Box, Watcher, WatchError

WINDOW = Client("0x1", "app", "App", 1, 0, 0, 256, 128, capture_id="abc")
HANDLE = 0xff000001
GLOBALS = ("wl_shm", "ext_foreign_toplevel_list_v1", "ext_foreign_toplevel_image_capture_source_manager_v1",
           "ext_image_copy_capture_manager_v1")


@dataclass
class Shared:
    memory: mmap.mmap
    width: int
    height: int


class Compositor(threading.Thread):
    """Copies the window when it was drawn since the last copy, like the real one."""

    def __init__(self, folder: Path, offered: tuple[str, ...] = GLOBALS) -> None:
        super().__init__(daemon=True)
        self.offered, self.size, self.fresh, self.told = offered, (256, 128), True, (0, 0)
        self.pixels = bytearray(b"\xff\xff\xff\x00" * (256 * 128))
        self.kinds: dict[int, str] = {1: "display"}
        self.buffers: dict[int, Shared] = {}
        self.wanted: dict[int, int] = {}  # copies asked for: buffer of each
        self.session = 0
        self.lock = threading.RLock()
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(folder / "wl"))
        self.server.listen()
        self.link: socket.socket | None = None
        self.start()

    def send(self, target: int, code: int, body: bytes = b"") -> None:
        self.link.sendall(struct.pack("=IHH", target, code, 8 + len(body)) + body)

    @staticmethod
    def text(value: str) -> bytes:
        raw = value.encode() + b"\0"
        return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)

    def fill(self, box: Box, colour: bytes) -> None:
        """Draw a rectangle."""
        with self.lock:
            for y in range(box.y, box.bottom):
                at = (y * self.size[0] + box.x) * 4
                self.pixels[at:at + box.width * 4] = colour * box.width
            self.fresh = True
            self.copy()

    def text_at(self, x: int, y: int, seed: int = 1) -> None:
        """Something with a look of its own, 40 x 16."""
        with self.lock:
            for row in range(16):
                at = ((y + row) * self.size[0] + x) * 4
                self.pixels[at:at + 160] = b"".join(bytes(((column * row * seed) % 7 * 30, column * 5 % 250, seed * 9, 0)) for column in range(40))
            self.fresh = True
            self.copy()

    def resize(self, width: int, height: int) -> None:
        with self.lock:
            self.size, self.pixels, self.fresh = (width, height), bytearray(b"\1\2\3\0" * (width * height)), True
            self.offer()
            self.copy()

    def offer(self) -> None:
        self.send(self.session, 0, struct.pack("=II", *self.size))
        self.send(self.session, 1, struct.pack("=I", 1))
        self.send(self.session, 4)

    def copy(self) -> None:
        if not self.fresh:
            return
        for frame, number in list(self.wanted.items()):
            del self.wanted[frame]
            buffer = self.buffers[number]
            if (buffer.width, buffer.height) != self.size:
                self.send(frame, 4, struct.pack("=I", 1))
                continue
            buffer.memory[:] = bytes(self.pixels)
            self.fresh = False
            seconds = time.monotonic()
            self.send(frame, 2, struct.pack("=III", 0, int(seconds), int(seconds % 1 * 1e9)))
            self.send(frame, 3)

    def run(self) -> None:
        self.link, _ = self.server.accept()
        waiting, files = b"", list[int]()
        while True:
            try:
                more, extra, _, _ = self.link.recvmsg(65536, 256)
            except OSError:
                return
            if not more:
                return
            for _, _, raw in extra:
                files += struct.unpack(f"={len(raw) // 4}i", raw)
            waiting += more
            while len(waiting) >= 8 and len(waiting) >= (size := struct.unpack_from("=IHH", waiting)[2]):
                target, code, _ = struct.unpack_from("=IHH", waiting)
                with self.lock:
                    self.handle(self.kinds.get(target, ""), target, code, waiting[8:size], files)
                waiting = waiting[size:]

    def handle(self, kind: str, target: int, code: int, body: bytes, files: list[int]) -> None:
        numbers = struct.unpack(f"={len(body) // 4}I", body)
        match kind, code:
            case "display", 1:
                self.kinds[numbers[0]] = "registry"
                for number, name in enumerate(self.offered):
                    self.send(numbers[0], 0, struct.pack("=I", number) + self.text(name) + struct.pack("=I", 1))
            case "display", 0:
                self.send(numbers[0], 0, struct.pack("=I", 0))
            case "registry", 0:
                self.kinds[numbers[-1]] = self.offered[numbers[0]]
                if "list" in self.offered[numbers[0]]:
                    self.send(numbers[-1], 0, struct.pack("=I", HANDLE))
                    self.send(HANDLE, 2, self.text("App"))
                    self.send(HANDLE, 4, self.text("abc"))
                    self.send(HANDLE, 1)
            case "ext_image_copy_capture_manager_v1", 0:
                self.kinds[numbers[0]], self.session = "session", numbers[0]
                self.offer()
            case "wl_shm", 0:
                self.kinds[numbers[0]] = "pool"
                self.kinds[-numbers[0]] = str(files.pop(0))
            case "pool", 0:
                file = int(self.kinds[-target])
                self.buffers[numbers[0]] = Shared(mmap.mmap(file, numbers[4] * numbers[3]), numbers[2], numbers[3])
                os.close(file)
            case "session", 0:
                self.kinds[numbers[0]] = "frame"
            case "frame", 1:
                self.told = (target, numbers[0])
            case "frame", 3:
                self.wanted[target] = self.told[1]
                self.copy()
            case "frame", 0:
                self.wanted.pop(target, None)


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Compositor]:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wl")
    yield Compositor(tmp_path)


def soon(check: object, seconds: float = 2) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.005)
    return False


def test_only_a_window_that_is_drawn_again_is_copied(desk: Compositor) -> None:
    with Watcher(WINDOW) as eyes:
        first = eyes.latest(1)
        assert (first.width, first.height, first.changed) == (256, 128, None)
        assert bytes(first.pixels) == bytes(desk.pixels)
        time.sleep(0.15)
        assert eyes.copied == 1 and not eyes.changed(0)
        desk.fill(Box(70, 40, 10, 10), b"\0\0\xff\0")
        assert soon(lambda: eyes.latest() is not first)
        assert eyes.latest().changed == Box(64, 32, 64, 32)
        assert bytes(eyes.latest().pixels) == bytes(desk.pixels)
        assert first.row(70, 40, 1) == b"\xff\xff\xff\0"  # the old picture is untouched
        newest = eyes.latest()
        desk.fill(Box(0, 0, 1, 1), b"\xff\xff\xff\0")  # drawn again, but the same
        assert soon(lambda: eyes.copied == 3)
        assert eyes.latest() is newest


def test_a_change_between_the_sampled_rows_is_seen(desk: Compositor) -> None:
    with Watcher(WINDOW) as eyes:
        first = eyes.latest(1)
        desk.fill(Box(3, 33, 1, 1), b"\0\0\0\0")
        assert soon(lambda: eyes.latest() is not first)
        assert eyes.latest().changed == Box(0, 32, 64, 32)


def test_pace_and_memory_are_limited(desk: Compositor) -> None:
    with Watcher(WINDOW, fps=20) as eyes:
        eyes.latest(1)
        began, held, shade = time.monotonic(), [], 0
        while time.monotonic() - began < 0.6:
            shade += 1
            desk.fill(Box(0, 0, 256, 128), bytes((shade % 256, 0, 0, 0)))
            held.append(eyes.latest())
            time.sleep(0.004)
        assert eyes.copied <= 14
        assert len(eyes._buffers) <= watch.BUFFERS
        assert eyes.dropped  # the caller kept every picture
        held.clear()
        copied = eyes.copied
        desk.fill(Box(0, 0, 256, 128), b"\7\7\7\0")
        assert soon(lambda: eyes.copied > copied)


def test_settle_waits_for_the_change_and_then_for_calm(desk: Compositor) -> None:
    with Watcher(WINDOW) as eyes:
        first = eyes.latest(1)
        began = time.monotonic()
        assert eyes.settle(2, react=0.2) is first
        assert 0.15 < time.monotonic() - began < 0.4

        def draw() -> None:
            for shade in range(5):
                time.sleep(0.08)
                desk.fill(Box(0, 0, 200, 100), bytes((shade, 0, 0, 0)))
        threading.Thread(target=draw, daemon=True).start()
        rest = eyes.settle(3)
        assert rest.row(0, 0, 1)[0] == 4
        assert soon(lambda: eyes.latest() is rest)


def test_what_never_stops_does_not_hold_up_settle(desk: Compositor, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch, "STEADY", 0.4)
    over = threading.Event()

    def video() -> None:
        shade = 0
        while not over.wait(0.03):
            shade = (shade + 60) % 240
            desk.fill(Box(0, 0, 64, 32), bytes((shade, 0, 0, 0)))
    with Watcher(WINDOW) as eyes:
        eyes.latest(1)
        threading.Thread(target=video, daemon=True).start()
        time.sleep(0.8)
        desk.fill(Box(128, 64, 20, 20), b"\0\0\0\0")
        began = time.monotonic()
        eyes.settle(3, since=began - 0.05)
        assert time.monotonic() - began < 0.8
        assert not eyes.changed(time.monotonic() - 0.1)
        old = eyes.latest()
        time.sleep(0.1)
        assert eyes.find(old, Box(10, 5, 30, 20)).kind == "restless"
        over.set()


def test_short_lived_things_are_kept(desk: Compositor) -> None:
    with Watcher(WINDOW) as eyes:
        eyes.latest(1)
        time.sleep(0.2)
        since = time.monotonic()
        desk.fill(Box(100, 50, 40, 20), b"\0\xff\0\0")
        time.sleep(0.09)
        desk.fill(Box(100, 50, 40, 20), b"\xff\xff\xff\0")
        eyes.settle(1, since=since)
        assert eyes.changed(since) and not eyes.changed(time.monotonic())
        kept = eyes.key_frames(since)
        assert [f.row(110, 60, 1) for f in kept] == [b"\0\xff\0\0"]
        assert eyes.key_frames(time.monotonic()) == []


def test_find_before_a_tap(desk: Compositor) -> None:
    desk.text_at(40, 20)
    box = Box(35, 18, 50, 20)
    with Watcher(WINDOW) as eyes:
        old = eyes.latest(1)
        assert eyes.find(old, box).kind == "same"

        def after(change: object) -> watch.Match:
            before = eyes.latest()
            change()
            assert soon(lambda: eyes.latest() is not before)
            return eyes.find(old, box)
        assert after(lambda: desk.fill(Box(150, 20, 30, 16), b"\0\0\0\0")).kind == "changed"  # another row now
        assert after(lambda: desk.fill(Box(150, 20, 30, 16), b"\xff\xff\xff\0")).kind == "same"

        def move() -> None:
            with desk.lock:
                desk.pixels[:] = b"\xff\xff\xff\0" * (256 * 128)
                desk.text_at(90, 71)
        match = after(move)
        assert (match.kind, match.box) == ("moved", Box(85, 69, 50, 20))
        assert after(lambda: desk.text_at(10, 20)).kind == "changed"  # two that look the same: which one?
        assert eyes.find(old, Box(0, 100, 0, 0)).kind in ("same", "changed")


def test_a_new_size_and_the_end(desk: Compositor) -> None:
    eyes = Watcher(WINDOW).__enter__()
    old = eyes.latest(1)
    desk.resize(300, 90)
    assert soon(lambda: eyes.latest() and eyes.latest().width == 300)
    assert eyes.find(old, Box(0, 0, 9, 9)).kind == "changed"
    with desk.lock:
        desk.send(HANDLE, 0)
    assert soon(lambda: eyes.problem == "the window closed")
    assert eyes.latest() is None and eyes.settle(1) is None and eyes.key_frames(0) == []
    eyes.close()
    eyes.close()


def test_close_stops_at_once_from_another_thread(desk: Compositor) -> None:
    eyes = Watcher(WINDOW).__enter__()
    eyes.latest(1)
    waiting = threading.Thread(target=eyes.settle, args=(5, 5))
    waiting.start()
    began = time.monotonic()
    threading.Thread(target=eyes.close).start()
    waiting.join(1)
    eyes._thread.join(1)
    assert time.monotonic() - began < 0.3 and not eyes._thread.is_alive()
    assert eyes.latest() is None


def test_without_the_protocol_there_is_no_picture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wl")
    with Watcher(WINDOW) as eyes:
        assert eyes.latest(1) is None and eyes.problem
    Compositor(tmp_path, GLOBALS[:2])
    with Watcher(WINDOW) as eyes:
        assert eyes.latest(1) is None and "has no ext_" in eyes.problem


@pytest.mark.parametrize("app", ["ghostty", "org.keepassxc.KeePassXC"])
def test_private_windows_are_never_watched(app: str) -> None:
    with pytest.raises(WatchError):
        Watcher(Client("0x1", app, "", 1, 0, 0, 9, 9, capture_id="abc"))


def test_jpeg_has_the_right_colours(desk: Compositor) -> None:
    gi = pytest.importorskip("gi")
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    desk.fill(Box(0, 0, 256, 128), b"\x10\x80\xf0\0")  # an orange, as blue, green, red
    with Watcher(WINDOW) as eyes:
        data = watch.jpeg(eyes.latest(1))
    loader = GdkPixbuf.PixbufLoader()
    loader.write(data)
    loader.close()
    image = loader.get_pixbuf()
    assert image.get_width() == 1280
    assert all(abs(a - b) < 6 for a, b in zip(image.get_pixels()[:3], (0xf0, 0x80, 0x10)))
