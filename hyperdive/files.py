"""Files that the user names, and the dialogs in which programs ask for one.

A dialog may belong to the app, or to the desktop portal and so to another process. Some list their controls, some do
not. All of them take a whole path, so nothing has to be looked for in their lists.
"""
from __future__ import annotations

import fnmatch
import functools
import glob
import os
import re
import subprocess
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from .screen import Element, Screen, clean
from .types import Window

FEW = 40  # files of a project, to name them all
SECONDS, MOST = 1.0, 60_000  # for one search through the user's folders
SKIPPED = {"node_modules", "__pycache__", "venv", "target", "site-packages"}
ROWS = {"list item", "tree item", "table cell"}
TITLE = re.compile(r"\b(open|choose|select|upload|save)\b.*\b(files?|folders?|images?|pictures?|documents?|as)\b|^(open|save)$", re.IGNORECASE)
ASKED = "Ask the user which one"


class Unclear(ValueError):
    """No file fits what was asked for, or more than one."""


@dataclass(frozen=True)
class Stamp:
    """Whether a file is there, and which version of it."""
    size: int = -1
    changed: int = 0

    @staticmethod
    def of(path: Path) -> Stamp:
        try:
            found = path.stat()
        except OSError:
            return Stamp()
        return Stamp(found.st_size, found.st_mtime_ns)


def words(text: str) -> set[str]:
    """Letters and digits only: people say "holiday 2" for holiday_2.jpg."""
    text = unicodedata.normalize("NFC", text).casefold()
    plain = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in text)
    return set(re.sub(r"(?<=\d)(?=[^\W\d])|(?<=[^\W\d])(?=\d)", " ", plain).split())


def named(path: Path, said: str) -> bool:
    """Whether the user said this file's name, with or without its ending."""
    name = words(path.stem)
    return bool(name) and name <= words(said)


def short(path: Path) -> str:
    home = Path.home()
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)


# --- Which file is meant ---------------------------------------------------------------------------

def to_open(asked: str, said: str, told: bool = False) -> Path:
    """The file that is asked for. `said` is what the user said, as a planner may make up a folder.
    `told`: the user was asked which of several it is, so a whole path is the answer to that."""
    path = Path(asked).expanduser()
    if path.is_absolute() and (told or asked in said or str(path) in said):
        if not path.is_file():
            raise Unclear(f"there is no file {asked}")
        return path
    found = _fitting(path.name, [] if path.is_absolute() else [*path.parts[:-1]])
    if path.is_absolute() and path.is_file() and path not in found:
        found.append(path)
    if len(found) > 1 and len(there := [p for p in found if _folder_said(p, found, said)]) == 1:
        found = there
    if not found:
        raise Unclear(f"no file called “{path.name}” was found in the user's folders")
    if len(found) > 1:
        raise Unclear(f"{len(found)} files fit: {', '.join(map(short, found[:6]))}. {ASKED}, then use its whole path")
    return found[0]


def _folder_said(path: Path, among: list[Path], said: str) -> bool:
    """Whether the user said something that only this one's folders are called."""
    others = {w for p in among if p != path for w in words(str(p.parent))}
    return bool((words(str(path.parent)) - others) & words(said))


def _fitting(name: str, folders: list[str]) -> list[Path]:
    """The best matches: the same name, then without the ending, then all its words among others."""
    wanted, best, found = words(name), 3, list[Path]()
    for path in _files(Path.home()):
        if folders and not {*map(str.casefold, folders)} <= {*map(str.casefold, path.parts[:-1])}:
            continue
        same = 0 if path.name.casefold() == name.casefold() else 1 if words(path.stem) == wanted else 2 if wanted and wanted <= words(path.name) else 3
        if same < best:
            best, found = same, []
        if same == best < 3:
            found.append(path)
    return found


def _files(top: Path) -> list[Path]:
    """Nearest first, without hidden folders and what programs keep for themselves."""
    end, found, waiting = time.monotonic() + SECONDS, list[Path](), deque([top])
    while waiting and time.monotonic() < end and len(found) < MOST:
        try:
            with os.scandir(waiting.popleft()) as entries:
                for e in entries:
                    if e.name.startswith(".") or e.name in SKIPPED:
                        continue
                    if e.is_dir(follow_symlinks=False):
                        waiting.append(Path(e.path))
                    elif e.is_file():
                        found.append(Path(e.path))
        except OSError:
            continue
    return found


