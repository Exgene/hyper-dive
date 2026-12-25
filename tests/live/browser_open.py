"""apps.open_app on real programs, without any model. Run with lab.sh; NOAPP=1."""
from __future__ import annotations

import time
from pathlib import Path

from browser_kit import NAME, hypr, kit, os, quit_all, subprocess, until
from general_kit import STARTS
from hyperdive import apps

os.environ["XDG_SESSION_TYPE"] = "wayland"  # the lab has no X server for Electron to prefer


def check(what: str, name: str, already: bool, workspace: str, new: bool = False) -> None:
    before, began = len(hypr.windows()), time.monotonic()
    try:
        o = apps.open_app(name, new)
    except RuntimeError as e:
        print(f"FAIL {what}: {e}", flush=True)
        return
    took = time.monotonic() - began
    ok = o.already_open is already and o.window.workspace == workspace and hypr.active_address() == o.window.address
    ok = ok and len(hypr.windows()) == before + (not already)
    controls = 0
    if not already:
        until(lambda: len(kit.observe().elements) > 5, 6)
        controls = len(kit.observe().elements)
    print(f"{'PASS' if ok else 'FAIL'} {what} {took * 1000:.0f} ms: {o.window.app} on {o.window.workspace}, "
          f"already {o.already_open}, windows {before}->{len(hypr.windows())}, controls {controls}", flush=True)


def main() -> None:
    check("browser, not running", NAME, False, "1")
    hypr.go_to("4"); time.sleep(.3)
    check("browser, on another workspace", NAME + " browser", True, "1")
    hypr.go_to("4"); time.sleep(.3)
    check("browser, by kind", "my browser", True, "1")
    hypr.go_to("4"); time.sleep(.3)
    check("browser, one more window", NAME, False, "4", new=True)
    for name in ("calculator", "alacritty")  :  # apps started over D-Bus cannot start in the lab
        hypr.go_to("5"); time.sleep(.2)
        check(name + ", not running", name, False, "5")
        hypr.go_to("1"); time.sleep(.2)
        check(name + ", on another workspace", name, True, "5")
    hypr.go_to("6")
    check("terminal, one more window", "alacritty", False, "6", new=True)
    calc = apps.window_of("calculator", hypr.windows())
    hypr.send_to(calc.address, "special"); time.sleep(.3)
    check("calculator, in the scratchpad", "calculator", True, "special:special")
    hypr.go_to("1")
    if os.environ.get("MUSIC", "1"):
        settings = Path(os.environ["XDG_CONFIG_HOME"]) / "YouTube Music"
        settings.mkdir(parents=True, exist_ok=True)
        (settings / "config.json").write_text('{"url":"https://music.youtube.com","options":{"autoUpdates":false},"__internal__":{"migrations":{"version":"3.11.0"}}}')
        hypr.go_to("10")
        check("music app, not running", "youtube music", False, "10")
        hypr.go_to("3"); time.sleep(.3)
        check("music app, on workspace 10", "youtube-music", True, "10")
        hypr.go_to("3"); time.sleep(.3)
        check("music app allows one window only", "youtube music", True, "10", new=True)
    quit_all()
    for p in STARTS:
        p.poll() is None and p.terminate()
    subprocess.run(["pkill", "-f", os.environ["ISO"]])


main()
