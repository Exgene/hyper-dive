"""Find installed apps by name, and switch to them or start them.

open_app blocks until the window is in front; from asyncio use asyncio.to_thread.
"""
from __future__ import annotations

import functools
import lzma
import os
import re
import shlex
import shutil
import struct
import subprocess
import time
import unicodedata
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from . import hypr
from .config import without_keys
from .types import Window

if TYPE_CHECKING:
    from gi.repository import GioUnix


@dataclass(frozen=True)
class App:
    id: str                         # desktop id without ".desktop"
    name: str
    command: tuple[str, ...] = ()   # without the places for files and links
    window_class: str = ""          # what it says its windows are called, often empty
    kind: str = ""                  # "Web Browser", "Text Editor"
    links: bool = False             # opens web addresses
    new_window: tuple[str, ...] = ()  # its own command for one more window

    @property
    def program(self) -> Path | None:
        """The file that runs, following links; None if it is not installed."""
        words = [w for w in self.command if not re.match(r"\w+=", w)]
        if words and Path(words[0]).name == "env":
            words = words[1:]
        found = shutil.which(os.path.expandvars(words[0])) if words else None
        return Path(found).resolve() if found else None


@dataclass(frozen=True)
class Opened:
    app: App
    window: Window
    already_open: bool


# --- The apps that are installed -----------------------------------------------------------------

def installed(hidden: bool = False) -> list[App]:
    """Apps the user would see in a menu, or with `hidden` really every one."""
    try:
        from gi.repository import Gio
    except ImportError:
        return []
    found = [a for a in Gio.AppInfo.get_all() if a.get_id() and (hidden or a.should_show())]
    return sorted((_app(a) for a in found), key=lambda a: a.id)


def _app(info: GioUnix.DesktopAppInfo) -> App:
    new = next((a for a in info.list_actions() if re.fullmatch(r"new-?(empty-?)?window", a, re.IGNORECASE)), "")
    return App(info.get_id().removesuffix(".desktop"), info.get_name() or "", _words(info.get_commandline()),
               info.get_startup_wm_class() or "", info.get_generic_name() or "",
               any(t.startswith("x-scheme-handler/http") for t in info.get_supported_types() or []),
               _words(_action(info, new)) if new else ())


def _action(info: GioUnix.DesktopAppInfo, action: str) -> str:
    from gi.repository import GLib
    entry = GLib.KeyFile()
    try:
        entry.load_from_file(info.get_filename(), GLib.KeyFileFlags.NONE)
        return entry.get_string(f"Desktop Action {action}", "Exec")
    except (GLib.Error, TypeError):
        return ""


def _words(line: str | None) -> tuple[str, ...]:
    try:
        words = shlex.split(line or "")
    except ValueError:
        return ()
    return tuple(w.replace("%%", "%") for w in words if not re.fullmatch(r"%[a-zA-Z]", w))


def default_for(kind: str) -> App | None:
    """The user's own choice for a MIME type, such as x-scheme-handler/https."""
    try:
        from gi.repository import Gio
    except ImportError:
        return None
    info = Gio.AppInfo.get_default_for_type(kind, False)
    return _app(info) if info and info.get_id() else None


# --- Names ---------------------------------------------------------------------------------------

# Words for a kind of app instead of one app. The user has already chosen which one opens these.
KINDS = {"browser": "x-scheme-handler/https", "web browser": "x-scheme-handler/https", "internet browser": "x-scheme-handler/https",
         "file manager": "inode/directory", "files": "inode/directory", "folder": "inode/directory",
         "mail": "x-scheme-handler/mailto", "email": "x-scheme-handler/mailto", "text editor": "text/plain",
         "image viewer": "image/png", "video player": "video/mp4", "music player": "audio/mpeg"}
FILLER = {"the", "my", "app", "application", "program", "browser", "window"}
CLOSE_ENOUGH, CLEARLY_BETTER = 0.86, 0.08


