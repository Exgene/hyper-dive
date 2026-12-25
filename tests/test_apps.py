import struct
import subprocess
import zlib
from pathlib import Path

import pytest

from hyperdive import apps
from hyperdive.apps import App, find, start_command, window_of
from hyperdive.hypr import Client

CHROME = "/opt/google/chrome/google-chrome"
HELIUM = App("helium", "Helium", ("/apps/helium.AppImage",), links=True)
MUSIC = App("youtube-music", "YouTube Music", ("/opt/YouTube Music/youtube-music",), "com.github.th_ch.youtube_music")
INSTALLED = [
    App("com.google.Chrome", "Google Chrome", (CHROME,), "google-chrome", "Web Browser", True),
    App("chrome-hnpf-Default", "WhatsApp Web", (CHROME, "--app-id=hnpf"), "crx_hnpf"),
    App("com.microsoft.VSCode", "Visual Studio Code", ("/usr/share/code/code",), "com.microsoft.VSCode", "Text Editor"),
    App("google-chrome", "Google Chrome", (CHROME,), "google-chrome", "Web Browser", True),
    HELIUM,
    App("libreoffice-calc", "LibreOffice Calc", ("libreoffice", "--calc"), "libreoffice-calc", "Spreadsheet"),
    App("libreoffice-writer", "LibreOffice Writer", ("libreoffice", "--writer"), "libreoffice-writer", "Word Processor"),
    App("org.fedoraproject.MediaWriter", "Fedora Media Writer", ("mediawriter",)),
    App("org.gnome.Nautilus", "Files", ("nautilus", "--new-window")),
    MUSIC,
    App("zen", "Zen Browser", ("/zen/zen",)),
]


def client(address, app, title="", pid=0, active=False, workspace="1", first=""):
    return Client(address, app, title, pid, 0, 0, 100, 100, active, workspace, first_app=first)


@pytest.fixture(autouse=True)
def menu(monkeypatch):
    monkeypatch.setattr(apps, "installed", lambda hidden=False: INSTALLED)
    monkeypatch.setattr(apps, "default_for", lambda kind: HELIUM if "https" in kind else None)


@pytest.mark.parametrize("name, id", [
    ("helium", "helium"), ("Helium browser", "helium"), ("hellium", "helium"), ("helium.desktop", "helium"),
    ("browser", "helium"), ("my default browser", "helium"), ("zen", "zen"),
    ("youtube music", "youtube-music"), ("You Tube Music", "youtube-music"), ("the YouTube Music app", "youtube-music"),
    ("chrome", "com.google.Chrome"), ("google-chrome", "google-chrome"), ("vs code", "com.microsoft.VSCode"),
    ("files", "org.gnome.Nautilus"), ("calc", "libreoffice-calc"), ("spreadsheet", "libreoffice-calc"),
])
def test_finds_the_app(name, id):
    assert find(name).id == id


@pytest.mark.parametrize("name", ["youtube", "google", "whatsapp", "libreoffice", "writer", "spotify", "", "the", "!!"])
def test_does_not_guess(name):
    assert find(name) is None


def test_an_unclear_name_says_what_is_close():
    with pytest.raises(RuntimeError, match=r"similar: .*youtube-music \(YouTube Music\)"):
        apps.open_app("youtube")


def test_most_recent_window_wins():
    windows = [client("0x3", "kitty"), client("0x2", "helium"), client("0x1", "helium")]
    assert window_of(HELIUM, windows).address == "0x2"
    assert window_of("helium browser", windows).address == "0x2"
    assert window_of(MUSIC, windows) is None


def test_window_is_known_by_the_class_it_started_with():
    assert window_of(MUSIC, [client("0x1", "renamed", first="com.github.th_ch.youtube_music")])


@pytest.fixture
def running(monkeypatch, tmp_path):
    """Every window belongs to this program, and names say nothing."""
    def use(app, program):
        monkeypatch.setattr(App, "program", property(lambda a: Path(a.command[0])))
        monkeypatch.setattr(apps, "_runs", lambda p, pid: str(p) == program)
        return app
    return use


def test_window_with_a_strange_name_is_known_by_its_program(running):
    app = running(HELIUM, "/apps/helium.AppImage")
    assert window_of(app, [client("0x1", "chromium-browser")])
    assert not window_of(MUSIC, [client("0x1", "chromium-browser")])


def test_a_shared_program_proves_nothing(running):
    running(HELIUM, CHROME)
    whatsapp = INSTALLED[1]
    assert not window_of(whatsapp, [client("0x1", "google-chrome")])
    assert not window_of(whatsapp, [client("0x1", "strange")])


class Desktop:
    """A compositor in which a started program gives a window, or does not."""

    def __init__(self, windows, new=None, code=None):
        self.list, self.new, self.returncode, self.started = windows, new, code, []

    def windows(self):
        if self.started and self.new:
            self.list, self.new = [*self.list, self.new], None
        return self.list

    def focus(self, address):
        self.list = [client(w.address, w.app, w.title, active=w.address == address, workspace=w.workspace) for w in self.list]

    def start(self, command):
        self.started.append(command)
        return self

    def poll(self):
        return self.returncode


