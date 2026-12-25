import subprocess
from types import SimpleNamespace

import pytest

from hyperdive import hands, hypr
from hyperdive.hands import Clip, Clipboard, DryHands, RealHands, best_kind, key_names


class Shell:
    """Stands in for wl-copy and wl-paste, so no test touches the real clipboard."""

    def __init__(self, held=None, extra=(), broken=False):
        self.held, self.extra, self.broken, self.writes = held, list(extra), broken, []

    def run(self, args, input=None, **kw):
        out, code, err = b"", 0, b""
        if args[0] == "wl-copy":
            self.held = None if "--clear" in args else Clip(args[-1], input, "--sensitive" in args)
            self.writes.append(self.held)
        elif self.broken:
            code, err = 1, b"compositor is missing a protocol"
        elif self.held is None:
            code, err = 1, b"Nothing is copied\n"
        elif "--list-types" in args:
            out = "\n".join([self.held.kind, *self.extra]).encode()
        else:
            out = self.held.data
        if code and kw.get("check"):
            raise subprocess.CalledProcessError(code, args)
        return subprocess.CompletedProcess(args, code, out, err)


@pytest.fixture
def shell(monkeypatch):
    def use(*args, **kw):
        s = Shell(*args, **kw)
        monkeypatch.setattr(hands.subprocess, "run", s.run)
        monkeypatch.setattr(Clipboard, "RESTORE_AFTER", 0.02)
        return s
    return use


PICTURE = Clip("image/png", b"\x89PNG")


@pytest.mark.parametrize("held", [PICTURE, Clip("text/plain", "मेरा".encode()), Clip("text/uri-list", b"file:///a"), None])
def test_clipboard_comes_back(shell, held):
    s, c = shell(held), Clipboard()
    c.lend("hello")
    assert s.held.data == b"hello"
    c.give_back_soon()
    c.close()
    assert s.held == held


def test_quick_pastes_keep_the_first_content(shell):
    s, c = shell(PICTURE), Clipboard()
    for text in ("one", "two", "three"):
        c.lend(text)
        c.give_back_soon()
    c.close()
    assert s.held == PICTURE and [w.data for w in s.writes] == [b"one", b"two", b"three", PICTURE.data]


def test_unreadable_clipboard_is_left_alone(shell):
    s = shell(PICTURE, broken=True)
    with pytest.raises(RuntimeError, match="nothing was typed"):
        Clipboard().lend("hello")
    assert s.held == PICTURE and not s.writes


def test_copied_password_stays_marked(shell):
    s, c = shell(Clip("text/plain", b"x"), extra=["x-kde-passwordManagerHint"]), Clipboard()
    c.lend("hello")
    c.give_back_soon()
    c.close()
    assert s.held.sensitive


@pytest.mark.parametrize("kinds,best", [
    (["TARGETS", "text/html", "text/plain"], "text/plain"), (["text/html", "image/png"], "image/png"),
    (["text/plain", "text/uri-list"], "text/uri-list"), (["image/bmp"], "image/bmp"),
    (["application/x-thing"], "application/x-thing"), (["UTF8_STRING"], None), ([], None)])
def test_best_kind(kinds, best):
    assert best_kind(kinds) == best


def test_keys():
    assert key_names("Ctrl+L") == ["KEY_LEFTCTRL", "KEY_L"]
    with pytest.raises(ValueError):
        DryHands().key("ctrl+banana")


@pytest.fixture
def real(monkeypatch, shell):
    """RealHands without a kernel device."""
    e = pytest.importorskip("evdev").ecodes
    shell(PICTURE)
    h = object.__new__(RealHands)
    h.e, h.log, h.held, h.ready_at, h.clipboard = e, [], [], 0.0, Clipboard()
    h.ui = SimpleNamespace(write=lambda kind, code, value: h.log.append((code, value)), syn=lambda: None,
                           close=lambda: None)
    monkeypatch.setattr(hypr, "move_cursor", lambda x, y: h.log.append((x, y)))
    return h


def test_click_moves_first_and_releases(real):
    b = real.e.BTN_LEFT
    real.click(3, 4, count=2)
    assert real.log == [(3, 4), (b, 1), (b, 0), (b, 1), (b, 0)] and not real.held


def test_type_pastes_and_returns_the_clipboard(real):
    real.type("नमस्ते", terminal=True)
    real.close()
    pressed = [code for code, value in real.log if value]
    assert pressed == [real.e.KEY_LEFTCTRL, real.e.KEY_LEFTSHIFT, real.e.KEY_V] and not real.held
    assert real.clipboard._read() == PICTURE


def test_started_programs_never_see_a_key(monkeypatch):
    from hyperdive import hands
    seen = []
    monkeypatch.setattr(hands.subprocess, "Popen", lambda args, **kw: seen.append((args, kw["env"])))
    monkeypatch.setenv("SARVAM_API_KEY", "secret")
    monkeypatch.setenv("SHELL", "/bin/zsh")
    real = hands.RealHands.__new__(hands.RealHands)
    real.open("code")
    real.run('echo "a b"; rm x', "ghostty")
    assert seen[1][0][-1] == 'echo "a b"; rm x' and seen[1][0][:2] == ["ghostty", "-e"]
    assert all("SARVAM_API_KEY" not in env for _, env in seen)