def _spoken(text: str) -> list[str]:
    """Lower-case words without punctuation. Marks stay: Indic scripts write vowels with them."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in text).split()


def _core(words: list[str]) -> list[str]:
    return [w for w in words if w not in FILLER] or words


def find(name: str) -> App | None:
    """The app meant by a spoken or approximate name, or None if that is not clear."""
    name = name.strip().removesuffix(".desktop")
    every = installed(hidden=True)
    if exact := next((a for a in every if a.id == name), None) or next(
            (a for a in every if a.id.casefold() == name.casefold()), None):
        return exact
    words = _spoken(name)
    if not words:
        return None
    shown = installed()
    asked = " ".join(w for w in words if w not in {"the", "my", "default"})
    core = _core(words)
    joined = "".join(core)
    for matches in (
            lambda a: _spoken(a.name) == words,
            lambda a: joined in {"".join(_core(_spoken(n))) for n in (a.name, a.id, a.id.rpartition(".")[2], a.window_class) if n}):
        if same := [a for a in shown if matches(a)]:
            return _only(same)
    if asked in KINDS and (chosen := default_for(KINDS[asked])):
        return chosen
    # "Chrome" is Google Chrome, but "YouTube" is not YouTube Music: a name is short for its last words.
    if same := [a for a in shown if _core(_spoken(a.name))[-len(core):] == core or _spoken(a.kind) == words]:
        return _only(same)
    ranked = _similar(joined, shown)
    if ranked and ranked[0][0] >= CLOSE_ENOUGH:
        return _only([a for score, a in ranked if score > ranked[0][0] - CLEARLY_BETTER])
    return None


def _similar(joined: str, among: list[App]) -> list[tuple[float, App]]:
    scored = [(SequenceMatcher(None, joined, "".join(_core(_spoken(a.name)))).ratio(), a) for a in among]
    return sorted(scored, key=lambda s: -s[0])


def _only(found: list[App]) -> App | None:
    """One app may have two entries. Several different apps are no answer."""
    return found[0] if found and all((a.command, a.program) == (found[0].command, found[0].program) for a in found) else None


def _suggest(name: str) -> str:
    words = set(_core(_spoken(name)))
    near = [a for a in installed() if words & set(_spoken(a.name))]
    near = near or [a for score, a in _similar("".join(_core(_spoken(name))), installed())[:3] if score > 0.5]
    return ", ".join(f"{a.id} ({a.name})" for a in near[:5])


# --- Which window belongs to which app -----------------------------------------------------------

def window_of(app: App | str, windows: list[Window]) -> Window | None:
    """The app's most recently used window. `windows` has the most recent first, as from hypr.windows()."""
    known = find(app) if isinstance(app, str) else app
    if not known:
        return None
    if named := next((w for w in windows if _names(known, w)), None):
        return named
    # The window has another name than the app. Its program can still tell, unless several apps share it.
    program = known.program
    if not program:
        return None
    others = [a for a in installed(hidden=True) if a.id != known.id and a.command != known.command]
    if any(a.program == program for a in others):
        return None
    return next((w for w in windows if _runs(program, w.pid) and not any(_names(a, w) for a in others)), None)


def _names(app: App, window: Window) -> bool:
    """Does the window carry the app's name? Its first class counts too: some change it later."""
    classes = {c.casefold() for c in (window.app, getattr(window, "first_app", "")) if c}
    return bool(classes & {n.casefold() for n in (app.window_class, app.id, app.id.rpartition(".")[2]) if n})


def _runs(program: Path, pid: int) -> bool:
    proc = Path("/proc") / str(pid)
    try:
        running = Path(os.readlink(proc / "exe").removesuffix(" (deleted)"))
        if running == program or _image_of(running) == program.name:
            return True
        # A start script next to the real program, as Chrome has. Shared folders such as /usr/bin prove nothing.
        if running.parent == program.parent and str(program.parent) not in os.environ.get("PATH", "").split(":"):
            return True
        started = (proc / "cmdline").read_bytes().split(b"\0")[:2]  # python3 /usr/bin/some-app
        return any(a.startswith(b"/") and Path(os.fsdecode(a)).resolve() == program for a in started)
    except OSError:
        return False


def _image_of(running: Path) -> str:
    """AppImages mount themselves under a random name, but the mount says which file it came from."""
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        place, _, source = line.partition(" - ")
        fields = source.split()
        if len(fields) > 1 and fields[0].startswith("fuse") and running.is_relative_to(place.split()[4]):
            return fields[1].replace("\\040", " ").rpartition("/")[2]
    return ""


# --- Starting ------------------------------------------------------------------------------------

CHROMIUM = b"v8_context_snapshot.bin"  # comes with every Chromium browser and Electron app


def is_chromium(program: Path) -> bool:
    if (program.parent / CHROMIUM.decode()).exists():
        return True
    try:
        return _packs_chromium(program, program.stat().st_mtime_ns)
    except (OSError, struct.error):  # missing, or cut short
        return False


