"""Control any media player through its own D-Bus interface (MPRIS): no window, pointer or picture needed.

Everything here blocks on D-Bus and may be called from any thread, several at once; from asyncio
use asyncio.to_thread. describe() takes a few ms, control() waits until the player confirms.

What players say cannot be trusted blindly. Chromium and Electron accept volume, shuffle and repeat
without doing anything, move by their own step when asked to seek "by 10 seconds", and use one track
id for every track. So each action is judged by what the player reports afterwards. Volume that a
player only pretends to change is changed on the app's own audio stream instead.
"""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args

try:  # first use from two threads at once would load GLib twice, and its types would not match
    from gi.repository import Gio as _gio, GLib as _glib  # noqa: F401
except ImportError:
    pass

from .sound import Sound, Stream

if TYPE_CHECKING:
    from gi.repository import Gio, GLib

Status = Literal["playing", "paused", "stopped"]
Repeat = Literal["off", "one", "all"]
Verb = Literal["play", "pause", "toggle", "stop", "next", "previous", "seek", "restart",
               "volume", "mute", "unmute", "shuffle", "repeat"]

PREFIX = "org.mpris.MediaPlayer2."
PATH = "/org/mpris/MediaPlayer2"
ROOT, PLAYER = "org.mpris.MediaPlayer2", "org.mpris.MediaPlayer2.Player"
PROPERTIES, DBUS = "org.freedesktop.DBus.Properties", "org.freedesktop.DBus"
PROXIES = ("playerctld",)  # repeats another player instead of being one
LOOPS: dict[str, Repeat] = {"None": "off", "Track": "one", "Playlist": "all"}

LOOK = 0.1       # longest wait for one player's answer when only looking
CHOOSE = 0.5     # and when about to act
SKIP = 5.0       # leave a player that did not answer alone for this long
ANSWER = 2.0     # longest wait for a player to accept a request
CONFIRM = 2.0    # and to then show the effect
LOADING = 8.0    # a track that is on its way may take the network's time
HOLD = 0.1       # a new position must last this long to count
SETTLE = 0.03    # and a new title this long, because the artist follows a moment later
GAP = 1.5        # players come and go between two tracks
ON_SCREEN = "use the controls in its window instead"
NOT_MUTED = "is not muted here and its volume is above 0: look for a mute button in its window"


@dataclass(frozen=True)
class Playing:
    player: str
    app: str
    status: Status
    title: str
    artist: str
    album: str
    position: float | None  # seconds
    length: float | None
    volume: float | None    # 0 to 1, None if unknown
    shuffle: bool | None
    repeat: Repeat | None
    can_seek: bool


@dataclass(frozen=True)
class MediaAction:
    verb: Verb
    amount: float = 0.0     # seconds for seek, 0 to 1 for volume
    relative: bool = False
    setting: str = ""       # shuffle: on, off; repeat: off, one, all
    app: str = ""           # "" picks the most relevant player


@dataclass(frozen=True)
class Reading:
    """One player exactly as it describes itself."""
    name: str               # on the bus, without PREFIX
    owner: str
    app: str
    aliases: str            # everything else the app may be called
    status: Status = "stopped"
    title: str = ""
    artist: str = ""
    album: str = ""
    track: str = ""         # "" while there is none
    position: float | None = None  # our best knowledge
    raw: float | None = None       # what it says, which some players never update
    length: float | None = None
    rate: float = 1.0
    volume: float | None = None
    shuffle: bool | None = None
    repeat: Repeat | None = None
    can_play: bool = True
    can_pause: bool = True
    can_next: bool = True
    can_previous: bool = True
    can_seek: bool = True
    process: int = 0

    @property
    def loading(self) -> bool:
        return self.status == "stopped" and not self.title and not self.can_play

    def same_track(self, other: Reading) -> bool:
        return (self.title, self.artist, self.track) == (other.title, other.artist, other.track)


class Mixer(Protocol):
    """The sound server, see sound.py. Everything raises RuntimeError if it cannot be done."""
    def streams(self, process: int, patience: float = ...) -> list[Stream]: ...
    def set_volume(self, stream: Stream, volume: float) -> None: ...
    def set_mute(self, stream: Stream, muted: bool) -> None: ...


class Link(Protocol):
    """The bus, for the length of one call to this module."""
    def names(self) -> list[str]: ...
    def read(self, names: list[str], timeout: float) -> list[Reading | None]: ...
    def call(self, name: str, method: str, *args: float | str) -> None: ...  # RuntimeError if refused
    def set(self, name: str, prop: str, value: float | bool | str) -> None: ...
    def wait(self, seconds: float) -> None: ...  # returns early when a player reports something
    def seeked(self, name: str) -> float | None: ...  # last position announced since the last call()
    def active(self) -> list[str]: ...  # owners that did something since last asked, oldest first


# ---------------------------------------------------------------- words

