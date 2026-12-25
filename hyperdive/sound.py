"""The volume of one app's own audio streams, through libpulse (PulseAudio, or PipeWire posing as it).

Never touches an output device or another app. One connection is kept, so looking takes well under
a millisecond where starting pactl takes ten. Blocks; may be called from any thread.
"""
from __future__ import annotations

import ctypes
import functools
import os
import threading
import time
from ctypes import CFUNCTYPE, POINTER, Structure, byref, c_char_p, c_int, c_uint8, c_uint32, c_uint64, c_void_p
from collections.abc import Callable
from dataclasses import dataclass

FULL = 0x10000  # 100%
NO_AUTOSPAWN, READY, FAILED = 1, 4, 5
CONNECT = 1.0   # longest wait for the server to let us in
Ask = Callable[[ctypes.CDLL, int], list[int | None]]  # starts operations and returns them


@dataclass(frozen=True)
class Stream:
    index: int
    process: int
    levels: tuple[int, ...]  # one per channel, FULL is 100%
    muted: bool

    @property
    def volume(self) -> float:
        return max(self.levels, default=0) / FULL


# ---------------------------------------------------------------- libpulse's own layout, which is stable

class _Levels(Structure):
    _fields_ = [("channels", c_uint8), ("values", c_uint32 * 32)]


class _Map(Structure):
    _fields_ = [("channels", c_uint8), ("map", c_int * 32)]


class _Sample(Structure):
    _fields_ = [("format", c_int), ("rate", c_uint32), ("channels", c_uint8)]


class _SinkInput(Structure):
    _fields_ = [("index", c_uint32), ("name", c_char_p), ("owner_module", c_uint32), ("client", c_uint32),
                ("sink", c_uint32), ("sample", _Sample), ("map", _Map), ("volume", _Levels),
                ("buffer_usec", c_uint64), ("sink_usec", c_uint64), ("resample_method", c_char_p),
                ("driver", c_char_p), ("mute", c_int), ("proplist", c_void_p)]


class _Client(Structure):
    _fields_ = [("index", c_uint32), ("name", c_char_p), ("owner_module", c_uint32), ("driver", c_char_p),
                ("proplist", c_void_p)]


_ON_INPUT = CFUNCTYPE(None, c_void_p, POINTER(_SinkInput), c_int, c_void_p)
_ON_CLIENT = CFUNCTYPE(None, c_void_p, POINTER(_Client), c_int, c_void_p)
_ON_DONE = CFUNCTYPE(None, c_void_p, c_int, c_void_p)


@functools.cache
def _library() -> ctypes.CDLL:
    try:
        lib = ctypes.CDLL("libpulse.so.0")
    except OSError as e:
        raise RuntimeError("libpulse is not installed, so the volume of an app cannot be changed") from e
    p, i, u, s = c_void_p, c_int, c_uint32, c_char_p
    for name, result, *takes in (
            ("mainloop_new", p), ("mainloop_get_api", p, p), ("mainloop_free", None, p),
            ("mainloop_prepare", i, p, i), ("mainloop_poll", i, p), ("mainloop_dispatch", i, p),
            ("context_new", p, p, s), ("context_connect", i, p, s, i, p), ("context_get_state", i, p),
            ("context_disconnect", None, p), ("context_unref", None, p), ("operation_unref", None, p),
            ("proplist_gets", s, p, s),
            ("context_get_sink_input_info_list", p, p, _ON_INPUT, p),
            ("context_get_client_info_list", p, p, _ON_CLIENT, p),
            ("context_set_sink_input_volume", p, p, u, POINTER(_Levels), _ON_DONE, p),
            ("context_set_sink_input_mute", p, p, u, i, _ON_DONE, p)):
        function = getattr(lib, "pa_" + name)
        function.restype, function.argtypes = result, takes
    return lib


