"""A calm, realistically sized desktop for the music tests. Import only inside the lab."""
from __future__ import annotations

import contextlib
import subprocess
import time

import lab
from gi.repository import GLib
from hyperdive import hypr
from hyperdive.screen import observe
from hyperdive.types import Window

SIZE = "1916x1038"
APP = "youtube_music"


def _wake_pointer() -> None:
    """After a change of size the outer compositor sends clicks and keys only once the pointer comes in again."""
    for step in ((5., 5.), (-3000., -3000.), (400., 300.), (9., 9.)):
        lab._call(lab._path, lab._I, "NotifyPointerMotionRelative", GLib.Variant("(dd)", step))
        time.sleep(0.1)


def music_window() -> Window | None:
    return next((w for w in hypr.windows() if APP in w.app), None)


def settle_desktop(seconds: float = 45) -> Window:
    """Real screen size, no "not responding" dialogs, the app loaded and in front."""
    for lua in (f'hl.monitor({{output="WAYLAND-1",mode="{SIZE}",position="0x0",scale=1}})',
                "hl.config({misc={enable_anr_dialog=false}})"):
        subprocess.run(["hyprctl", "eval", lua], capture_output=True)
    end, calm = time.monotonic() + seconds, 0
    while time.monotonic() < end and calm < 3:
        window = music_window()
        with contextlib.suppress(RuntimeError):  # a brand-new window cannot be closed yet
            for other in hypr.windows():
                if APP not in other.app:
                    hypr.close(other.address)
            if window and not window.active:
                hypr.focus(window.address)
        calm = calm + 1 if window and window.active and len(observe().elements) > 40 else 0
        time.sleep(0.4)
    if calm < 3:
        raise SystemExit("the desktop never became calm")
    for _ in range(6):
        _wake_pointer()
        if _input_works():
            return window
    raise SystemExit("clicks and keys do not reach the app")


def _input_works() -> bool:
    """Type one letter into the search box, see that the app noticed, and take it back."""
    box = next((e for e in observe().elements if e.role == "combo box"), None)
    if not box:
        return False
    hands = lab.hands()
    hands.click(box.x, box.y)
    time.sleep(0.3)
    hands.key("a")
    time.sleep(0.7)
    noticed = any(e.name == "Clear" for e in observe().elements)
    for combo in ("ctrl+a", "backspace", "escape"):
        hands.key(combo)
        time.sleep(0.15)
    hands.click(1250, box.y)  # an empty strip, so that the keyboard leaves the box
    time.sleep(0.4)
    return noticed