def parse(text: str) -> MediaAction:
    """"seek +10", "volume 40", "pause in Spotify". Raises ValueError."""
    words = " ".join(text.split())
    if m := re.fullmatch(r"(.+?) (?:in|on) (.+)", words, re.I):
        try:
            action = _parse(m[1].lower())
        except ValueError:
            pass  # "shuffle on ...": this "on" was not about an app
        else:
            return MediaAction(action.verb, action.amount, action.relative, action.setting, m[2])
        if m := re.fullmatch(r"(shuffle on) (?:in|on) (.+)", words, re.I):
            return MediaAction("shuffle", setting="on", app=m[2])
    return _parse(words.lower())


def _parse(words: str) -> MediaAction:
    verb, _, rest = words.partition(" ")
    verb = {"resume": "play", "prev": "previous"}.get(verb, verb)
    match verb:
        case "seek" if m := re.fullmatch(r"(?:to )?([+-]?)(?:(\d+):)?(?:(\d+):)?(\d+(?:\.\d+)?) ?(?:s|sec|seconds)?", rest):
            sign, first, second, last = m.groups()
            hours, minutes = (first, second) if second else (None, first)
            seconds = int(hours or 0) * 3600 + int(minutes or 0) * 60 + float(last)
            return MediaAction("seek", -seconds if sign == "-" else seconds, bool(sign))
        case "volume" if m := re.fullmatch(r"(?:to )?([+-]?)(\d+(?:\.\d+)?) ?%?", rest):
            if float(m[2]) > 100:
                raise ValueError("volume goes from 0 to 100")
            return MediaAction("volume", float(m[1] + m[2]) / 100, bool(m[1]))
        case "shuffle" if rest in ("on", "off"):
            return MediaAction("shuffle", setting=rest)
        case "repeat" if rest in get_args(Repeat):
            return MediaAction("repeat", setting=rest)
        case "play" | "pause" | "toggle" | "stop" | "next" | "previous" | "restart" | "mute" | "unmute" if not rest:
            return MediaAction(verb)
    raise ValueError(f"unknown media action {words[:60]!r}. Known: play, pause, toggle, stop, next, previous, "
                     "seek +10, seek -10, seek 1:30, restart, volume 40, volume +10, mute, unmute, "
                     "shuffle on|off, repeat off|one|all; add 'in APP' to name a player")


def clean(text: object, limit: int = 80) -> str:
    """Titles come from strangers: one line, bounded, nothing invisible, and no way out of our quotes."""
    if not isinstance(text, str):
        return ""
    joiners = "\u200c\u200d"  # Indian scripts need them
    seen = "".join(c if c in joiners or unicodedata.category(c)[0] != "C" else " " for c in text[:4 * limit])
    return " ".join(seen.replace('"', "'").split())[:limit]


def clock(seconds: float) -> str:
    minutes, s = divmod(int(seconds), 60)
    hours, m = divmod(minutes, 60)
    return f"{hours}:{m:02}:{s:02}" if hours else f"{m}:{s:02}"


def _song(p: Playing) -> str:
    return (f'"{p.title}"' if p.title else "an untitled track") + (f' by "{p.artist}"' if p.artist else "")


def _where(p: Playing) -> str:
    if p.position is None:
        return ""
    return f" at {clock(p.position)}" + (f" of {clock(p.length)}" if p.length else "")


def _key(name: str) -> str:
    return "".join(c for c in name.casefold() if c.isalnum())


# ---------------------------------------------------------------- media

@dataclass(frozen=True)
class Anchor:
    """Where a player was, to notice one that does not update its position."""
    reading: Reading
    position: float
    at: float

    def still(self, r: Reading) -> bool:
        old = self.reading
        return (old.owner, old.raw, old.status) == (r.owner, r.raw, r.status) and old.same_track(r)