@functools.lru_cache(maxsize=64)
def _packs_chromium(program: Path, changed: int) -> bool:
    """AppImages hold a compressed file system. Only its list of names is read, a few kilobytes."""
    with program.open("rb") as file:
        head = file.read(64)
        if head[:4] != b"\x7fELF" or head[8:11] != b"AI\x02":
            return False
        sections, = struct.unpack_from("<Q", head, 40)
        size, count = struct.unpack_from("<HH", head, 58)
        start = sections + size * count  # the file system follows the small program that mounts it
        file.seek(start)
        block = file.read(96)
        if block[:4] != b"hsqs":
            return False
        packing, = struct.unpack_from("<H", block, 20)
        names, end = struct.unpack_from("<QQ", block, 72)
        unpack = _unpacker(packing)
        file.seek(start + names)
        return unpack is not None and CHROMIUM in _metadata(file, min(end - names, 1 << 22), unpack)


def _unpacker(packing: int) -> Callable[[bytes], bytes] | None:
    match packing:
        case 1: return zlib.decompress
        case 2 | 4: return lzma.decompress
        case 6:
            try:
                from compression import zstd  # Python 3.14
            except ImportError:
                return None
            return zstd.decompress
    return None


def _metadata(file: BinaryIO, length: int, unpack: Callable[[bytes], bytes]) -> bytes:
    """Blocks of up to 8 KB, each after its size; the top bit says it is not compressed."""
    out = b""
    while length > 2:
        size, = struct.unpack("<H", file.read(2))
        data = file.read(size & 0x7FFF)
        length -= 2 + len(data)
        try:
            out += data if size & 0x8000 else unpack(data)
        except Exception:  # each format has its own error; what follows the names is not for us
            break
    return out


def start_command(app: App, extra: tuple[str, ...] = (), another: bool = False) -> list[str]:
    """Chromium and Electron apps list their controls only when started with this flag."""
    program = app.program
    command = app.new_window if another and app.new_window else app.command
    if program and is_chromium(program):
        return [*command, "--force-renderer-accessibility", *extra]
    if extra or command is not app.command:
        return [*command, *extra]
    return ["gtk-launch", app.id]  # knows about D-Bus activation and apps that need a terminal


def start(command: list[str]) -> subprocess.Popen[bytes]:
    try:
        return subprocess.Popen(command, env=without_keys(os.environ) | {"ACCESSIBILITY_ENABLED": "1"},
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True, cwd=os.path.expanduser("~"))
    except OSError as e:
        raise RuntimeError(f"could not start {command[0]}: {e.strerror}") from e


# --- Switching to an app, or starting it ----------------------------------------------------------

START_SECONDS = 15.0  # large apps on a cold disk
RAISE_SECONDS = 4.0   # an app that is running answers sooner, or has only one window to give
STRANGER_SECONDS = 2.0  # wait this long before believing that a window with an unknown name is the new one


def open_app(name: str, new: bool = False) -> Opened:
    """Go to the app, on whatever workspace it is. Starts it only if it has no window, or for a new one."""
    app = find(name)
    if not app:
        near = _suggest(name)
        raise RuntimeError(f"no installed app is clearly called {name!r}" + (f"; similar: {near}" if near else ""))
    before = hypr.windows()
    existing = window_of(app, before)
    if existing and not new:
        return Opened(app, bring_to_front(existing), True)
    process = start(start_command(app, another=existing is not None))
    known = {w.address for w in before}
    began = time.monotonic()
    while (waited := time.monotonic() - began) < START_SECONDS:
        time.sleep(0.05)
        fresh = [w for w in hypr.windows() if w.address not in known]
        window = window_of(app, fresh) if fresh else None
        if not window and waited > STRANGER_SECONDS:
            window = next((w for w in fresh if w.active), None)
        if window:
            return Opened(app, bring_to_front(window), False)
        if existing and waited > RAISE_SECONDS:
            return Opened(app, bring_to_front(existing), True)  # it allows only one window
        if process.poll():
            raise RuntimeError(f"{app.name} did not start (it ended with code {process.returncode})")
    raise RuntimeError(f"{app.name} was started, but no window appeared in {START_SECONDS:.0f} s")


def bring_to_front(window: Window, seconds: float = 1.5) -> Window:
    """Focus it, on whatever workspace it is, and wait until it really is in front."""
    end = time.monotonic() + seconds
    hypr.focus(window.address)
    while time.monotonic() < end:
        if now := next((w for w in hypr.windows() if w.active and w.address == window.address), None):
            return now
        time.sleep(0.02)
    raise RuntimeError(f"{window.app} did not come to the front")