def _of_project(directory: Path) -> list[Path]:
    """What git knows of or would add, so without what it was told to leave out. Empty if this is no project."""
    try:
        done = subprocess.run(["git", "-C", str(directory), "ls-files", "-z", "--cached", "--others", "--exclude-standard"], capture_output=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [directory / os.fsdecode(name) for name in done.stdout.split(b"\0") if name] if done.returncode == 0 else []


def listed(directory: Path) -> list[str]:
    """What is in a small project, or else the names in the directory, folders with a slash."""
    if known := [p for p in _of_project(directory) if not any(part.startswith(".") for part in p.relative_to(directory).parts)]:
        if len(known) <= FEW:
            return sorted((str(p.relative_to(directory)) for p in known), key=str.casefold)
        names = {p.relative_to(directory).parts for p in known}
        return sorted({n[0] + "/" * (len(n) > 1) for n in names if not n[0].startswith(".")}, key=str.casefold)
    try:
        return sorted((e.name + "/" * e.is_dir() for e in os.scandir(directory) if not e.name.startswith(".")), key=str.casefold)
    except OSError:
        return []


def look_for(said: str, directory: Path, most: int = 20) -> list[Path]:
    """Files whose name or folders have these words, the best and nearest first. "read me" is README.md, too."""
    wanted, joined = words(said), "".join(sorted(words(said), key=said.casefold().find))
    if not wanted:
        return []
    ranked = []
    for path in _of_project(directory) or _files(directory):
        name, stem = path.name.casefold(), "".join(c for c in path.stem.casefold() if c.isalnum())
        inside = path.relative_to(directory)
        if name == said.strip().casefold() or stem == joined:
            rank = 0
        elif joined in "".join(c for c in name if c.isalnum()) or wanted <= words(path.name) or glob.has_magic(said) and fnmatch.fnmatch(name, said.strip().casefold()):
            rank = 1
        elif wanted <= words(str(inside)):
            rank = 2
        else:
            continue
        ranked.append((rank, len(inside.parts), str(inside).casefold(), path))
    return [path for *_, path in sorted(ranked)[:most]]


def mentioning(said: str, directory: Path, most: int = 20) -> list[str]:
    """Where a text stands in the files of a project, as file:line, the first place in each. Not what it says there."""
    try:
        done = subprocess.run(["git", "-C", str(directory), "grep", "-n", "-I", "-i", "-F", "-m1", "--untracked", "-z", "-e", said], capture_output=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = (line.split("\0") for line in done.stdout.decode(errors="replace").splitlines())
    return [f"{row[0]}:{row[1]}" for row in rows if len(row) > 2][:most] if done.returncode == 0 else []


def to_save(asked: str) -> Path:
    """Where a new file goes: the folder that is named, otherwise the one for downloads."""
    if not asked.isprintable() or asked.endswith("/"):
        raise Unclear("that is not a name for a file")
    path = Path(asked).expanduser()
    if not path.is_absolute():
        first, *rest = path.parts
        inside = next((f for f in [*_places(), *_folders(Path.home())] if rest and f.name.casefold() == first.casefold()), None)
        path = inside.joinpath(*rest) if inside else (Path.home() if rest else _places()[0]) / path
    path = path.parent.resolve() / path.name
    if not path.parent.is_dir():
        raise Unclear(f"there is no folder {short(path.parent)}")
    if path.is_dir():
        raise Unclear(f"{short(path)} is a folder: give a name for the file too")
    return path


@functools.cache
def _places() -> tuple[Path, ...]:
    """The user's folders for downloads, documents and so on, whatever they are called."""
    from gi.repository import GLib
    kinds = GLib.UserDirectory
    found = [GLib.get_user_special_dir(k) for k in (
        kinds.DIRECTORY_DOWNLOAD, kinds.DIRECTORY_DOCUMENTS, kinds.DIRECTORY_DESKTOP, kinds.DIRECTORY_PICTURES, kinds.DIRECTORY_MUSIC, kinds.DIRECTORY_VIDEOS)]
    return tuple(p for f in found if f and (p := Path(f)).is_dir()) or (Path.home(),)


def _folders(top: Path) -> list[Path]:
    try:
        return [p for p in top.iterdir() if p.is_dir()]
    except OSError:
        return []


# --- The dialog ------------------------------------------------------------------------------------

def can_ask(screen: Screen) -> bool:
    """Whether the window in front may be a file dialog. A page or a program's only window never is."""
    front = screen.active
    return bool(front) and not screen.pages and not any(e.role == "terminal" for e in screen.elements) and (
        _of_portal(front) or front.floating or any(w.pid == front.pid and w.address != front.address for w in screen.windows))


def is_dialog(screen: Screen) -> bool:
    """Whether it surely is one, as far as its owner and title tell."""
    front = screen.active
    return bool(front) and can_ask(screen) and (_of_portal(front) or bool(TITLE.search(front.title)))


def _of_portal(window: Window) -> bool:
    return "portal" in window.app.lower()


def accept_key(how: str) -> str:
    """The underlined letter of the button that takes the file. Some dialogs are made without a default button, and there Enter does nothing."""
    from gi.repository import GLib
    english = "_Open" if how == "open" else "_Save"
    label = GLib.dpgettext2("gtk30", "Stock label", english)
    letter = next((found[1].lower() for text in (label, english) if (found := re.search(r"_([A-Za-z])", text))), "o")
    return f"alt+{letter}"


def holds(there: Element, path: Path) -> bool:
    """Whether the field has this path."""
    return bool(there.full) and there.full == clean(str(path), len(str(path)))


def field(screen: Screen) -> Element | None:
    """Where the name goes, if it has the keyboard."""
    return next((e for e in screen.elements if e.role in {"entry", "text", "combo box"} and "focused" in e.states), None)


def chosen(screen: Screen) -> list[str]:
    """What this dialog would give to the app now, if it tells: what is written in its field, or marked in its list.
    A name that is only written, and not in the list, is that of a new file."""
    rows = [e.name for e in screen.elements if e.role in ROWS]
    if there := field(screen):
        if (path := Path(there.full).expanduser()).is_absolute():
            return [path.name] if path.is_file() else []
        if there.full:
            return [there.full] if there.full in rows or there.value in rows else []
    return [e.name for e in screen.elements if e.role in ROWS and "selected" in e.states and re.search(r"\.\w{1,8}$", e.name)]