class Media:
    def __init__(self, connect: Callable[[], AbstractContextManager[Link]],
                 now: Callable[[], float] = time.monotonic, sound: Mixer | None = None) -> None:
        self.connect = connect
        self.sound = sound or Sound()
        self.sound_from = 0.0            # when to ask the sound server again after it was too slow
        self.now = now
        self.lock = threading.Lock()     # guards what is remembered below
        self.turn = threading.Lock()     # one action at a time
        self.recent: dict[str, int] = {}     # owner -> larger is more recent
        self.count = 0
        self.anchors: dict[str, Anchor] = {}
        self.silent: dict[str, float] = {}   # player -> when to try it again
        self.real_volume: dict[str, bool] = {}  # owner -> whether its volume does anything
        self.loud: dict[str, float] = {}     # owner -> volume before it was muted
        self.seen: dict[str, tuple[Reading, float]] = {}  # and when, to wait for one that is away

    def players(self) -> list[Playing]:
        with self.connect() as bus:
            found = self._look(bus)
        return [self._playing(r) if self._own_volume(r) else replace(self._playing(r), volume=self._heard(r))
                for r in found]

    def describe(self) -> str:
        found = [p for p in self.players() if p.title or p.status != "stopped"]
        if not found:
            return ""
        p = found[0]
        extras = [f"volume {round(100 * p.volume)}%" if p.volume is not None and p.volume != 1 else "",
                  "" if p.shuffle is None else f"shuffle {'on' if p.shuffle else 'off'}",
                  "" if p.repeat is None else f"repeat {p.repeat}"]
        line = ", ".join(filter(None, [f"{p.status} {_song(p)}{_where(p)} in {p.app}", *extras]))
        others = [f"{o.status} {_song(o)} in {o.app}" for o in found[1:3]]
        return "; also ".join([line, *others])

    def control(self, action: MediaAction) -> str:
        with self.turn, self.connect() as bus:
            before = self._choose(bus, action.app)
            match action.verb:
                case "play": return self._play(bus, before)
                case "pause": return self._pause(bus, before)
                case "toggle":
                    return self._pause(bus, before) if before.status == "playing" else self._play(bus, before)
                case "stop": return self._stop(bus, before)
                case "next": return self._next(bus, before)
                case "previous": return self._previous(bus, before)
                case "seek": return self._seek(bus, before, action.amount, action.relative)
                case "restart":
                    said = self._seek(bus, before, 0.0, False)
                    now = self._read(bus, before.name) or before
                    return said if now.status == "playing" else self._play(bus, now)
                case "volume" | "mute" | "unmute" if not self._try_volume(bus, before):
                    return self._stream(bus, before, action)
                case "volume":
                    base = (before.volume or 0.0) if action.relative else 0.0
                    return self._volume(bus, before, min(1.0, max(0.0, base + action.amount)))
                case "mute":
                    if before.volume:
                        self.loud[before.owner] = before.volume
                    return self._volume(bus, before, 0.0)
                case "unmute":
                    if before.volume:
                        raise RuntimeError(f"{before.app} {NOT_MUTED}")
                    # Muted by someone else: half is safe for the ears.
                    return self._volume(bus, before, self.loud.get(before.owner, 0.5))
                case "shuffle":
                    on = action.setting == "on"
                    return self._switch(bus, before, "shuffle", "Shuffle", on, lambda r: r.shuffle)
                case "repeat":
                    loop = next(k for k, v in LOOPS.items() if v == action.setting)
                    return self._switch(bus, before, "repeat", "LoopStatus", loop,
                                        lambda r: next((k for k, v in LOOPS.items() if v == r.repeat), None))
        raise ValueError(f"unknown media action {action.verb}")

    # ---- looking

    def _look(self, bus: Link, patience: float = LOOK) -> list[Reading]:
        """Every player that answers, most relevant first."""
        names = [n for n in bus.names() if n.split(".")[0] not in PROXIES]
        with self.lock:
            for owner in bus.active():
                self.count += 1
                self.recent[owner] = self.count
            now = self.now()
            asked = [n for n in names if self.silent.get(n, now) <= now]
        answers = bus.read(asked, patience) if asked else []
        with self.lock:
            for name, answer in zip(asked, answers):
                if answer is None and self.now() - now > 0.9 * patience:  # not just gone
                    self.silent[name] = self.now() + SKIP
                elif answer:
                    self.silent.pop(name, None)
            found = [self._corrected(r) for r in answers if r]
            for gone in set(self.anchors) - set(names):
                del self.anchors[gone]
            self.seen.update((r.name, (r, self.now())) for r in found)
            # VLC is on the bus twice, under a short and a long name.
            found = list({(r.process or r.owner, r.name.split(".")[0]): r
                          for r in sorted(found, key=lambda r: -len(r.name))}.values())
            rank = {"playing": 0, "paused": 1, "stopped": 2}
            return sorted(found, key=lambda r: (rank[r.status], not r.title, -self.recent.get(r.owner, 0)))

    def _read(self, bus: Link, name: str) -> Reading | None:
        found = bus.read([name], ANSWER)[0]
        if found is None:
            return None
        with self.lock:
            return self._corrected(found)

    def _corrected(self, r: Reading) -> Reading:
        """Fill in where a player must be by now if it keeps repeating an old position."""
        if r.raw is None:
            return r
        now = self.now()
        old = self.anchors.get(r.name)
        if old is None or not old.still(r):
            self.anchors[r.name] = Anchor(r, r.raw, now)
            return replace(r, position=r.raw)
        if r.status != "playing" or r.rate == 0:  # standing still is right: paused, or waiting for data
            self.anchors[r.name] = replace(old, at=now)
            return replace(r, position=old.position)
        passed = now - old.at
        if passed > 1 and old.position == 0:
            return replace(r, position=None)  # it never says where it is
        here = old.position + (passed * r.rate if passed > 1 or old.position != r.raw else 0)
        return replace(r, position=min(here, r.length) if r.length else here)

    def _playing(self, r: Reading) -> Playing:
        volume = r.volume if self._own_volume(r) else None
        return Playing(r.name, r.app, r.status, r.title, r.artist, r.album, r.position, r.length, volume,
                       r.shuffle, r.repeat, r.can_seek)

    def _choose(self, bus: Link, app: str) -> Reading:
        """The player that is meant. Waits a moment for one that is between two tracks."""
        end = self.now() + GAP
        while True:
            found = self._look(bus, CHOOSE)
            fits = _named(found, app) if app else found
            if fits and not fits[0].loading:
                return fits[0]
            with self.lock:
                away = [r for r, at in self.seen.values() if self.now() - at < 10]
            if self.now() >= end or not fits and not (_named(away, app) if app else away):
                break
            bus.wait(0.1)
        if fits:
            return fits[0]
        if found:
            raise RuntimeError(f"no media player called {clean(app, 40)}; there is " + ", ".join(r.app for r in found))
        raise RuntimeError("no app has any media loaded, so there is nothing to control yet: "
                           "open something and start it from its window first")

    def _until(self, bus: Link, name: str, good: Callable[[Reading], bool], seconds: float = CONFIRM,
               hold: float = 0.0) -> Reading | None:
        """The first reading that is good, and still is after `hold` seconds."""
        end = self.now() + seconds
        since: float | None = None
        while True:
            r = self._read(bus, name)  # None while it is off the bus
            if r and good(r):
                since = self.now() if since is None else since
                if self.now() - since >= hold:
                    return r
            else:
                since = None
            if self.now() >= end and since is None:
                return None
            bus.wait(0.05 if since is None else max(0.005, min(0.05, since + hold - self.now())))

    def _say(self, r: Reading, note: str = "") -> str:
        p = self._playing(r)
        if p.status == "stopped" and not p.title:
            return f"stopped: {p.app} has nothing loaded"
        return f"{p.status}: {_song(p)}{_where(p)} in {p.app}" + (f" ({note})" if note else "")

    # ---- acting

    def _play(self, bus: Link, before: Reading) -> str:
        if before.status == "playing":
            return self._say(before, "it was already playing")
        if not before.can_play:
            raise RuntimeError(f"{before.app} has nothing it can play right now: start something from its window")
        bus.call(before.name, "Play")
        if now := self._until(bus, before.name, lambda r: r.status == "playing"):
            return self._say(now)
        raise RuntimeError(f"{before.app} was told to play but is still {before.status}: {ON_SCREEN}")

    def _pause(self, bus: Link, before: Reading) -> str:
        if before.status != "playing":
            return self._say(before, "it was not playing")
        if not before.can_pause:
            raise RuntimeError(f"{before.app} does not allow pausing this")
        bus.call(before.name, "Pause")
        if now := self._until(bus, before.name, lambda r: r.status != "playing" and not r.loading):
            return self._say(now)
        raise RuntimeError(f"{before.app} was told to pause but is still playing: {ON_SCREEN}")

    def _stop(self, bus: Link, before: Reading) -> str:
        # Browsers forget the media on Stop, and then nobody can resume it.
        if before.status != "playing" or before.can_pause:
            return self._pause(bus, before)
        bus.call(before.name, "Stop")
        end = self.now() + CONFIRM
        while self.now() < end:
            if before.name not in bus.names():
                return f"stopped: {before.app} has nothing loaded any more"
            if (now := self._read(bus, before.name)) and now.status != "playing":
                return self._say(now)
            bus.wait(0.05)
        raise RuntimeError(f"{before.app} was told to stop but is still playing: {ON_SCREEN}")

    def _next(self, bus: Link, before: Reading) -> str:
        if not before.can_next:
            raise RuntimeError(f"{before.app} says there is no next track")
        now = self._skip(bus, before, "Next")
        if now is None:
            raise RuntimeError(f"{before.app} did not go to another track: this may be the last one")
        if now.same_track(before):
            raise RuntimeError(f"{before.app} started the same track again instead of going to the next one")
        return self._say(now)

    def _previous(self, bus: Link, before: Reading) -> str:
        if not before.can_previous:
            raise RuntimeError(f"{before.app} says there is no previous track")
        now = self._skip(bus, before, "Previous")
        if now is None:
            raise RuntimeError(f"{before.app} did not go to another track: this may be the first one")
        if now.same_track(before):  # many players first go back to the start of the current track
            again = self._skip(bus, now, "Previous", 1.0) if now.can_previous else None
            if again is None or again.same_track(before):
                return self._say(again or now, "started over, there is no earlier track")
            now = again
        return self._say(now)

    def _skip(self, bus: Link, before: Reading, method: str, patience: float = CONFIRM) -> Reading | None:
        """The track that is on afterwards, which can be the same one from its start. None if nothing happened."""
        bus.call(before.name, method)
        moved = False
        back: float | None = None  # when the same track was first seen at its start

        def arrived(r: Reading) -> bool:
            nonlocal moved, back
            if not r.title and before.title or not r.track and before.track or r.loading:
                moved = True  # the old track is gone and the new one is not there yet
                return False
            if not r.same_track(before):
                moved = True
                return True
            start = bus.seeked(before.name)
            if (before.position or 0) > 2 and (
                    r.position is not None and r.position < min(2.0, (before.position or 0) - 1)
                    or start is not None and start < 1):
                back = self.now() if back is None else back
                return self.now() - back >= HOLD - SETTLE
            back = None
            return False

        now = self._until(bus, before.name, arrived, patience, SETTLE)
        here = before.name in bus.names()
        if now is None and (moved or not here):
            now = self._until(bus, before.name, arrived, LOADING if here else GAP, SETTLE)
            if now is None and before.name not in bus.names():
                raise RuntimeError(f"{before.app} closed instead of going to another track")
            if now is None:
                raise RuntimeError(f"{before.app} left the track but no other one has started yet")
        return now

    def _seek(self, bus: Link, before: Reading, amount: float, relative: bool) -> str:
        if not before.can_seek:
            raise RuntimeError(f"{before.app} does not allow moving within this")
        here = before.position
        if relative and here is None:
            bus.call(before.name, "Seek", amount)
            if self._until(bus, before.name, lambda r: bus.seeked(before.name) is not None):
                return self._say(before, "moved, but it does not tell where it is")
            raise RuntimeError(f"{before.app} does not tell where it is, so the move cannot be checked: {ON_SCREEN}")
        target = max(0.0, (here or 0.0) + amount if relative else amount)
        if before.length and target > before.length - 1:
            if not relative:
                raise RuntimeError(f"this track is only {clock(before.length)} long")
            target = max(here or 0.0, before.length - 1)  # going past the end would skip the track
        if here is not None and abs(target - here) < 0.3:
            return self._say(before)
        # Close enough, but never so generous that standing still would pass.
        room = 1.5 if here is None else min(1.5, abs(target - here) / 2)
        start = self.now()

        def there(r: Reading) -> bool:
            if not r.same_track(before):
                return False
            if r.raw is None or r.raw == before.raw:  # its position tells nothing, only the announcement does
                said = bus.seeked(before.name)
                return said is not None and abs(said - target) <= room
            passed = self.now() - start if r.status == "playing" else 0.0
            if here is not None and abs(r.raw - here - passed) < abs(target - here) / 2:
                return False  # it just went on playing
            return target - room <= r.raw <= target + passed + room

        now: Reading | None = None
        # Absolute first: Chromium answers "Seek by 10" with whatever step the page likes.
        if before.track:
            bus.call(before.name, "SetPosition", before.track, target)
            now = self._until(bus, before.name, there, CONFIRM, HOLD)
        if now is None:
            current = self._read(bus, before.name)
            if current and current.same_track(before) and current.position is not None:
                bus.call(before.name, "Seek", target - current.position)
                now = self._until(bus, before.name, there, CONFIRM, HOLD)
        if now is None:
            after = self._read(bus, before.name)
            place = _where(self._playing(after)) if after else ""
            raise RuntimeError(f"{before.app} was asked to go to {clock(target)} but is"
                               f"{place or ' at an unknown place'}: {ON_SCREEN}")
        if now.raw is None or now.raw == before.raw:
            now = replace(now, position=target)
            with self.lock:
                self.anchors[now.name] = Anchor(now, target, self.now())
        return self._say(now, "" if here is None else f"moved there from {clock(here)}")

    def _own_volume(self, r: Reading) -> bool:
        return r.volume is not None and self.real_volume.get(r.owner, True)

    def _try_volume(self, bus: Link, r: Reading) -> bool:
        """Chromium reports 100% and accepts any change without doing it. A small step tells."""
        if r.volume is not None and r.owner not in self.real_volume:
            probe = r.volume - 0.05 if r.volume >= 0.5 else r.volume + 0.05
            bus.set(r.name, "Volume", probe)
            self.real_volume[r.owner] = self._until(
                bus, r.name, lambda now: now.volume is not None and now.volume != r.volume, 0.25) is not None
            if self.real_volume[r.owner]:
                bus.set(r.name, "Volume", r.volume)
        return self._own_volume(r)

    def _heard(self, r: Reading) -> float | None:
        """How loud the app's own sound is, for a player that does not say."""
        if self.now() < self.sound_from:
            return None
        try:
            streams = self.sound.streams(r.process, LOOK)
        except RuntimeError:
            self.sound_from = self.now() + SKIP
            return None
        return max((0.0 if s.muted else s.volume for s in streams), default=None)

    def _stream(self, bus: Link, before: Reading, action: MediaAction) -> str:
        """Volume and mute of the app's own audio streams."""
        streams = self.sound.streams(before.process)
        if not streams:
            raise RuntimeError(f"{before.app} is not sending any sound right now, so its volume cannot be changed: "
                               + ("start playing first" if before.status != "playing" else ON_SCREEN))
        now = max(s.volume for s in streams)
        muted = action.verb == "mute"
        if muted and all(s.muted for s in streams):
            return f"the sound of {before.app} was already muted"
        if action.verb == "unmute" and now > 0 and not any(s.muted for s in streams):
            raise RuntimeError(f"{before.app} {NOT_MUTED}")
        target: float | None = None  # leave it
        if action.verb == "volume":
            target = min(1.0, max(0.0, (now if action.relative else 0.0) + action.amount))
        elif action.verb == "unmute" and now == 0:
            target = 0.5  # silenced by someone else: half is safe for the ears
        for s in streams:
            if target is not None:
                self.sound.set_volume(s, target)
            self.sound.set_mute(s, muted)
        end = self.now() + CONFIRM
        while True:
            streams = self.sound.streams(before.process)
            if streams and all(s.muted == muted and (target is None or abs(s.volume - target) < 0.02) for s in streams):
                level = f"{round(100 * max(s.volume for s in streams))}%"
                if muted:
                    return f"the sound of {before.app} is now muted"
                # The app's own mute button cannot be seen from here, so do not claim that it can be heard.
                return (f"the system no longer mutes {before.app}, which is set to {level}" if action.verb == "unmute"
                        else f"the system volume of {before.app} is now {level}")
            if self.now() >= end:
                raise RuntimeError(f"the sound of {before.app} did not change: {ON_SCREEN}")
            bus.wait(0.05)

    def _volume(self, bus: Link, before: Reading, target: float) -> str:
        bus.set(before.name, "Volume", target)
        now = self._until(bus, before.name, lambda r: r.volume is not None and abs(r.volume - target) < 0.02)
        if now is None:
            raise RuntimeError(f"{before.app} did not change its volume: {ON_SCREEN}")
        return f"volume of {now.app} is now {round(100 * (now.volume or 0))}%"

    def _switch(self, bus: Link, before: Reading, what: str, prop: str, value: bool | str,
                get: Callable[[Reading], bool | str | None]) -> str:
        if get(before) is None:
            raise RuntimeError(f"{before.app} does not let others change {what}: {ON_SCREEN}")
        bus.set(before.name, prop, value)
        now = self._until(bus, before.name, lambda r: get(r) == value)
        if now is None:
            raise RuntimeError(f"{before.app} did not change {what}: {ON_SCREEN}")
        state = now.repeat if what == "repeat" else "on" if now.shuffle else "off"
        return f"{what} is now {state} in {now.app}"


