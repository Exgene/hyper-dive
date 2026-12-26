"""What the user's own Hyprland config says about programs: which commands have a key or run at login, and which variables are set.

Hyprland does not tell what a key in a Lua config runs, so the files are read, in the order in which Hyprland loads them.
Nothing in them is run."""
from __future__ import annotations

import glob
import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

# Of a Lua line only what makes up a text: strings and names, joined with "..".
_LUA_PART = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|os\.getenv\(\s*["']\w+["']\s*\)|[A-Za-z_][\w.]*)"""
_LUA_TEXT = re.compile(rf"{_LUA_PART}(?:\s*\.\.\s*{_LUA_PART})*")
_LUA_COMMENT = re.compile(r"""("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')|--\[\[.*?\]\]|--[^\n]*""", re.DOTALL)
_LUA_SET = re.compile(rf"^\s*(?:local\s+)?([\w.]+)\s*=\s*({_LUA_TEXT.pattern})\s*,?\s*$")

type Stamps = tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class HyprConfig:
    keys: tuple[str, ...] = ()   # commands that have a key; those of the file loaded last come first
    login: tuple[str, ...] = ()  # commands that Hyprland starts with
    env: dict[str, str] = field(default_factory=dict)
    root: Path | None = None
    stamps: Stamps = ()          # when the files were last changed


_last = HyprConfig()


def stamps_of(paths: Iterable[Path | str]) -> Stamps:
    """Zero for one that does not exist, so that it is noticed when it comes."""
    def changed(path: str) -> int:
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return 0
    return tuple((p, changed(p)) for p in sorted({str(p) for p in paths}))


def read() -> HyprConfig:
    """Parsed again only after a change."""
    global _last
    home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "hypr"
    named = os.environ.get("HYPRLAND_CONFIG")
    root = next((p for p in ([Path(named)] if named else [home / "hyprland.lua", home / "hyprland.conf"]) if p.is_file()), None)
    if root is None:
        return HyprConfig()
    if root != _last.root or stamps_of(p for p, _ in _last.stamps) != _last.stamps:
        _last = _Reader(root).config()
    return _last


@dataclass
class _File:
    keys: list[str] = field(default_factory=list)
    login: list[str] = field(default_factory=list)


@dataclass
class _Reader:
    root: Path
    names: dict[str, str] = field(default_factory=dict)  # the variables of the config
    env: dict[str, str] = field(default_factory=dict)
    files: list[_File] = field(default_factory=list)
    seen: dict[Path, int] = field(default_factory=dict)
    watched: set[Path] = field(default_factory=set)

    def config(self) -> HyprConfig:
        (self._lua if self.root.suffix == ".lua" else self._conf)(self.root)
        last_first = self.files[::-1]
        # The times from before reading: what changes meanwhile is then read again.
        stamps = dict(stamps_of(self.watched)) | {str(p): t for p, t in self.seen.items()}
        return HyprConfig(tuple(c for f in last_first for c in f.keys), tuple(c for f in last_first for c in f.login), self.env,
                          self.root, tuple(sorted(stamps.items())))

    def _text(self, file: Path) -> str:
        if file in self.seen:
            return ""
        self.seen[file] = stamps_of([file])[0][1]
        try:
            return file.read_text(errors="replace")
        except OSError:
            return ""

    # --- Lua ---

    def _lua(self, file: Path) -> None:
        found = _File()
        for line in _statements(_LUA_COMMENT.sub(lambda m: m[1] or "", self._text(file))):
            for wanted in re.findall(r"""\b(?:require|dofile)\s*\(?\s*["']([^"']+)["']""", line):
                plain, dotted = self.root.parent / os.path.expanduser(wanted), self.root.parent / wanted.replace(".", "/")
                options = [plain, plain.with_name(plain.name + ".lua"), dotted.with_name(dotted.name + ".lua"), dotted / "init.lua"]
                there = next((n for n, o in enumerate(options) if o.is_file()), len(options))
                self.watched.update(options[:there])  # one of these would be taken instead
                if there < len(options):
                    self._lua(options[there])
            if assigned := _LUA_SET.match(line):
                for value in self._values(assigned[2]):
                    self.names[assigned[1].rpartition(".")[2]] = value
            elif bound := re.search(r"\bbind\w*\s*\((.*)", line, re.DOTALL):
                found.keys += self._values(bound[1].partition(",")[2])
            elif setting := re.search(r"\benv\s*\((.*)", line):
                if len(pair := list(self._values(setting[1]))) == 2:
                    self.env[pair[0]] = pair[1]
            elif started := re.search(r"\bexec_cmd\s*\((.*)", line):
                found.login += list(self._values(started[1]))[:1]  # after it come rules for its window
        self.files.append(found)

    def _values(self, expression: str) -> Iterator[str]:
        for match in _LUA_TEXT.finditer(expression):
            parts = [self._value(p) for p in re.findall(_LUA_PART, match[0])]
            if None not in parts:
                yield "".join(p or "" for p in parts)

    def _value(self, part: str) -> str | None:
        if part[0] in "\"'":
            return re.sub(r"\\(.)", r"\1", part[1:-1])
        if variable := re.match(r"""os\.getenv\(\s*["'](\w+)""", part):
            return os.environ.get(variable[1], "")
        return self.names.get(part.rpartition(".")[2])

    # --- The older hyprland.conf ---

    def _conf(self, file: Path) -> None:
        found = _File()
        for line in self._text(file).splitlines():
            line = re.sub(r"(?<!#)#(?!#).*", "", line).replace("##", "#")
            key, equals, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not equals:
                continue
            for name in sorted(self.names, key=len, reverse=True):
                value = value.replace(f"${name}", self.names[name])
            if key.startswith("$"):
                self.names[key[1:]] = value
            elif key == "source":
                pattern = file.parent / os.path.expandvars(os.path.expanduser(value))
                self.watched.update({pattern.parent} if glob.has_magic(str(pattern)) else {pattern})
                for path in sorted(glob.glob(str(pattern))):
                    self._conf(Path(path))
            elif key in {"env", "envd"}:
                name, _, setting = value.partition(",")
                self.env[name.strip()] = setting.strip()
            elif key.startswith("bind") and (command := re.search(r",\s*exec\s*,\s*(.+)", value)):
                found.keys.append(_without_rules(command[1]))
            elif key in {"exec-once", "exec"}:
                found.login.append(_without_rules(value))
        self.files.append(found)


def _without_rules(command: str) -> str:
    return re.sub(r"^\[[^\]]*\]\s*", "", command)  # [workspace 2 silent] kitty


def _statements(text: str) -> Iterator[str]:
    """Lines, but a key that is set over several of them in one piece."""
    held = ""
    for line in text.splitlines():
        held = f"{held}\n{line}" if held else line
        if re.search(r"\bbind\w*\s*\(", held) and held.count("(") > held.count(")") and held.count("\n") < 30:
            continue
        yield held
        held = ""
    if held:
        yield held