@pytest.fixture
def desktop(monkeypatch):
    def use(*args, **kw):
        d = Desktop(*args, **kw)
        monkeypatch.setattr(apps.hypr, "windows", d.windows)
        monkeypatch.setattr(apps.hypr, "focus", d.focus)
        monkeypatch.setattr(apps, "start", d.start)
        for name, value in (("START_SECONDS", .3), ("RAISE_SECONDS", .15), ("STRANGER_SECONDS", .1)):
            monkeypatch.setattr(apps, name, value)
        return d
    return use


def test_switches_instead_of_starting_again(desktop):
    d = desktop([client("0x1", "kitty", active=True), client("0x2", MUSIC.window_class, workspace="10")])
    opened = apps.open_app("youtube music")
    assert (opened.window.address, opened.window.workspace, opened.window.active, opened.already_open) == ("0x2", "10", True, True)
    assert not d.started


def test_starts_what_is_not_open(desktop):
    d = desktop([client("0x1", "kitty", active=True)], new=client("0x2", "helium"))
    opened = apps.open_app("helium")
    assert opened.window.address == "0x2" and opened.window.active and not opened.already_open and len(d.started) == 1


def test_new_asks_for_another_window(desktop):
    d = desktop([client("0x1", "helium", active=True)], new=client("0x2", "helium"))
    assert apps.open_app("helium", new=True).window.address == "0x2" and d.started


def test_an_app_with_one_window_only_gives_that(desktop):
    desktop([client("0x1", MUSIC.window_class)])
    opened = apps.open_app("youtube music", new=True)
    assert opened.already_open and opened.window.active


def test_a_new_window_with_an_unknown_name_counts_once_it_is_in_front(desktop):
    desktop([], new=client("0x2", "surprise", active=True))
    assert apps.open_app("zen").window.address == "0x2"


@pytest.mark.parametrize("code, why", [(1, "ended with code 1"), (None, "no window appeared")])
def test_says_why_it_did_not_open(desktop, code, why):
    desktop([], code=code)
    with pytest.raises(RuntimeError, match=why):
        apps.open_app("zen")


def test_says_when_focus_was_refused(desktop, monkeypatch):
    desktop([client("0x2", "helium")])
    monkeypatch.setattr(apps.hypr, "focus", lambda address: None)
    monkeypatch.setattr(apps, "bring_to_front", lambda w, seconds=.05, real=apps.bring_to_front: real(w, seconds))
    with pytest.raises(RuntimeError, match="did not come to the front"):
        apps.open_app("helium")


# --- Starting

def image(path, names, packing=1, pack=zlib.compress):
    """The parts of an AppImage that are read: program header, file system header, list of names."""
    block = pack(names)
    head = bytearray(64)
    head[:4], head[8:11] = b"\x7fELF", b"AI\x02"
    struct.pack_into("<Q", head, 40, 64)
    fs = bytearray(96)
    fs[:4] = b"hsqs"
    struct.pack_into("<H", fs, 20, packing)
    struct.pack_into("<QQ", fs, 72, 96, 96 + 2 + len(block))
    path.write_bytes(bytes(head + fs) + struct.pack("<H", len(block)) + block)
    return path


def test_recognises_packed_chromium_without_unpacking(tmp_path):
    assert apps.is_chromium(image(tmp_path / "a", b"..locales v8_context_snapshot.bin resources"))
    assert not apps.is_chromium(image(tmp_path / "b", b"usr lib krita"))
    assert not apps.is_chromium(image(tmp_path / "c", b"v8_context_snapshot.bin", packing=5))  # a format we cannot read


def test_other_files_are_not_chromium(tmp_path):
    for name, content in (("empty", b""), ("script", b"#!/bin/sh\n"), ("elf", b"\x7fELF" + bytes(100)), ("cut", b"\x7fELF" + bytes(4) + b"AI\x02")):
        (tmp_path / name).write_bytes(content)
        assert not apps.is_chromium(tmp_path / name)
    assert not apps.is_chromium(tmp_path / "missing")


def test_chromium_apps_are_started_readable(monkeypatch):
    monkeypatch.setattr(App, "program", property(lambda a: Path(a.command[0])))
    monkeypatch.setattr(apps, "is_chromium", lambda p: "helium" in str(p))
    assert start_command(HELIUM) == ["/apps/helium.AppImage", "--force-renderer-accessibility"]
    assert start_command(HELIUM, ("https://a.in/",))[-1] == "https://a.in/"
    assert start_command(MUSIC) == ["gtk-launch", "youtube-music"]


def test_one_more_window_uses_the_apps_own_command():
    app = App("x", "X", ("x",), new_window=("x", "--new"))
    assert start_command(app, another=True) == ["x", "--new"]
    assert start_command(app) == ["gtk-launch", "x"]


def test_started_programs_get_no_keys(monkeypatch):
    seen = {}
    monkeypatch.setenv("SARVAM_API_KEY", "secret")
    monkeypatch.setattr(subprocess, "Popen", lambda command, env, **kw: seen.update(env))
    apps.start(["true"])
    assert "SARVAM_API_KEY" not in seen and seen["ACCESSIBILITY_ENABLED"] == "1"


def test_program_skips_settings_before_it():
    assert App("x", "X", ("env", "A=1", "sh", "-c")).program == App("x", "X", ("sh",)).program != None  # noqa: E711
    assert App("x", "X", ("no-such-program",)).program is None and App("x", "X").program is None
