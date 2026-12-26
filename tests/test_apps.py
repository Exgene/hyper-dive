"""Which apps are the user's own, from real settings files, in a program that sees only the apps made here."""
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

ASK = """
import sys
from hyperdive import apps
for name in sys.stdin:
    app = apps.find(name.strip())
    print(*(apps.start_command(app) if app and app.in_terminal else [app and app.id]), flush=True)
"""
APPS = {  # categories, types, and whether it runs in a terminal
    "kitty": ("System;TerminalEmulator", "", False), "foot": ("System;TerminalEmulator", "", False), "alacritty": ("System;TerminalEmulator", "", False),
    "firefox": ("Network;WebBrowser", "x-scheme-handler/https;x-scheme-handler/mailto;text/html", False),
    "chromium": ("Network;WebBrowser", "x-scheme-handler/https", False), "thunar": ("System;FileManager", "inode/directory", False),
    "org.gnome.Nautilus": ("GNOME;FileManager", "inode/directory", False), "yazi": ("System;FileManager", "inode/directory", True),
    "hx": ("Utility;TextEditor", "text/plain", True), "gedit": ("GNOME;TextEditor", "text/plain", False),
    "tunes": ("AudioVideo", "", False), "effects": ("AudioVideo;Audio", "", False), "totem": ("AudioVideo;Video;Player", "video/mp4;audio/mpeg", False),
}


@dataclass
class Desktop:
    home: Path
    asked: subprocess.Popen[str] | None = None

    def write(self, name: str, text: str) -> None:
        file = self.home / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def install(self, app: str) -> None:
        categories, types, in_terminal = APPS[app]
        self.write(f"bin/{app}", "#!/bin/sh\n")
        (self.home / "bin" / app).chmod(0o755)
        self.write(f"data/applications/{app}.desktop", f"[Desktop Entry]\nType=Application\nName={'Files' if 'Nautilus' in app else app}\nExec={app} %U\n"
                   f"Categories={categories};\nMimeType={types};\nTerminal={str(in_terminal).lower()}\n")

    def find(self, *names: str) -> list[str]:
        if not self.asked:
            env = {"HOME": self.home, "XDG_CONFIG_HOME": self.home / "config", "XDG_CONFIG_DIRS": self.home / "none", "XDG_DATA_HOME": self.home / "data",
                   "XDG_DATA_DIRS": self.home / "none", "PATH": self.home / "bin", "PYTHONPATH": Path(__file__).parents[1]}
            self.asked = subprocess.Popen([sys.executable, "-c", ASK], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          env={k: str(v) for k, v in env.items()})
        found = []
        for name in names:
            print(name, file=self.asked.stdin, flush=True)
            found.append(self.asked.stdout.readline().strip())
        return found


@pytest.fixture
def desktop(tmp_path):
    made = Desktop(tmp_path)
    for app in APPS:
        made.install(app)
    old = time.time() - 60  # apps that have just come are not remembered yet
    for path in (tmp_path / "data").rglob("*"):
        os.utime(path, (old, old))
    yield made
    if made.asked:
        made.asked.communicate(timeout=5)


def test_a_lua_config_in_pieces_and_a_change_while_we_run(desktop):
    desktop.write("config/hypr/hyprland.lua", 'require("keys")\nrequire("parts.login")\nhl.env("EDITOR", "hx")\n')
    desktop.write("config/hypr/keys.lua", '''local bin = os.getenv("HOME") .. "/bin"
local term = "missing"
-- hl.bind("SUPER + T", hl.dsp.exec_cmd("alacritty"))
hl.bind("SUPER + M", hl.dsp.exec_cmd(term))
hl.bind("SUPER + W", hl.dsp.exec_cmd("chromium --app=https://chat.example"))
hl.bind("SUPER + B", hl.dsp.exec_cmd("kitty -e top"))
hl.bind("SUPER + RETURN", hl.dsp.exec_cmd(bin .. "/foot"))
hl.bind("SUPER + E",
    hl.dsp.exec_cmd("uwsm app -- thunar"), { description = "files" })
''')
    desktop.write("config/hypr/parts/login.lua", '''hl.on("hyprland.start", function()
    hl.exec_cmd("effects --gapplication-service")
    hl.exec_cmd("sleep 1; kitty")
    hl.exec_cmd("cd " .. os.getenv("HOME") .. "/bin && LANG=C ./tunes --quiet", { workspace = "9" })
    hl.exec_cmd("firefox")
end)
''')
    desktop.write("config/mimeapps.list", "[Default Applications]\naudio/mpeg=totem.desktop\ninode/directory=org.gnome.Nautilus.desktop\n"
                  "text/plain=gedit.desktop\nx-scheme-handler/mailto=firefox.desktop\n")
    # A key comes before a program started at login, that before the desktop settings; a page made an app is no browser.
    asked = desktop.find("my terminal", "browser", "the file manager", "music player", "text editor")
    assert asked == ["foot", "firefox", "thunar", "tunes", "foot hx"]
    # The name of an app means that app, and a browser that is set for mail is no mail app.
    assert desktop.find("kitty", "org.gnome.Nautilus", "gedit", "mail") == ["kitty", "org.gnome.Nautilus", "gedit", "None"]
    desktop.write("config/hypr/keys.lua", 'hl.bind("SUPER + RETURN", hl.dsp.exec_cmd("alacritty"))\n')
    assert desktop.find("terminal", "file manager", "editor") == ["alacritty", "org.gnome.Nautilus", "alacritty -e hx"]
    desktop.write("config/hyper-dive/config.toml", 'terminal = "kitty"\n')
    assert desktop.find("terminal", "editor") == ["kitty", "kitty -e hx"]


def test_the_older_format(desktop):
    desktop.write("config/hypr/hyprland.conf", '''$mod = SUPER
$term = kitty
$terminal = foot  # a name that begins like another one
source = ~/config/hypr/more/*.conf
bindel = , XF86AudioRaiseVolume, exec, wpctl set-volume @DEFAULT_SINK@ 5%+
bind = $mod, Return, exec, [workspace 2 silent] $terminal
env = BROWSER,chromium
exec-once = missing & tunes
''')
    desktop.write("config/hypr/more/keys.conf", "bindd = $mod, E, Files, exec, uwsm-app -- $term -e yazi\n")
    assert desktop.find("terminal", "file manager", "browser", "music player") == ["foot", "foot yazi", "chromium", "tunes"]
    desktop.write("config/hypr/more/later.conf", "bind = $mod, E, exec, thunar\n")  # a file that was not there before
    assert desktop.find("file manager") == ["thunar"]


def test_without_hyprland_the_desktop_settings_count(desktop):
    desktop.write("config/xdg-terminals.list", "missing.desktop\nkitty.desktop\n")
    desktop.write("config/mimeapps.list", "[Default Applications]\nx-scheme-handler/https=chromium.desktop\ninode/directory=org.gnome.Nautilus.desktop\n")
    assert desktop.find("terminal", "browser", "files") == ["kitty", "chromium", "org.gnome.Nautilus"]
    (desktop.home / "bin" / "kitty").unlink()
    assert desktop.find("terminal") == ["alacritty"]
