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
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from . import hypr, hyprconf
from .config import Config, without_keys
from .types import ProviderError, Window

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
    in_terminal: bool = False       # has no window of its own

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
               _links(info), _words(_action(info, new)) if new else (), info.get_boolean("Terminal"))


def _links(info: GioUnix.DesktopAppInfo) -> bool:
    return any(t.startswith("x-scheme-handler/http") for t in info.get_supported_types() or [])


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


# --- The user's own choices ----------------------------------------------------------------------

@dataclass(frozen=True)
class Role:
    """A kind of app of which everybody has a favourite."""
    categories: frozenset[str]      # of the desktop entries; one of them is enough
    mime: str = ""                  # what the desktop settings call it by
    variables: tuple[str, ...] = ()
    words: tuple[str, ...] = ()     # other names for it
    never: frozenset[str] = frozenset()  # categories of something else
    by_type: bool = False           # the categories do not tell it from others, so it must open the type as well

    def fits(self, categories: str, types: list[str]) -> bool:
        has = set(categories.split(";"))
        return bool(self.categories & has) and not self.never & has and (not self.by_type or self.mime in types)


def _some(*names: str) -> frozenset[str]:
    return frozenset(names)


ROLES = {
    "terminal": Role(_some("TerminalEmulator"), "", ("TERMINAL",), ("terminal emulator", "console", "command line")),
    "browser": Role(_some("WebBrowser"), "x-scheme-handler/https", ("BROWSER",), ("web browser", "internet browser")),
    "file manager": Role(_some("FileManager"), "inode/directory", (), ("files", "folder", "file browser", "file explorer")),
    "text editor": Role(_some("TextEditor"), "text/plain", ("VISUAL", "EDITOR"), ("editor", "code editor")),
    "mail": Role(_some("Email"), "x-scheme-handler/mailto", (), ("email",)),
    "music player": Role(_some("Audio", "AudioVideo"), "audio/mpeg", (), ("music",),
                         _some("Video", "Recorder", "Mixer", "Settings", "AudioVideoEditing")),
    "video player": Role(_some("Video", "AudioVideo"), "video/mp4", never=_some("AudioVideoEditing"), by_type=True),
    "image viewer": Role(_some("Viewer"), "image/png", by_type=True),
    "pdf viewer": Role(_some("Viewer"), "application/pdf", by_type=True),
}
KINDS = {word: role for role, known in ROLES.items() for word in (role, *known.words)}
JUST_NOW = 2.0  # seconds that GLib may take to notice a new app or default


def chosen(role: str) -> App | None:
    """The user's own app for a role. Looked for again only after something changed, which counts at once."""
    folders = _folders("XDG_CONFIG_HOME", ".config", "XDG_CONFIG_DIRS", "/etc/xdg")
    entries = [f / "applications" for f in _folders("XDG_DATA_HOME", ".local/share", "XDG_DATA_DIRS", "/usr/local/share:/usr/share")]
    settings = hyprconf.stamps_of([*entries, *entries[0].glob("*.desktop"), *(p for f in (*folders, *entries) for p in f.glob("*mimeapps.list")),
                                   *(p for f in folders for p in f.glob("*xdg-terminals.list"))])
    words = (_own_terminal(), *(os.environ.get(v, "") for v in ROLES[role].variables))
    if time.time() - max((t for _, t in settings), default=0) / 1e9 < JUST_NOW:
        return _choose(role)
    app = _chosen(role, settings, hyprconf.read().stamps, words)
    return app if app is None or app.program else _choose(role)


@functools.lru_cache(maxsize=64)
def _chosen(role: str, _settings: hyprconf.Stamps, _config: hyprconf.Stamps, _words: tuple[str, ...]) -> App | None:
    return _choose(role)