class Sound:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.loop: int | None = None
        self.context: int | None = None
        self.waiting = 0
        self.refused = False
        self.found: list[tuple[Stream, int]] = []  # with the client that owns it
        self.clients: dict[int, int] = {}          # client -> process
        # Kept as long as we live: libpulse may call them late.
        self.on_input, self.on_client, self.on_done = _ON_INPUT(self._input), _ON_CLIENT(self._client), _ON_DONE(self._done)

    def streams(self, process: int, patience: float = 1.0) -> list[Stream]:
        """What this app is playing, from itself or its helper processes."""
        with self.lock:
            self.found, self.clients = [], {}
            self._run(patience, lambda lib, c: [lib.pa_context_get_sink_input_info_list(c, self.on_input, None),
                                                lib.pa_context_get_client_info_list(c, self.on_client, None)])
            found = [Stream(s.index, s.process or self.clients.get(client, 0), s.levels, s.muted)
                     for s, client in self.found]
        return [s for s in found if _same_app(s.process, process)]

    def set_volume(self, stream: Stream, volume: float) -> None:
        loudest = max(stream.levels, default=0)
        # Keep the balance between left and right.
        levels = [round(FULL * volume * (v / loudest if loudest else 1)) for v in stream.levels]
        new = _Levels(len(levels), (c_uint32 * 32)(*levels))
        self._change(lambda lib, c: [lib.pa_context_set_sink_input_volume(c, stream.index, byref(new), self.on_done, None)])

    def set_mute(self, stream: Stream, muted: bool) -> None:
        self._change(lambda lib, c: [lib.pa_context_set_sink_input_mute(c, stream.index, muted, self.on_done, None)])

    def _change(self, ask: Ask) -> None:
        with self.lock:
            self.refused = False
            self._run(1.0, ask)
            if self.refused:
                raise RuntimeError("the sound server refused to change this")

    # ---- the connection

    def _run(self, patience: float, ask: Ask) -> None:
        """Send requests and wait for all answers."""
        lib = _library()
        if self.context is None or lib.pa_context_get_state(self.context) != READY:
            self._connect(lib)
        end = time.monotonic() + patience
        operations = ask(lib, self.context)
        self.waiting = len(operations)
        for o in filter(None, operations):
            lib.pa_operation_unref(o)
        try:
            if None in operations:
                raise RuntimeError("the sound server went away")
            while self.waiting:
                self._step(lib, end)
        except RuntimeError:
            self._close(lib)  # so that late answers cannot be taken for new ones
            raise

    def _connect(self, lib: ctypes.CDLL) -> None:
        self._close(lib)
        self.loop = lib.pa_mainloop_new()
        self.context = lib.pa_context_new(lib.pa_mainloop_get_api(self.loop), b"hyper-dive")
        end = time.monotonic() + CONNECT
        try:
            if lib.pa_context_connect(self.context, None, NO_AUTOSPAWN, None) < 0:
                raise RuntimeError("there is no sound server")
            while lib.pa_context_get_state(self.context) != READY:
                self._step(lib, end)
        except RuntimeError:
            self._close(lib)
            raise

    def _step(self, lib: ctypes.CDLL, end: float) -> None:
        left = end - time.monotonic()
        if left <= 0:
            raise RuntimeError("the sound server does not answer")
        if (lib.pa_mainloop_prepare(self.loop, int(left * 1e6) + 1) < 0 or lib.pa_mainloop_poll(self.loop) < 0
                or lib.pa_mainloop_dispatch(self.loop) < 0 or lib.pa_context_get_state(self.context) >= FAILED):
            raise RuntimeError("the sound server went away")

    def _close(self, lib: ctypes.CDLL) -> None:
        if self.context is not None:
            lib.pa_context_disconnect(self.context)
            lib.pa_context_unref(self.context)
        if self.loop is not None:
            lib.pa_mainloop_free(self.loop)
        self.context = self.loop = None
        self.waiting = 0

    # ---- answers

    def _input(self, context: int, info, last: int, data: int) -> None:
        if last:
            self.waiting -= 1
            return
        i = info.contents
        self.found.append((Stream(i.index, _process(i.proplist), tuple(i.volume.values[:i.volume.channels]),
                                  bool(i.mute)), i.client))

    def _client(self, context: int, info, last: int, data: int) -> None:
        if last:
            self.waiting -= 1
        else:
            self.clients[info.contents.index] = _process(info.contents.proplist)

    def _done(self, context: int, success: int, data: int) -> None:
        self.waiting -= 1
        self.refused = self.refused or not success


def _process(properties: int) -> int:
    said = _library().pa_proplist_gets(properties, b"application.process.id") or b""
    return int(said) if said.isdigit() else 0


def _same_app(process: int, app: int) -> bool:
    """Whether this process is the app or one of its helpers, and not a program that it started."""
    if not process or not app or not _same_program(process, app):
        return False
    for _ in range(20):
        if process == app:
            return True
        if process <= 1:
            return False
        process = _parent(process)
    return False


def _same_program(a: int, b: int) -> bool:
    try:
        return os.readlink(f"/proc/{a}/exe") == os.readlink(f"/proc/{b}/exe")
    except OSError:  # a sandboxed helper may hide it, but not its short name
        return _name(a) == _name(b) != ""


def _name(process: int) -> str:
    try:
        with open(f"/proc/{process}/comm") as f:
            return f.read()
    except OSError:
        return ""


def _parent(process: int) -> int:
    try:
        with open(f"/proc/{process}/stat") as f:
            return int(f.read().rpartition(")")[2].split()[1])
    except (OSError, IndexError, ValueError):
        return 0
