"""Does "open my terminal" open what the Hyprland config says? Run with tests/lab/lab.sh; `ask [kitty] [thunar] [alacritty]` uses the real models (LIVE=1)."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

from general_kit import Run, hypr, live
from hyperdive import apps

# Not what would be opened without it: those are Alacritty and Nautilus.
KEYS = '''
local term = "kitty"
hl.bind("SUPER + RETURN", hl.dsp.exec_cmd(term))
hl.bind("SUPER + E", hl.dsp.exec_cmd("uwsm app -- thunar"))
hl.env("EDITOR", "nvim")
'''


def report(what: str, ok: bool, more: str) -> None:
    print(f"{'PASS' if ok else 'FAIL'} {what}: {more}", flush=True)


def windows() -> list[str]:
    return [w.app for w in hypr.windows()]


def direct() -> None:
    """Without a model: an app without a window of its own, and going back to it."""
    began = time.monotonic()
    first = apps.open_app("text editor")
    report("editor in the terminal", first.window.app == "kitty" and not first.already_open, f"{first.app.id} in {first.window.app}, {time.monotonic() - began:.1f} s")
    time.sleep(1)
    apps.open_app("terminal", new=True)
    again = apps.open_app("my editor")
    report("the same editor again", again.already_open and again.window.address == first.window.address, f"windows {windows()}")


async def ask(goal: str, wanted: str) -> None:
    before = windows()
    run: Run = await live(goal)
    came = [w for w in windows() if w not in before]
    report(goal, len(came) == 1 and wanted in came[0].lower(), f"opened {came}; {run.actions}; {run.seconds} s; {run.result}")


config = Path(os.environ["XDG_CONFIG_HOME"]) / "hypr" / "hyprland.lua"
config.write_text(config.read_text() + KEYS)
if "ask" in sys.argv:
    for goal, wanted in (("open my terminal", "kitty"), ("open the file manager", "thunar"), ("open Alacritty", "alacritty")):
        if not sys.argv[2:] or wanted in sys.argv[2:]:
            asyncio.run(ask(goal, wanted))
else:
    direct()
subprocess.run(["pkill", "-f", os.environ["ISO"]])