def _choose(role: str) -> App | None:
    """The one with a key in Hyprland, then one that Hyprland starts at login, then what the environment and the desktop settings say."""
    known, config = ROLES[role], hyprconf.read()
    fitting = _fitting(role)
    if role == "terminal" and (own := _own_terminal()) and (app := _that_runs(own, fitting)):
        return app
    programs = _by_program(fitting)
    for commands in (config.keys, [c for c in config.login if not SERVICE.search(c)]):
        found = [(words, app) for command in commands for words in _programs(command) if (app := _started_by(words, fitting, programs))]
        # One that is opened as it is comes before the same kind of app with a page or program in it.
        if found:
            return min(found, key=lambda f: any(not w.startswith("-") for w in f[0][1:]))[1]
    for variable in known.variables:
        if app := _that_runs(config.env.get(variable) or os.environ.get(variable, ""), fitting):
            return app
    if role == "terminal":
        return _listed_terminal(fitting) or next((a for a in fitting if a.program), None)
    app = default_for(known.mime)
    # A browser is set for many things, but "open my mail" does not mean an empty browser.
    return None if app and app.links and role != "browser" and app not in fitting else app


def _own_terminal() -> str:
    """The one in our own settings comes before everything else."""
    try:
        return Config.load().terminal
    except ProviderError:
        return ""


def _folders(home: str, usual: str, more: str, usually: str) -> list[Path]:
    return [Path(os.environ.get(home) or Path.home() / usual), *map(Path, (os.environ.get(more) or usually).split(":"))]


def _fitting(role: str) -> list[App]:
    """Those with a window of their own come first, then those that are in the menus."""
    try:
        from gi.repository import Gio
    except ImportError:
        return []
    known = ROLES[role]
    found = [a for a in Gio.AppInfo.get_all() if a.get_id() and (known.fits(a.get_categories() or "", a.get_supported_types() or [])
                                                                 or role == "browser" and _links(a))]
    return [_app(a) for a in sorted(found, key=lambda a: (a.get_boolean("Terminal"), not a.should_show(), a.get_id()))]


@functools.lru_cache(maxsize=1)
def terminals() -> frozenset[str]:
    """What the windows of the installed terminals are called, as their desktop entries say."""
    return frozenset(name.casefold() for app in _fitting("terminal") for name in (app.id, app.window_class) if name)


SERVICE = re.compile(r"\s--?(?:\S*-)?(?:service|daemon)\b")  # shows no window
STARTERS = {"uwsm", "uwsm-app", "app", "env", "nohup", "setsid", "exec"}


def _programs(command: str) -> Iterator[list[str]]:
    """The programs that a line of shell starts, each with its words."""
    folder = os.path.expanduser("~")
    for part in re.split(r"&&|\|\||[;|&\n]", command):
        words = [os.path.expandvars(os.path.expanduser(w)) for w in _words(part)]
        if words[:1] == ["cd"]:
            folder = os.path.join(folder, *words[1:2])
            continue
        if words and Path(words[0]).name in STARTERS and "--" in words:
            words = words[words.index("--") + 1:]
        while words and (re.match(r"\w+=", words[0]) or Path(words[0]).name in STARTERS):
            words = words[1:]
        if not words or any(w.startswith("--app") for w in words):  # one page that looks like an app
            continue
        if Path(words[0]).name in {"sh", "bash", "zsh"} and (at := next((n for n, w in enumerate(words) if re.fullmatch(r"-\w*c", w)), 0)):
            yield from _programs(" ".join(words[at + 1:at + 2]))
            continue
        yield [os.path.join(folder, words[0]) if "/" in words[0] else words[0], *words[1:]]
        if inner := next((words[n + 1:] for n, w in enumerate(words) if n and w in {"-e", "--"}), []):  # kitty -e nvim
            yield inner


def _started_by(words: list[str], among: list[App], programs: dict[Path, list[App]]) -> App | None:
    entry = words[1] if Path(words[0]).name == "gtk-launch" and len(words) > 1 else words[0] if words[0].endswith(".desktop") else ""
    if entry:
        return next((a for a in among if a.id == entry.removesuffix(".desktop")), None)
    found = shutil.which(words[0])
    # Several apps may share one program, as those of Flatpak do; then its other words tell which it is.
    return next((a for a in programs.get(Path(found).resolve(), []) if set(_plain(a.command)[1:]) <= set(words)), None) if found else None


def _plain(command: tuple[str, ...]) -> list[str]:
    return [w for w in command if not re.match(r"-|@@|\w+=", w) and w != "env"]


def _by_program(among: list[App]) -> dict[Path, list[App]]:
    found: dict[Path, list[App]] = {}
    for app in among:
        if program := app.program:
            found.setdefault(program, []).append(app)
    return found


