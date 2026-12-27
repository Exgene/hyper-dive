"""Shared pieces for the browser_*.py checks: a real browser with an empty profile, inside lab.sh only.

What really happened is read from the browser's own debugging port and from pages that report to a
local server, never from the accessibility tree that the agent itself uses.
BROWSER=chrome tests another browser than Helium. TABS=side puts the tabs in a column, TABS=icons in a column of icons only.
"""
from __future__ import annotations

import itertools
import json
import os
import socket
import subprocess
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

import general_kit as kit
from general_kit import ISO, STARTS, Site
from hyperdive import hypr
from hyperdive.config import without_keys
from pydantic import BaseModel, TypeAdapter

kit.RESULTS = Path(os.environ["LAB"]) / "browser" / f"{os.environ.get('TAG', 'latest')}.jsonl"
PROGRAM = {"helium": os.environ.get("HELIUM", "helium"), "chrome": "/usr/bin/google-chrome-stable"}
NAME = os.environ.get("BROWSER", "helium")
CLASS = {"helium": "helium", "chrome": "google-chrome"}[NAME]
ENTRY = {"helium": "helium", "chrome": "google-chrome"}[NAME]  # as each is really installed


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = _free_port()
PROGRAM_ARGS = [f"--remote-debugging-port={PORT}", "--no-first-run", "--no-default-browser-check", "--password-store=basic",
                "--disable-sync"]
profiles = itertools.count(1)
ARGS: list[str] = []


def install() -> None:
    """Desktop entries as on the user's computer: this browser declares web links but takes no %u.
    A new empty profile each time, so that no check sees the tabs or history of another."""
    ARGS[:] = [PROGRAM[NAME], f"--user-data-dir={ISO}/profile-{next(profiles)}", *PROGRAM_ARGS]
    if NAME == "helium" and (tabs_at := os.environ.get("TABS", "")):
        settings = Path(ARGS[1].partition("=")[2]) / "Default" / "Preferences"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"helium": {"browser": {"layout": 2, "vertical_collapsed": tabs_at == "icons"}, "completed_onboarding": True}}))
    entries = Path(os.environ["XDG_DATA_HOME"]) / "applications"
    entries.mkdir(parents=True, exist_ok=True)
    (entries / f"{ENTRY}.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nVersion=1.0\nName={NAME.title()}\nExec={' '.join(ARGS)}\nTerminal=false\n"
        "Categories=Utility;\nMimeType=x-scheme-handler/https;x-scheme-handler/http;text/html;\n")
    (Path(os.environ["XDG_CONFIG_HOME"]) / "mimeapps.list").write_text(
        f"[Default Applications]\nx-scheme-handler/http={ENTRY}.desktop\nx-scheme-handler/https={ENTRY}.desktop\n"
        f"text/html={ENTRY}.desktop\n")
    # The lab has no X server, which this app would otherwise look for.
    (entries / "youtube-music.desktop").write_text(
        '[Desktop Entry]\nType=Application\nName=YouTube Music\nExec="/opt/YouTube Music/youtube-music" --ozone-platform=wayland %U\n'
        "StartupWMClass=com.github.th_ch.youtube_music\nMimeType=x-scheme-handler/youtubemusic;\n")
    settings = Path(os.environ["XDG_CONFIG_HOME"]) / "YouTube Music"
    settings.mkdir(parents=True, exist_ok=True)
    (settings / "config.json").write_text('{"url":"https://music.youtube.com","options":{"appVisible":true,"autoUpdates":false,"startingPage":""},'
                                          '"__internal__":{"migrations":{"version":"3.11.0"}}}')
    for other in ("google-chrome", "com.google.Chrome"):  # one browser, so that nobody can pick the wrong one
        if other != ENTRY:
            (entries / f"{other}.desktop").write_text("[Desktop Entry]\nType=Application\nName=x\nExec=true\nHidden=true\n")


def portal() -> None:
    """File dialogs then come from the desktop portal, a process of its own, as on most desktops. Otherwise the browser makes them."""
    settings = Path(os.environ["XDG_CONFIG_HOME"]) / "xdg-desktop-portal"
    settings.mkdir(parents=True, exist_ok=True)
    (settings / "portals.conf").write_text("[preferred]\ndefault=gtk\n")
    for part in ("xdg-desktop-portal-gtk", "xdg-desktop-portal"):
        STARTS.append(subprocess.Popen([f"/usr/libexec/{part}"], env=without_keys(os.environ) | {"XDG_CURRENT_DESKTOP": "Hyprland"},
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True))
        time.sleep(1.2)


def browse(*urls: str, new_window: bool = False) -> None:
    log = open(ISO / "browser.log", "a")
    STARTS.append(subprocess.Popen([*ARGS, "--force-renderer-accessibility", *(["--new-window"] if new_window else []), *urls],
                                   env=without_keys(os.environ) | {"ACCESSIBILITY_ENABLED": "1"}, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, start_new_session=True))


class Tab(BaseModel):
    id: str
    type: str
    title: str
    url: str


def tabs() -> list[Tab]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=2) as answer:
            found = TypeAdapter(list[Tab]).validate_json(answer.read())
    except OSError:
        return []
    return [t for t in found if t.type == "page" and not t.url.startswith("devtools:")]


def browsers() -> list[hypr.Client]:
    return [w for w in hypr.windows() if CLASS in w.app.lower()]


def front() -> str:
    """App and title of the window in front; a browser's title is that of its selected tab."""
    return next((f"{w.app}: {w.title}" for w in hypr.windows() if w.active), "")


def until(check: Callable[[], object], seconds: float = 10) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.1)
    return bool(check())


def started(site: Site, *pages: str) -> None:
    """The browser with these pages, one tab each, the last one selected and readable."""
    browse(*(site.root + p for p in pages))
    if not until(lambda: len(tabs()) >= len(pages) and browsers(), 25):
        raise SystemExit(f"browser did not start: {tabs()}")
    kit.window(CLASS, controls=12)
    show(site.root + pages[-1])
    time.sleep(1)
    site.events.clear()  # what an earlier case did


def show(url: str) -> None:
    """Select the tab with this address."""
    tab = next(t for t in tabs() if t.url == url)
    urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/activate/{tab.id}", timeout=2).read()


def seen() -> str:
    where = [(w.app, w.title[:40], w.workspace, w.active) for w in hypr.windows()]
    return f"tabs {[(t.title[:40], t.url[:80]) for t in tabs()]} windows {where}"


def quit_all() -> None:
    kit.clear()
    if not until(lambda: not tabs(), 5):  # left running without a window, it would keep the port of the next one
        subprocess.run(["pkill", "-KILL", "-f", f"user-data-dir={ISO}/profile-"])
        until(lambda: not tabs(), 5)
    install()


install()
