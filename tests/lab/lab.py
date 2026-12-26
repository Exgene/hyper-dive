"""Helpers for scripts started by lab.sh. Import this BEFORE hyperdive.hands."""
import asyncio, subprocess, sys, time, fcntl, os
from dataclasses import dataclass, field
from gi.repository import Gio, GLib
assert os.environ.get("ISO") and os.environ["XDG_RUNTIME_DIR"].startswith("/tmp/hd."), "only runs inside lab.sh"
_bus = Gio.bus_get_sync(Gio.BusType.SESSION)
def _call(p, i, m, a=None): return _bus.call_sync("org.gnome.Mutter.RemoteDesktop", p, i, m, a, None, 0, 3000, None).unpack()
_path = _call("/org/gnome/Mutter/RemoteDesktop", "org.gnome.Mutter.RemoteDesktop", "CreateSession")[0]
_I = "org.gnome.Mutter.RemoteDesktop.Session"; _call(_path, _I, "Start")
class _FakeUInput:  # input goes to the private desktop only
    def __init__(s, *a, **k): pass
    def write(s, t, c, v):
        if t == 2: _call(_path, _I, "NotifyPointerAxisDiscrete", GLib.Variant("(ui)", (1, v) if c == 6 else (0, -v)))
        elif c in (0x110, 0x111): _call(_path, _I, "NotifyPointerButton", GLib.Variant("(ib)", (c, bool(v))))
        else: _call(_path, _I, "NotifyKeyboardKeycode", GLib.Variant("(ub)", (c, bool(v))))
    def syn(s): pass
    def close(s): pass
import evdev; evdev.UInput = _FakeUInput
from hyperdive import hypr
from hyperdive.hands import RealHands
from hyperdive.screen import observe
for d in ((5., 5.), (-3000., -3000.), (400., 300.), (9., 9.)):
    _call(_path, _I, "NotifyPointerMotionRelative", GLib.Variant("(dd)", d)); time.sleep(.1)

def ready(seconds=30):
    """Wait for the app and its page, close stray dialogs, focus it. Returns the window."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for w in hypr.windows():
            if w.title in ("Restart Required", "Update Available") or w.app == "hyprland-dialog":
                try: hypr.close(w.address)
                except RuntimeError: pass  # not closeable yet, the next round will do it
        w = next((w for w in hypr.windows() if "youtube_music" in w.app and w.title.startswith(("YouTube Music",)) or w.app.endswith("youtube_music")), None)
        if w:
            if not w.active: hypr.focus(w.address); time.sleep(.3)
            if not os.environ.get("ACC", "1") or len(observe().elements) > 20: time.sleep(1); return w
        time.sleep(.5)
    raise SystemExit("app never became ready")

@dataclass
class Player:
    """What the player really did, read independently of the agent."""
    status: str = ""; title: str = ""; artist: str = ""; position: float = 0; length: float = 0; volume: float = 0
def player():
    r = subprocess.run(["playerctl", "metadata", "-f", "{{status}}\t{{title}}\t{{artist}}\t{{position}}\t{{mpris:length}}\t{{volume}}"], capture_output=True, text=True).stdout.rstrip("\n").split("\t")
    if len(r) < 6: return Player()
    n = lambda s: float(s or 0)
    return Player(r[0], r[1], r[2], n(r[3]) / 1e6, n(r[4]) / 1e6, n(r[5]))

@dataclass
class Run:
    goal: str; result: str = ""; actions: list = field(default_factory=list); asked: list = field(default_factory=list); seconds: float = 0
    history: list[str] = field(default_factory=list)  # what the agent saw of its own actions
_ai = None
async def do(goal, steps=12, seconds=60, approve=True, earlier=()):
    """The real agent, real models, real clicks. One goal at a time across ALL agents (rate limit)."""
    global _ai
    from hyperdive.agent import Agent, Eyes, Talk
    from hyperdive.providers import load_providers
    _ai = _ai or load_providers(); run = Run(goal); t0 = time.monotonic()
    async def yes(label, why): run.asked.append(f"{label} ({why})"); return approve
    async def reply(q): run.actions.append("ASK " + q); return "you decide"
    def emit(k, x):
        if k not in ("time", "target"): run.actions.append(f"{k} {x}")
    with open(os.environ["LAB"] + "/model.lock", "w") as lock:
        await asyncio.to_thread(fcntl.flock, lock, fcntl.LOCK_EX); t0 = time.monotonic()
        a = Agent(_ai.planner, _ai.judge, hands(), emit, yes, reply, max_steps=steps, talk=Talk("English", tuple(earlier)), eyes=Eyes(_ai.vision, **({"aim": _ai.vision} if "aim" in Eyes.__dataclass_fields__ else {})) if _ai.vision else None)
        try: run.result = await asyncio.wait_for(a.run(goal), seconds)
        except Exception as e: run.result = f"CRASH {type(e).__name__}: {e}"[:300]
    run.seconds, run.history = round(time.monotonic() - t0, 1), list(a.history); return run
_hands = None
def hands():
    global _hands; _hands = _hands or RealHands(); return _hands
def shot(name): subprocess.run(["grim", os.environ["LAB"] + f"/{name}.png"])