def _named(found: list[Reading], app: str) -> list[Reading]:
    """Players the user may mean by this name; what the app calls itself counts first."""
    words = [_key(w) for w in app.split() if _key(w)]
    for name in (lambda r: r.app, lambda r: r.aliases):
        fits = [r for r in found if words and all(w in _key(name(r)) for w in words)]
        if fits:
            return fits
    return []


# ---------------------------------------------------------------- the real bus

@dataclass(frozen=True)
class Ask:
    to: str
    path: str
    interface: str
    method: str
    args: GLib.Variant | None = None


@dataclass(frozen=True)
class Reply:
    body: Any = None  # first value of the answer
    error: str = ""


@dataclass(frozen=True)
class AppName:
    app: str
    aliases: str
    process: int = 0


class Session:
    """One connection for the whole process."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.bus: Gio.DBusConnection | None = None
        self.watch: GLib.MainContext | None = None
        self.moved: list[str] = []
        self.owners: dict[str, str] = {}    # player -> owner, kept up to date by the bus
        self.apps: dict[str, AppName] = {}  # by owner; the bus never reuses those

    @contextmanager
    def connect(self) -> Iterator[Link]:
        try:
            from gi.repository import GLib
        except ImportError as e:
            raise RuntimeError("media control needs PyGObject") from e
        context = GLib.MainContext.new()
        context.push_thread_default()  # answers arrive here, on whichever thread called
        try:
            with self.lock:
                if self.bus is None or self.bus.is_closed():
                    self._open()
            link = BusLink(self, self.bus, context)
            try:
                yield link
            finally:
                link.close()
        except GLib.Error as e:
            raise RuntimeError(f"cannot reach the session bus: {_reason(e)}") from e
        finally:
            context.pop_thread_default()

    def _open(self) -> None:
        from gi.repository import Gio, GLib
        # Our own connection: the shared one ends the process when the bus goes away.
        flags = Gio.DBusConnectionFlags
        bus = Gio.DBusConnection.new_for_address_sync(
            Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION),
            flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        # Signals queue up here until someone looks, which is enough to know who was active last.
        self.watch = GLib.MainContext.new()
        self.watch.push_thread_default()
        try:
            for interface, signal in ((PROPERTIES, "PropertiesChanged"), (PLAYER, "Seeked")):
                bus.signal_subscribe(None, interface, signal, PATH, None, Gio.DBusSignalFlags.NONE, self._on_signal)
            bus.signal_subscribe(DBUS, DBUS, "NameOwnerChanged", None, ROOT,
                                 Gio.DBusSignalFlags.MATCH_ARG0_NAMESPACE, self._on_owner)
        finally:
            self.watch.pop_thread_default()

        def ask(method: str, args: GLib.Variant | None = None) -> Any:
            return bus.call_sync(DBUS, "/org/freedesktop/DBus", DBUS, method, args, None,
                                 Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]

        self.owners = {}
        for name in ask("ListNames"):
            if name.startswith(PREFIX):
                try:
                    self.owners[name.removeprefix(PREFIX)] = ask("GetNameOwner", GLib.Variant("(s)", (name,)))
                except GLib.Error:
                    pass  # just left
        self.bus = bus
        self.apps.clear()

    def _on_owner(self, bus: Gio.DBusConnection, sender: str, path: str, interface: str, signal: str,
                  args: GLib.Variant) -> None:
        name, _, owner = args.unpack()
        name = name.removeprefix(PREFIX)
        if owner:
            self.owners[name] = owner
        else:
            self.owners.pop(name, None)

    def _on_signal(self, bus: Gio.DBusConnection, owner: str, path: str, interface: str, signal: str,
                   args: GLib.Variant) -> None:
        if signal == "Seeked" or "PlaybackStatus" in args.get_child_value(1).keys():
            self.moved.append(owner)

    def current(self) -> dict[str, str]:
        with self.lock:
            self._catch_up()
            return dict(self.owners)

    def active(self) -> list[str]:
        with self.lock:
            self._catch_up()
            moved, self.moved = self.moved, []
        return moved

    def _catch_up(self) -> None:
        while self.watch and self.watch.iteration(False):
            pass


class BusLink:
    def __init__(self, session: Session, bus: Gio.DBusConnection, context: GLib.MainContext) -> None:
        self.session, self.bus, self.context = session, bus, context
        self.owners: dict[str, str] = {}
        self.jumped: dict[str, float] = {}  # by owner
        self.stirred = False
        self.subscriptions: list[int] = []

    def ask(self, asks: list[Ask], timeout: float) -> list[Reply]:
        """Send everything, then collect."""
        from gi.repository import Gio, GLib
        replies = [Reply()] * len(asks)
        waiting = len(asks)

        def on_reply(bus: Gio.DBusConnection, result: Gio.AsyncResult, i: int) -> None:
            nonlocal waiting
            waiting -= 1
            try:
                body = bus.call_finish(result).unpack()
                replies[i] = Reply(body[0] if body else None)
            except GLib.Error as e:
                replies[i] = Reply(error=_reason(e))

        for i, a in enumerate(asks):
            self.bus.call(a.to, a.path, a.interface, a.method, a.args, None, Gio.DBusCallFlags.NO_AUTO_START,
                          max(1, int(1000 * timeout)), None, on_reply, i)
        while waiting:
            self.context.iteration(True)
        return replies

    def names(self) -> list[str]:
        return sorted(self.session.current())

    def read(self, names: list[str], timeout: float) -> list[Reading | None]:
        from gi.repository import GLib
        everything = GLib.Variant("(s)", (PLAYER,))
        states = self.ask([Ask(PREFIX + n, PATH, PROPERTIES, "GetAll", everything) for n in names], timeout)
        self.owners = self.session.current()  # after the answers, so that they belong together
        known = [(n, self.owners.get(n, ""), s.body) for n, s in zip(names, states)]
        new = [(n, owner) for n, owner, state in known if owner and state is not None and owner not in self.session.apps]
        about = self.ask([q for n, owner in new for q in (
            Ask(PREFIX + n, PATH, PROPERTIES, "GetAll", GLib.Variant("(s)", (ROOT,))),
            Ask(DBUS, "/org/freedesktop/DBus", DBUS, "GetConnectionUnixProcessID", GLib.Variant("(s)", (owner,))))],
            timeout)
        for i, (name, owner) in enumerate(new):
            if (root := about[2 * i].body) is not None:
                self.session.apps[owner] = replace(app_name(name, root), process=about[2 * i + 1].body or 0)
        return [reading(n, owner, self.session.apps.get(owner) or app_name(n, {}), state)
                if owner and state is not None else None for n, owner, state in known]

    def call(self, name: str, method: str, *args: float | str) -> None:
        from gi.repository import GLib
        self._listen()
        self.jumped.pop(self.owners.get(name, ""), None)
        values = [a if isinstance(a, str) else round(a * 1_000_000) for a in args]
        kind = "".join("o" if isinstance(v, str) else "x" for v in values)
        self._send(name, method, Ask(PREFIX + name, PATH, PLAYER, method,
                                     GLib.Variant(f"({kind})", tuple(values)) if values else None))

    def set(self, name: str, prop: str, value: float | bool | str) -> None:
        from gi.repository import GLib
        self._listen()
        kind = "b" if isinstance(value, bool) else "s" if isinstance(value, str) else "d"
        self._send(name, prop, Ask(PREFIX + name, PATH, PROPERTIES, "Set", GLib.Variant(
            "(ssv)", (PLAYER, prop, GLib.Variant(kind, value)))))

    def _send(self, name: str, what: str, ask: Ask) -> None:
        reply = self.ask([ask], ANSWER)[0]
        # No answer in time is not a no: what the player shows next decides.
        if reply.error and "imeout" not in reply.error:
            raise RuntimeError(f"{name.split('.')[0]} refused {what}: {reply.error}")

    def _listen(self) -> None:
        if self.subscriptions:
            return
        from gi.repository import Gio
        self.subscriptions = [
            self.bus.signal_subscribe(None, interface, signal, PATH, None, Gio.DBusSignalFlags.NONE, self._on_signal)
            for interface, signal in ((PROPERTIES, "PropertiesChanged"), (PLAYER, "Seeked"))]

    def _on_signal(self, bus: Gio.DBusConnection, owner: str, path: str, interface: str, signal: str,
                   args: GLib.Variant) -> None:
        self.stirred = True
        if signal == "Seeked":
            self.jumped[owner] = args.unpack()[0] / 1e6

    def close(self) -> None:
        for s in self.subscriptions:
            self.bus.signal_unsubscribe(s)

    def wait(self, seconds: float) -> None:
        from gi.repository import GLib
        over = False

        def on_time() -> bool:
            nonlocal over
            over = True
            return False

        timer = GLib.timeout_source_new(max(1, int(1000 * seconds)))
        timer.set_callback(on_time)
        timer.attach(self.context)
        self.stirred = False
        while not over and not self.stirred:
            self.context.iteration(True)
        timer.destroy()
        while self.context.iteration(False):  # news comes in bursts
            pass

    def seeked(self, name: str) -> float | None:
        return self.jumped.get(self.owners.get(name, ""))

    def active(self) -> list[str]:
        return self.session.active()


def _reason(error: Exception) -> str:
    return clean(re.sub(r"^GDBus\.Error:\S+: ", "", getattr(error, "message", str(error))), 120)


def app_name(name: str, root: dict[str, Any]) -> AppName:
    """What to call this player, from what it says about itself."""
    identity, entry = clean(root.get("Identity"), 60), clean(root.get("DesktopEntry"), 60)
    base = clean(name.split(".")[0], 40)
    shown = identity or entry or base
    if "." in shown and " " not in shown:  # an id such as org.example.some_player
        shown = re.sub(r"[_-]+", " ", shown.rsplit(".", 1)[1]).strip().title() or shown
    return AppName(shown, f"{identity} {entry} {base}")


def reading(name: str, owner: str, app: AppName, state: dict[str, Any]) -> Reading:
    """Players get types wrong and leave things out, so nothing is taken for granted."""
    about = state.get("Metadata")
    about = about if isinstance(about, dict) else {}
    artist = about.get("xesam:artist")
    artists = artist if isinstance(artist, list) else [artist]
    track = about.get("mpris:trackid")
    track = track if isinstance(track, str) and track.startswith("/") and not track.endswith("/NoTrack") else ""
    status = str(state.get("PlaybackStatus")).lower()
    length = _number(about.get("mpris:length"))
    position = _number(state.get("Position"))
    position = max(0.0, position / 1e6) if position is not None else None
    rate, shuffle = _number(state.get("Rate")), state.get("Shuffle")
    loop = state.get("LoopStatus")
    title = clean(about.get("xesam:title"))
    if not title and isinstance(url := about.get("xesam:url"), str):
        title = clean(url.rsplit("/", 1)[-1])

    def can(what: str) -> bool:
        return state.get(what) is not False and state.get("CanControl") is not False

    return Reading(
        name=name, owner=owner, app=app.app, aliases=app.aliases, process=app.process,
        status=status if status in ("playing", "paused") else "stopped",
        title=title, artist=clean(", ".join(a for a in artists if isinstance(a, str) and a)),
        album=clean(about.get("xesam:album")), track=track,
        position=position, raw=position,
        length=length / 1e6 if length and length > 0 else None, rate=1.0 if rate is None else rate,
        volume=_number(state.get("Volume")), shuffle=shuffle if isinstance(shuffle, bool) else None,
        repeat=LOOPS.get(loop) if isinstance(loop, str) else None, can_play=can("CanPlay"), can_pause=can("CanPause"),
        can_next=can("CanGoNext"), can_previous=can("CanGoPrevious"), can_seek=can("CanSeek"))


def _number(value: object) -> float | None:
    try:
        return float(value) if isinstance(value, (int, float, str)) and not isinstance(value, bool) else None
    except ValueError:
        return None


_media = Media(Session().connect)


def players() -> list[Playing]:
    """Most relevant first: playing, then paused, then stopped; the most recently active first in each."""
    return _media.players()


def describe() -> str:
    """One line about what is playing, "" if nothing is loaded. Never fails: it is part of every look."""
    try:
        return _media.describe()
    except RuntimeError:
        return ""


def control(action: MediaAction) -> str:
    """Do it and say what is now true. RuntimeError with the reason if it did not happen."""
    return _media.control(action)