def _that_runs(command: str, among: list[App]) -> App | None:
    programs = _by_program(among) if command else {}
    return next((app for words in _programs(command) if (app := _started_by(words, among, programs))), None)


def _listed_terminal(among: list[App]) -> App | None:
    """From the list that xdg-terminal-exec reads."""
    desktops = [d.lower() + "-" for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d]
    for folder in _folders("XDG_CONFIG_HOME", ".config", "XDG_CONFIG_DIRS", "/etc/xdg"):
        for prefix in (*desktops, ""):
            try:
                lines = (folder / f"{prefix}xdg-terminals.list").read_text().split()
            except OSError:
                continue
            for line in lines:
                if app := next((a for a in among if a.id == line.partition(":")[0].removesuffix(".desktop") and a.program), None):
                    return app
    return None


def in_terminal(command: list[str], terminal: str = "") -> list[str]:
    """The command that shows another one in the user's terminal, or in this one."""
    terminal = terminal or _own_terminal()
    app = None if terminal else chosen("terminal")
    program = terminal or (app and next((w for w in app.command if not re.match(r"\w+=|env$", w)), ""))
    if not program:
        raise RuntimeError("no terminal is installed")
    match Path(program).name:
        case "gnome-terminal" | "ptyxis" | "kgx": return [program, "--", *command]
        case "wezterm": return [program, "start", "--", *command]
        case "foot": return [program, *command]
    return [program, "-e", *command]


# --- Names ---------------------------------------------------------------------------------------

FILLER = {"the", "my", "app", "application", "program", "browser", "window"}
CLOSE_ENOUGH, CLEARLY_BETTER = 0.86, 0.08


def _spoken(text: str) -> list[str]:
    """Lower-case words without punctuation. Marks stay: Indic scripts write vowels with them."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in text).split()


def _core(words: list[str]) -> list[str]:
    return [w for w in words if w not in FILLER] or words


def role_of(name: str) -> str | None:
    """Words for a kind of app instead of one app."""
    return KINDS.get(" ".join(w for w in _spoken(name) if w not in {"the", "my", "default", "app", "application", "program"}))


def find(name: str) -> App | None:
    """The app meant by a spoken or approximate name, or None if that is not clear."""
    name = name.strip().removesuffix(".desktop")
    if (role := role_of(name)) and (app := chosen(role)):
        return app  # "Files" is also what one file manager calls itself, whatever the user has
    every = installed(hidden=True)
    if exact := next((a for a in every if a.id == name), None) or next(
            (a for a in every if a.id.casefold() == name.casefold()), None):
        return exact
    words = _spoken(name)
    if not words:
        return None
    shown = installed()
    core = _core(words)
    joined = "".join(core)
    for matches in (
            lambda a: _spoken(a.name) == words,
            lambda a: joined in {"".join(_core(_spoken(n))) for n in (a.name, a.id, a.id.rpartition(".")[2], a.window_class) if n}):
        if same := [a for a in shown if matches(a)]:
            return _only(same)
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
    if known.in_terminal:
        return _terminal_with(known, windows)
    # The window has another name than the app. Its program can still tell, unless several apps share it.
    program = known.program
    if not program:
        return None
    others = [a for a in installed(hidden=True) if a.id != known.id and a.command != known.command]
    if any(a.program == program for a in others):
        return None
    return next((w for w in windows if _runs(program, w.pid) and not any(_names(a, w) for a in others)), None)


def _terminal_with(app: App, windows: list[Window]) -> Window | None:
    """The terminal window in which it runs, also inside tmux."""
    from .guard import is_terminal  # these need this module themselves
    from .shortcuts import programs_in
    if not (program := app.program):
        return None
    inside = [w for w in windows if is_terminal(w) and program.name[:15] in programs_in(w)]  # the kernel cuts names
    # One terminal program may have several windows. Then only the title can tell which one it is.
    return next((w for w in inside if sum(o.pid == w.pid for o in windows) == 1 or program.name in _spoken(w.title)), None)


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
    if app.in_terminal:
        return in_terminal([*app.command, *extra])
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
        if role := role_of(name):
            raise RuntimeError(f"the user has not set an app for this ({role}); they may use a website for it")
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
