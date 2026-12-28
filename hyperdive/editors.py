"""What an editor in a terminal says about itself: the user's own keys, its mode, its files. See shortcuts.py.

Neovim answers questions while it runs, so all of it comes from there, whatever plugins or settings files made it.
Vim cannot be asked. Its keys come from another one that reads the same settings, and its files from what it keeps open."""
from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ValidationError

from . import files, terminal
from .hands import combo_of, strokes

SOON = 0.6  # seconds
COMMAND = re.compile(r":\s*[\w%.,$'!&*/?+-]")
KEYS = re.compile(r"\d*[A-Za-z]{1,3}|\d+")  # 5G, dd or ciw: too short for a text, and typed key by key it is right in any mode
MOVES = re.compile(r"(\d )*(shift\+g|g g|[hjklwbe0]|shift\+[46]|shift\+[\[\]]|ctrl\+[dufb]|up|down|left|right|home|end|pageup|pagedown)")  # in normal mode
NAMES = {"lt": "<", "bar": "|", "bslash": "\\", "cr": "enter", "return": "enter", "nl": "ctrl+j", "bs": "backspace", "del": "delete"}
MODES = {"n": "normal", "i": "insert", "x": "visual", "v": "visual", "V": "visual", "\x16": "visual", "c": "command line", "t": "terminal", "R": "replace", "s": "select"}
ASK = """(function()
  local a, f, b = vim.api, vim.fn, vim.api.nvim_get_current_buf()
  local out = { mode = a.nvim_get_mode().mode, file = a.nvim_buf_get_name(b), kind = vim.bo[b].buftype, type = vim.bo[b].filetype,
    modified = vim.bo[b].modified, line = f.line("."), lines = a.nvim_buf_line_count(b), tick = a.nvim_buf_get_changedtick(b), directory = f.getcwd(),
    error = vim.v.errmsg, search = f.getreg("/"), others = {}, keys = {} }
  for _, i in ipairs(f.getbufinfo({ buflisted = 1 })) do if i.bufnr ~= b and i.name ~= "" then table.insert(out.others, i.name) end end
  for _, m in ipairs({ "n", "x", "i" }) do
    for _, list in ipairs({ a.nvim_buf_get_keymap(b, m), a.nvim_get_keymap(m) }) do
      for _, k in ipairs(list) do table.insert(out.keys, { m, f.keytrans(k.lhsraw or k.lhs), k.desc or "", k.rhs or "" }) end
    end
  end
  return vim.json.encode(out)
end)()"""


class Neovim(BaseModel):
    mode: str
    file: str
    kind: str
    type: str
    modified: bool
    line: int
    lines: int
    tick: int
    directory: str
    error: str
    others: list[str] | dict[str, str]  # Lua has only one kind of table, so an empty list may come as either
    keys: list[tuple[str, str, str, str]] | dict[str, str]

    @property
    def doing(self) -> str:
        return MODES.get(self.mode[:1], self.mode)

    def told(self) -> str:
        new = "a new file that is not on the disk yet, " if self.file and not self.kind and "://" not in self.file and not Path(self.file).exists() else "the file "
        what = f"{new}{files.short(Path(self.file))} is open and in front" if self.file and not self.kind else f"a {self.type or self.kind} window" if self.kind else "an empty file without a name"
        others = f", also open: {', '.join(files.short(Path(o)) for o in self.others[:8])}" if isinstance(self.others, list) and self.others else ""
        return (f"{what}{', changed and not saved' if self.modified and not self.kind else ''}, line {self.line} of {self.lines}, "
                f"in {self.doing} mode, version {self.tick}, in the directory {files.short(Path(self.directory))}{others}")


def presses(keys: str) -> str:
    """<Space>sf as we press it: space s f. Empty if one of them cannot be pressed."""
    found = []
    for key in re.findall(r"<[^<>\s]+>|.", keys):
        name = key[1:-1] if len(key) > 1 else key
        held, last = re.fullmatch(r"((?:[A-Za-z]-)*)(.+)", name).groups()  # type: ignore[union-attr]
        if "C-" in held.upper() and "S-" not in held.upper() and len(last) == 1:
            last = last.lower()  # they write <C-K> for ctrl+k
        found.append(combo_of(held + NAMES.get(last.lower(), last)))
    return " ".join(found) if found and all(found) else ""


def socket(now: terminal.Front) -> str:
    """Where this one takes questions. The part that does is a process of its own."""
    place = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    return next((str(found) for p in now.all for found in place.glob(f"*.{p.pid}.0") if found.is_socket()), "")


def _ask(at: str, *words: str) -> str:
    try:
        done = subprocess.run(["nvim", "--server", at, *words], capture_output=True, text=True, timeout=SOON)
    except (OSError, subprocess.TimeoutExpired):  # it waits for a key itself
        return ""
    return done.stdout or done.stderr if done.returncode == 0 else ""


def neovim(socket: str) -> Neovim | None:
    quoted = ASK.replace("'", "''")
    try:
        return Neovim.model_validate_json(_ask(socket, "--remote-expr", f"luaeval('{quoted}')"))
    except ValidationError:
        return None


