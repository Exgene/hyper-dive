"""Files in a terminal, as people ask for them: in the editor that is in front, and in its directory. Run with tests/lab/lab.sh and LIVE=1.

NVIM_HOME=... is a folder with `config` and `share`, copies of ~/.config/nvim and ~/.local/share/nvim, to try it with somebody's own keys.
What is checked is what Neovim, tmux and the files say, never what the agent claims."""
from __future__ import annotations

import asyncio
import functools
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import general_kit
from general_kit import Run, hypr, live, start
from hyperdive import editors, shortcuts, terminal, tmux

HOME = Path.home()
WORK = HOME / "code" / "tulips"
os.environ["TMUX_TMPDIR"] = str(HOME)  # never the tmux of whoever runs this
os.environ.pop("TMUX", None)
OWN = Path(os.environ["NVIM_HOME"]) if "NVIM_HOME" in os.environ else None
KEYS = 'let mapleader = " "\nnnoremap <leader>w :w<CR>\nnnoremap <leader>rn :set relativenumber!<CR>\nset hidden\n'


KEPT: dict[Path, str] = {}


def asked(*words: str) -> str:
    return subprocess.run(["tmux", *words], capture_output=True, text=True).stdout.strip()


def prepare() -> None:
    (WORK / "docs").mkdir(parents=True)
    for name, text in {"README.md": "# Tulips\n\nHow to grow a tulip.\nThe red tulip is tall.\nThe end.\n", "docs/growing.md": "# Growing\nWater them.\n",
                       "main.py": "def greet(name):\n    print('hello', name)\n\n\ndef water(litres):\n    return litres * 2\n", "app.toml": "port = 1\n"}.items():
        (WORK / name).write_text(text)
        KEPT[WORK / name] = text
    (HOME / "README.txt").write_text("the wrong one\n")
    subprocess.run(["git", "init", "-q", str(WORK)])
    (HOME / ".tmux.conf").write_text("unbind C-b\nset -g prefix C-s\nbind c new-window -c '#{pane_current_path}'\nset -g base-index 0\n")
    if not OWN:
        (HOME / ".config/nvim").mkdir()
        (HOME / ".config/nvim/init.vim").write_text(KEYS)
    else:
        os.symlink(OWN / "config/nvim", HOME / ".config/nvim")
    start("ghostty", f"--command=env TMUX_TMPDIR={HOME} SHELL=/bin/bash tmux new-session -s work -c {WORK} bash --norc")
    until(lambda: (w := front()) and tmux.client(w), 20)


def until(ready: Callable[[], object], seconds: float = 8) -> bool:
    end = time.monotonic() + seconds
    while not ready() and time.monotonic() < end:
        time.sleep(0.1)
    return bool(ready())


def front():
    return next((w for w in hypr.windows() if "ghostty" in w.app.lower()), None)


def inside() -> str:
    return shortcuts.inside(front())


def clean_up(program: str) -> None:
    """The same files again, and one tab with this program."""
    asked("new-window", "-t", "work:", "-c", str(WORK), *(["env", f"XDG_DATA_HOME={OWN}/share"] if OWN else []), "bash", "--norc") if not program else asked(
        "new-window", "-t", "work:", "-c", str(WORK), "bash", "--norc", "-c", f"{f'XDG_DATA_HOME={OWN}/share ' if OWN else ''}{program}; exec bash --norc")
    asked("kill-window", "-a")
    until(lambda: inside() if program else (now := terminal.front(front())) and now.waits)
    time.sleep(1.5 if OWN and program else 0.4)


@dataclass(frozen=True)
class Case:
    goal: str
    program: str
    ok: Callable[[], bool]
    tabs: int = 1


def shows(name: str) -> Callable[[], bool]:
    return lambda: f"tulips/{name} is open" in inside() or f"tulips/{name} (saved" in inside()


def buffer() -> str:
    now = terminal.front(front())
    return editors.neovim_text(editors.socket(now)) if now else ""


general_kit.Agent = functools.partial(general_kit.Agent, never=True)  # type: ignore[misc]  # nobody is asked, as many use it

CASES = {
    "open": Case("Can you open the readme file?", "nvim", shows("README.md")),
    "search": Case("Can you search for um read me file? In the current directory.", "nvim", shows("README.md")),
    "folder": Case("open the growing notes in the docs folder", "nvim", shows("docs/growing.md")),
    "line": Case("go to line 5", "nvim main.py", lambda: "line 5 of" in inside()),
    "function": Case("take me to the water function", "nvim main.py", lambda: "line 5 of" in inside()),
    "replace": Case("replace red with yellow everywhere in this file and save it", "nvim README.md", lambda: "yellow tulip is tall" in (WORK / "README.md").read_text()),
    "add": Case("add a line at the end that says Water them daily, then save", "nvim README.md", lambda: (WORK / "README.md").read_text().rstrip().endswith("Water them daily") and "The end." in (WORK / "README.md").read_text()),
    "delete": Case("delete the first line", "nvim README.md", lambda: buffer().startswith("\nHow to grow a tulip")),
    "undo": Case("delete line 3 and then undo that", "nvim README.md", lambda: buffer().startswith("# Tulips\n\nHow to grow")),
    "read": Case("what does the water function return?", "nvim main.py", lambda: "main.py" in inside()),
    "vim": Case("open the readme file", "vim", shows("README.md")),
    "vim edit": Case("replace tall with short and save", "vim README.md", lambda: "tulip is short" in (WORK / "README.md").read_text()),
    "shell": Case("open the readme in the current directory in neovim", "", shows("README.md")),
    "shell find": Case("is there a readme in this folder?", "", lambda: True),
    "own keys": Case("use my shortcut to search files and open growing", "nvim", shows("docs/growing.md")),
    "own search": Case("search the text of all files for litres and open the first one", "nvim", shows("main.py")),
    "beside": Case("open a new tmux tab here and run git status in it", "nvim README.md", lambda: len(asked("list-windows").splitlines()) == 2, tabs=2),
}


async def main(names: list[str]) -> None:
    prepare()
    passed = 0
    for name in names or list(CASES):
        case = CASES[name]
        for file, text in KEPT.items():
            file.write_text(text)
        clean_up(case.program)
        run: Run = await live(case.goal, steps=12, seconds=45, approve=lambda _: True)
        ok = until(case.ok, 2)
        windows, tabs = sum("ghostty" in w.app.lower() for w in hypr.windows()), len(asked("list-windows").splitlines())
        calm = windows == 1 and tabs <= case.tabs
        passed += ok and calm
        print(f"{'PASS' if ok and calm else 'FAIL'} {name} {run.seconds} s; windows {windows}, tabs {tabs}; {run.actions}; {run.result}", flush=True)
        if not (ok and calm):
            print("     shows", inside(), "\n     " + "\n     ".join(run.notes), flush=True)
    print(f"{passed} of {len(names or CASES)}")


asyncio.run(main(sys.argv[1:]))
subprocess.run(["tmux", "kill-server"])
