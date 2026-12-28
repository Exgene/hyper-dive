"""Mouse and keyboard. DryHands only reports; RealHands uses uinput."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from pathlib import Path

from . import apps, hypr, media, screen, web
from .config import without_keys

Button = Literal["left", "right"]

KEYS = {"ctrl": "LEFTCTRL", "control": "LEFTCTRL", "shift": "LEFTSHIFT", "alt": "LEFTALT",
        "super": "LEFTMETA", "enter": "ENTER", "return": "ENTER", "esc": "ESC", "escape": "ESC",
        "tab": "TAB", "space": "SPACE", "backspace": "BACKSPACE", "delete": "DELETE",
        "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT", "home": "HOME",
        "end": "END", "pageup": "PAGEUP", "pagedown": "PAGEDOWN", "-": "MINUS", "=": "EQUAL",
        ",": "COMMA", ".": "DOT", "/": "SLASH", ";": "SEMICOLON", "'": "APOSTROPHE",
        "[": "LEFTBRACE", "]": "RIGHTBRACE", "\\": "BACKSLASH", "`": "GRAVE"}
KEYS |= {"equal": "EQUAL", "minus": "MINUS", "comma": "COMMA", "period": "DOT", "dot": "DOT",
         "slash": "SLASH", "insert": "INSERT", "pgdn": "PAGEDOWN", "pgup": "PAGEUP", "page_down": "PAGEDOWN", "page_up": "PAGEUP"}
KEYS |= {c: c.upper() for c in "abcdefghijklmnopqrstuvwxyz0123456789"}
KEYS |= {f"f{i}": f"F{i}" for i in range(1, 13)}


def key_names(combo: str) -> list[str]:
    names: list[str] = []
    for key in re.sub(r"(^|\+)\+$", r"\1plus", combo.strip()).lower().split("+"):
        key = "+" if key.strip() == "plus" else key.strip()
        if key in SHIFTED:  # it is only there together with shift
            names += ["LEFTSHIFT"] * ("LEFTSHIFT" not in names)
            key = SHIFTED[key]
        if key not in KEYS:
            raise ValueError(f"unknown key: {combo}")
        names += [KEYS[key]] * (KEYS[key] not in names)
    return ["KEY_" + n for n in names]


SHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', "`1234567890-=[]\\;',./"))


def strokes(text: str) -> list[str]:
    """The key combinations that write this text on a US keyboard."""
    def combo(c: str) -> str:
        if c == " ":
            return "space"
        plain = SHIFTED.get(c) or c.lower()
        if len(plain) != 1 or plain not in KEYS:
            raise ValueError(f"there is no key for “{c}”, and nothing here takes pasted text")
        return f"shift+{plain}" if plain != c else plain
    return [combo(c) for c in text]


HELD = {"ctrl": "ctrl+", "control": "ctrl+", "secondary": "ctrl+", "c": "ctrl+", "alt": "alt+", "opt": "alt+", "option": "alt+", "m": "alt+",
        "shift": "shift+", "s": "shift+", "super": "super+", "cmd": "super+", "win": "super+", "meta": "super+"}
NAMED = {"ppage": "pageup", "npage": "pagedown", "page_up": "pageup", "page_down": "pagedown", "dc": "delete", "ic": "insert", "bspace": "backspace",
         "btab": "shift+tab", "bracketleft": "[", "bracketright": "]"}


def combo_of(key: str) -> str:
    """How programs write a key in their settings (C-s, ctrl-shift-p, alt+Up, %) as we press it: ctrl+s, shift+5. Empty if there is none."""
    held = ""
    while (found := re.match(r"([A-Za-z]+)[-+](?=.)", key)) and (name := HELD.get(found[1].lower())):
        held, key = held + name * (name not in held), key[found.end():]
    try:
        key = strokes(key)[0] if len(key) == 1 else NAMED.get(key.lower(), key.lower().removeprefix("arrow_"))
        if "shift+" in held:
            key = key.removeprefix("shift+")
        key_names(held + key)
    except ValueError:
        return ""  # the mouse, for example
    return held + key


def us_keyboard() -> bool:
    boards = json.loads(hypr._request("j/devices"))["keyboards"]
    return all(b["active_keymap"].startswith("English (US") for b in boards)


@dataclass(frozen=True)
class Clip:
    kind: str  # MIME type
    data: bytes
    sensitive: bool = False  # copied from a password manager: keep it out of clipboard history


# One clipboard entry often comes in several formats, but wl-copy can put back only one.
# Text wins only when nothing more specific (copied files, a picture) is on offer.
BEST = ("x-special/gnome-copied-files", "text/uri-list", "image/png", "image/", "text/plain", "text/")


def best_kind(kinds: list[str]) -> str | None:
    kinds = [k for k in kinds if "/" in k]  # skip X11 aliases such as UTF8_STRING
    return next((k for want in BEST for k in kinds if k.startswith(want)), next(iter(kinds), None))


class Clipboard:
    """Lends the clipboard to a paste, then puts the user's own content back.

    Apps fetch the text only after the keypress, so giving it back waits a moment in the
    background. A second paste in that time keeps the first saved content.
    """
    RESTORE_AFTER = 1.5  # a busy app fetches the text late, and must not get the user's own instead

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.lent = False
        self.saved: Clip | None = None
        self.timer: threading.Timer | None = None

    def lend(self, text: str) -> None:
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            if not self.lent:
                self.saved = self._read()  # raises before anything of the user's is replaced
                self.lent = True
            self._write(Clip("text/plain;charset=utf-8", text.encode()))

    def give_back_soon(self) -> None:
        with self.lock:
            if self.lent:
                self.timer = threading.Timer(self.RESTORE_AFTER, lambda: self._restore(timer))
                timer = self.timer
                timer.start()

    def _restore(self, timer: threading.Timer) -> None:
        with self.lock:
            if self.timer is not timer:  # another paste took over while this one waited
                return
            self.timer, self.lent = None, False
            if self.saved:
                self._write(self.saved)
            else:
                _run(["wl-copy", "--clear"])

    def settled(self) -> None:
        """Give it back now: what is copied or pasted next must be the user's, and must not be replaced a moment later."""
        with self.lock:
            if timer := self.timer:
                timer.cancel()
                self._restore(timer)

    def text(self) -> str | None:
        """What was copied, if it is text."""
        clip = self._read()
        return clip.data.decode(errors="replace") if clip and clip.kind.startswith(("text/", "UTF8")) and not clip.sensitive else None

    def put(self, text: str) -> None:
        self.settled()
        self._write(Clip("text/plain;charset=utf-8", text.encode()))

    def close(self) -> None:
        if timer := self.timer:
            timer.join()

    @staticmethod
    def _read() -> Clip | None:
        listed = _run(["wl-paste", "--list-types"], check=False)
        if listed.returncode:
            if b"Nothing is copied" in listed.stderr:
                return None
            raise RuntimeError("clipboard could not be saved, so nothing was typed")
        kinds = listed.stdout.decode(errors="replace").splitlines()
        if not (kind := best_kind(kinds)):
            return None
        data = _run(["wl-paste", "--no-newline", "--type", kind]).stdout
        return Clip(kind, data, sensitive="x-kde-passwordManagerHint" in kinds)

    @staticmethod
    def _write(clip: Clip) -> None:
        # wl-copy stays behind to serve the data, so it must not hold a pipe we wait on.
        hint = ["--sensitive"] if clip.sensitive else []
        try:
            subprocess.run(["wl-copy", *hint, "--type", clip.kind], input=clip.data, check=True,
                           timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (subprocess.SubprocessError, OSError) as e:
            raise RuntimeError("the clipboard could not be written") from e


def _run(args: list[str], check: bool = True) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(args, capture_output=True, check=check, timeout=5)
    except (subprocess.SubprocessError, OSError) as e:
        raise RuntimeError(f"clipboard could not be saved, so nothing was typed ({args[0]})") from e


def readable(app: str) -> list[str] | None:
    """How to start a Chromium or Electron app so that it lists its controls. They do so only when
    given this flag along with ACCESSIBILITY_ENABLED. None for every other app."""
    from gi.repository import GioUnix
    try:
        info = GioUnix.DesktopAppInfo.new(app.removesuffix(".desktop") + ".desktop")
        args = [a for a in shlex.split(info.get_commandline() or "") if not re.fullmatch(r"%[a-zA-Z]", a)]
    except (TypeError, ValueError, AttributeError):
        return None
    program = shutil.which(args[0]) if args else None
    if not program or not (Path(program).resolve().parent / "v8_context_snapshot.bin").exists():
        return None
    return [*args, "--force-renderer-accessibility"]


class DryHands:
    dry = True
    down_at = 0.0  # when a key or button last went down

    def click(self, x: int, y: int, button: Button = "left", count: int = 1, held: str = "") -> None: pass
    def point(self, x: int, y: int) -> None: pass
    def scroll(self, direction: str, amount: int = 3) -> None: pass
    def pointer(self) -> tuple[int, int] | None: return None
    def drag(self, start: tuple[int, int], end: tuple[int, int]) -> None: pass
    def copied(self) -> str | None: return None
    def copy(self, text: str) -> None: pass
    def key(self, combo: str) -> None:
        for one in combo.split():
            key_names(one)
    def type(self, text: str, terminal: bool = False) -> None: pass
    def press_all(self, combos: list[str]) -> None: pass
    def to_file_name(self) -> None: pass
    def focus(self, address: str) -> None: pass
    def open(self, app: str, new: bool = False) -> apps.Opened | None: return None
    def run(self, command: str, terminal: str, directory: Path | None = None, beside: Callable[[list[str], Path], None] | None = None) -> None: pass
    def workspace(self, target: str) -> None: pass
    def media(self, action: str) -> str: return ""
    def web(self, text: str) -> web.Page | None: return None
    def switch_tab(self, tab: web.Tab) -> None: pass
    def close_tab(self, tab: web.Tab) -> None: pass
    def activate(self, element: screen.Element) -> bool: return False
    def set_value(self, element: screen.Element, value: float) -> bool: return False
    def scroll_to(self, element: screen.Element) -> bool: return False
    def keyboard_to(self, element: screen.Element) -> bool: return False
    def scroll_to_text(self, text: str) -> bool: return False
    def arrange(self, verb: str, address: str, where: str = "") -> None: pass
    def release(self) -> None: pass
    def close(self) -> None: pass


class RealHands(DryHands):
    dry = False
    NAME = "hyper-dive virtual input"
    ADOPT = 0.4    # the compositor needs a moment to adopt a new device
    SETTLE = 0.01  # let the app see the pointer arrive before the button goes down
    HOLD = 0.008
    BETWEEN_CLICKS = 0.04
    STEPS, PER_STEP, PICK_UP = 20, 0.015, 0.12  # of a drag
    ALONE, AWAKE = 2.0, 0.04  # seconds after which someone may have used the real keyboard, and that an app needs to turn to ours
    AFTER_PASTE = 0.05  # apps fetch pasted text asynchronously: a following Enter must not overtake it

    def __init__(self) -> None:
        from evdev import UInput, ecodes as e
        self.e = e
        keys = [getattr(e, "KEY_" + n) for n in set(KEYS.values())]
        self.ui = UInput({e.EV_KEY: keys + [e.BTN_LEFT, e.BTN_RIGHT],
                          e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_HWHEEL]}, name=self.NAME)
        self.ready_at = time.monotonic() + self.ADOPT
        self.held: list[int] = []
        self.pressed_at = 0.0
        self.clipboard = Clipboard()

    def _wait_ready(self) -> None:
        time.sleep(max(0.0, self.ready_at - time.monotonic()))

    def _set(self, code: int, down: bool) -> None:
        self.ui.write(self.e.EV_KEY, code, int(down))
        self.ui.syn()
        if down:
            self.held.append(code)
        elif code in self.held:
            self.held.remove(code)

    def _tap(self, codes: list[int]) -> None:
        self._wait_ready()
        self.down_at = time.monotonic()
        try:
            for c in codes:
                self._set(c, True)
            time.sleep(self.HOLD)
        finally:
            self.release()

    def release(self) -> None:
        for c in self.held[::-1]:
            self._set(c, False)

    def click(self, x: int, y: int, button: Button = "left", count: int = 1, held: str = "") -> None:
        """held: keys that are down meanwhile, such as ctrl+shift."""
        self._wait_ready()
        if held:
            self._wake()
        hypr.move_cursor(x, y)
        time.sleep(self.SETTLE)
        for i in range(count):
            if i:
                time.sleep(self.BETWEEN_CLICKS)
            self._tap([*(getattr(self.e, k) for k in (key_names(held) if held else [])), self.e.BTN_LEFT if button == "left" else self.e.BTN_RIGHT])
        if held:
            self.pressed_at = time.monotonic()

    def point(self, x: int, y: int) -> None:
        """Only move there. Some controls show up when the pointer comes near."""
        hypr.move_cursor(x, y)

    def scroll(self, direction: str, amount: int = 3) -> None:
        self._wait_ready()
        for _ in range(max(1, min(amount, 20))):
            self.ui.write(self.e.EV_REL, self.e.REL_HWHEEL if direction in {"left", "right"} else self.e.REL_WHEEL,
                          1 if direction in {"up", "right"} else -1)
            self.ui.syn()
            time.sleep(0.005)

    def pointer(self) -> tuple[int, int] | None:
        return hypr.cursor()

    def drag(self, start: tuple[int, int], end: tuple[int, int]) -> None:
        """Slowly and in steps: apps start a drag only after some way, and look for a target on every move."""
        self._wait_ready()
        hypr.move_cursor(*start)
        time.sleep(self.SETTLE)
        try:
            self._set(self.e.BTN_LEFT, True)
            time.sleep(self.PICK_UP)
            for i in range(1, self.STEPS + 1):
                hypr.move_cursor(*(round(a + (b - a) * i / self.STEPS) for a, b in zip(start, end)))
                time.sleep(self.PER_STEP)
            time.sleep(self.PICK_UP)
        finally:
            self.release()

    def copied(self) -> str | None:
        self.clipboard.settled()  # shortly after typing it still holds our own text
        return self.clipboard.text()

    def copy(self, text: str) -> None:
        self.clipboard.put(text)

    def key(self, combo: str) -> None:
        if combo.lower().replace("shift+", "") in {"ctrl+c", "ctrl+x", "ctrl+v"}:
            self.clipboard.settled()
        for one in combo.split():  # tmux takes a prefix and then a key
            self._press_keys(one)

    def _wake(self) -> None:
        if time.monotonic() - self.pressed_at > self.ALONE:
            # When another keyboard takes over, the app is told its layout, and of the first two keys the second is lost:
            # ctrl+a selected nothing, and the text was added instead of replacing what was there. Shift alone does nothing.
            self._tap([self.e.KEY_LEFTSHIFT])
            time.sleep(self.AWAKE)

    def _press_keys(self, combo: str) -> None:
        codes = [getattr(self.e, n) for n in key_names(combo)]
        self._wake()
        self._tap(codes)
        self.pressed_at = time.monotonic()

    def type(self, text: str, terminal: bool = False) -> None:
        # Paste, so Devanagari, Kannada, Tamil etc. work under any keyboard layout.
        try:
            self.clipboard.lend(text)
            self._press_keys("ctrl+shift+v" if terminal else "ctrl+v")
            time.sleep(self.AFTER_PASTE)
        finally:
            self.clipboard.give_back_soon()

    def press_all(self, combos: list[str]) -> None:
        """For a page that listens to keys and ignores a paste, as games and web terminals do."""
        if not us_keyboard():
            raise RuntimeError("this page takes only key presses, which need a US keyboard layout")
        for combo in combos:
            self.key(combo)
            time.sleep(self.HOLD)

    def to_file_name(self) -> None:
        """Let a file dialog take a path. In GTK a slash opens the field for it, elsewhere the field has the keyboard already."""
        self.key("/" if us_keyboard() else "ctrl+l")

    def focus(self, address: str) -> None:
        hypr.focus(address)

    def open(self, app: str, new: bool = False) -> apps.Opened:
        """Go to the app's window, or start it if it has none. Waits until it is in front."""
        return apps.open_app(app, new)

    def web(self, text: str) -> web.Page:
        """Open an address, or search for words, in a new tab of the user's browser."""
        return web.go(text)

    def switch_tab(self, tab: web.Tab) -> None:
        web.switch(tab)

    def close_tab(self, tab: web.Tab) -> None:
        web.close(tab, lambda: self.key("ctrl+w"))

    def run(self, command: str, terminal: str, directory: Path | None = None, beside: Callable[[list[str], Path], None] | None = None) -> None:
        """Run it in a new terminal window that stays open, so the user sees what happened. `beside` starts it in the terminal in front instead."""
        directory = directory if directory and directory.is_dir() else Path.home()
        shell = os.environ.get("SHELL", "/bin/sh")
        # The command is never pasted into another command line. Unlike "$1", variables are written the same way in fish.
        # `env` sets them, as the environment of a terminal that is already running is not ours.
        after = 'eval "$HYPERDIVE_RUN"; exec env -u HYPERDIVE_RUN -u HYPERDIVE_SHELL "$HYPERDIVE_SHELL" -i'
        program = ["env", "-C", str(directory), f"HYPERDIVE_RUN={command}", f"HYPERDIVE_SHELL={shell}", shell, "-ic", after]
        if beside:
            beside(program, directory)
        else:
            self._start(apps.in_terminal(program, terminal))

    def _start(self, args: list[str], **extra: str) -> None:
        subprocess.Popen(args, env=without_keys(os.environ) | extra, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, cwd=os.path.expanduser("~"))

    def media(self, action: str) -> str:
        """Control the player itself, without its window. Returns what the player then reported."""
        return media.control(media.parse(action))

    def activate(self, element: screen.Element) -> bool:
        """The app's own action for this control. False if it has none, so the pointer is needed."""
        return screen.activate(element)

    def set_value(self, element: screen.Element, value: float) -> bool:
        return screen.set_value(element, value)

    def scroll_to(self, element: screen.Element) -> bool:
        return screen.scroll_to(element)

    def keyboard_to(self, element: screen.Element) -> bool:
        return screen.focus(element)

    def scroll_to_text(self, text: str) -> bool:
        return screen.locate(text, bring=True) is not None

    def workspace(self, target: str) -> None:
        hypr.go_to(target)

    def arrange(self, verb: str, address: str, where: str = "") -> None:
        match verb:
            case "move": hypr.send_to(address, where)
            case "place": hypr.shift(address, where)
            case "float": hypr.toggle_floating(address)
            case "fullscreen": hypr.toggle_fullscreen(address)
            case "close": hypr.close(address)
            case _: raise ValueError(f"unknown window action {verb}")

    def close(self) -> None:
        self.release()
        self.clipboard.close()
        self.ui.close()