def neovim_keys(now: Neovim) -> list[tuple[str, str, str]]:
    """What to press, what it does, and when. Those for the mode it is in come first."""
    found: dict[tuple[str, str], tuple[str, str, str]] = {}
    for mode, keys, about, runs in now.keys if isinstance(now.keys, list) else ():
        does = about or runs
        if not does or keys.startswith("<Plug>") or not about and runs.startswith("<Plug>") or about.startswith(":help") or not (press := presses(keys)):
            continue
        found.setdefault((mode, press), (press, does, "" if mode == "n" else f"in {MODES[mode]} mode"))
    here = "i" if now.doing == "insert" else "x" if now.doing == "visual" else "n"
    return [found[k] for k in sorted(found, key=lambda k: k[0] != here)]


def neovim_send(socket: str, text: str) -> None:
    """As if it was typed, and not pasted: pasted text goes into the file, also when it is a command."""
    first = "<C-\\><C-N>" if COMMAND.match(text) else ""  # whatever mode it is in
    if subprocess.run(["nvim", "--server", socket, "--remote-send", first + text.replace("<", "<lt>")],
                      capture_output=True, timeout=2).returncode:
        raise RuntimeError("the editor did not take that")


def neovim_text(socket: str) -> str:
    try:
        return str(json.loads(_ask(socket, "--remote-expr", 'json_encode(join(getline(1, "$"), "\\n"))')))
    except ValueError:
        raise RuntimeError("the editor waits for a key and does not answer") from None


# --- Vim ----------------------------------------------------------------------------------------------

def vim_files(now: terminal.Front) -> list[Path]:
    """It keeps a swap file beside each file that it has open."""
    found = []
    for p in now.all:
        try:
            links = [os.readlink(f) for f in Path(f"/proc/{p.pid}/fd").iterdir()]
        except OSError:
            continue
        for link in links:
            if swap := re.fullmatch(r"\.(.+)\.sw[a-p]", Path(link).name):
                file = Path(link).with_name(swap[1])
                found.append(Path(swap[1].replace("%", "/")) if "%" in swap[1] else file)
    return found or [f for f in now.process.files]


def vim_told(now: terminal.Front, opened: list[Path]) -> str:
    def one(file: Path) -> str:
        saved = files.Stamp.of(file).changed
        return files.short(file) + (f" (saved last at {datetime.fromtimestamp(saved / 1e9):%H:%M:%S.%f})"[:-5] + ")" if saved else " (new, not on the disk yet)")
    return f"{', '.join(map(one, opened)) + ' is open and in front' if opened else 'no file yet'}, in the directory {files.short(now.directory)}"


def vim_keys(program: str) -> tuple[tuple[str, str, str], ...]:
    home = Path.home()
    settings = [f for f in (home / ".vimrc", home / ".vim/vimrc", home / ".config/vim/vimrc") if f.is_file()]
    return _vim_keys(program, tuple((str(f), f.stat().st_mtime_ns) for f in settings)) if settings else ()


@functools.lru_cache(maxsize=2)
def _vim_keys(program: str, _settings: tuple[tuple[str, int], ...]) -> tuple[tuple[str, str, str], ...]:
    with tempfile.NamedTemporaryFile("r", prefix="hyperdive-") as out:
        try:
            subprocess.run([program, "-N", "-es", "-i", "NONE", "-n", "-u", _settings[0][0], "-c", f"redir! > {out.name} | silent map | silent map! | redir END | qa!"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=1.5)
        except (OSError, subprocess.TimeoutExpired):
            return ()
        rows = (re.match(r"([nvxsoilct! ]{1,3})\s+(\S+)\s+[*&@ ]*(\S.*)", line) for line in out.read().splitlines())
    when = {"i": "in insert mode", "!": "in insert mode", "v": "in visual mode", "x": "in visual mode"}
    return tuple((press, m[3], when.get(m[1].strip()[:1], "")) for m in rows if m and not m[2].startswith("<Plug>") and (press := presses(m[2])))


def vim_send(text: str, press: Callable[[list[str]], None]) -> None:
    if COMMAND.match(text):  # it does not tell whether it is in insert mode
        press(["esc"])
        time.sleep(0.15)  # together with the next key it would mean alt
    press(strokes(text))


# --- Reading ------------------------------------------------------------------------------------------

def private(file: Path) -> bool:
    """Only the user may read it, or git was told to leave it out, as with keys and passwords."""
    try:
        if not file.stat().st_mode & 0o044:
            return True
        return subprocess.run(["git", "-C", str(file.parent), "check-ignore", "-q", file.name], capture_output=True, timeout=1).returncode == 0
    except FileNotFoundError:  # not saved yet, or no git
        return False
    except (OSError, subprocess.TimeoutExpired):
        return True


def parts(text: str, about: str, line: int = 1, most: int = 160, around: int = 4) -> str:
    """The lines with their numbers: those near what mentions these words, or those near this one."""
    lines = text.split("\n")
    wanted = files.words(about)
    hits = [i for i, one in enumerate(lines) if wanted and wanted <= files.words(one)] or [i for i, one in enumerate(lines) if wanted & files.words(one)]
    if wanted and not hits:
        return ""
    start = max(0, min(line - 1 - most // 2, len(lines) - most))
    shown = sorted({n for i in hits for n in range(max(0, i - around), min(len(lines), i + around + 1))}) if hits else range(start, min(len(lines), start + most))
    return "\n".join(f"{n + 1}: {lines[n]}" for n in list(shown)[:most])
