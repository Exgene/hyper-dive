"""The live view of one window, judged by what pages report and by grim. No models are used.
T=80 bash tests/lab/lab.sh tests/live/watch_window.py right latency flash cover hidden resize
T=80 bash tests/lab/lab.sh tests/live/watch_window.py cost            (MODE=2560x1440 SCALE=1.333333: a scaled screen)
T=80 bash tests/lab/lab.sh tests/live/watch_window.py moving
ACC= FLAGS= T=80 bash tests/lab/lab.sh tests/live/watch_window.py app         (the music app, without accessibility)
"""
from __future__ import annotations

import os
import random
import statistics
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from general_kit import Site, chrome, clear, hands, hypr, main, observe, start, wake, window
from hyperdive import picture, watch
from hyperdive.hypr import Client
from hyperdive.watch import Box, Frame, Watcher, jpeg

if mode := os.environ.get("MODE"):
    subprocess.run(["hyprctl", "eval", f'hl.monitor({{output="WAYLAND-1",mode="{mode}",position="0x0",'
                    f'scale={os.environ.get("SCALE", "1")}}})'], capture_output=True)
    time.sleep(0.5)
    wake()

# A page that is still, moves, flashes or changes when told to, and reports when it did.
PAGE = """<body style="margin:0;background:#fff;overflow:hidden"><h1 style="margin:20px">Watch me</h1>
<p style="margin:20px">Some text that stays where it is, and a <button>Button</button></p><h1 id=n style="margin:20px">Caught 0</h1>
<div id=t onpointerdown="say('hit'); $('n').textContent = 'Caught ' + ++caught" style="position:absolute;left:300px;top:300px;width:90px;height:60px;background:#06c;color:#fff;
 font:20px sans-serif;line-height:60px;text-align:center">Catch</div>
<div id=all style="position:absolute;inset:0;background:repeating-linear-gradient(45deg,#fff,#aac 40px);display:none"></div>
<script>
const now = () => performance.timeOrigin + performance.now();
let step = null, turn = 0, caught = 0;
const loop = () => { if (step) { step(); requestAnimationFrame(loop); } };
const go = f => { const idle = !step; step = f; if (idle) loop(); };
document.addEventListener('pointerdown', e => { if (e.target.id != 't') say('miss'); });
hear.still = () => { step = null; $('all').style.display = 'none'; };
hear.small = () => { go(() => { $('t').style.left = 300 + (turn = (turn + 3) % 600) + 'px'; }); };
hear.fast = () => { go(() => { const a = performance.now() / 900; $('t').style.left = 800 + 500 * Math.cos(a) + 'px'; $('t').style.top = 450 + 250 * Math.sin(a) + 'px'; }); };
hear.smooth = () => { $('t').style.willChange = 'transform'; go(() => { const a = performance.now() / 1500; $('t').style.transform = `translate(${400 + 300 * Math.cos(a)}px,${150 + 150 * Math.sin(a)}px)`; }); };
hear.whole = () => { $('all').style.display = 'block'; go(() => { $('all').style.backgroundPosition = (turn = (turn + 5) % 900) + 'px 0'; }); };
hear.blink = () => { turn = !turn; $('t').style.background = turn ? '#c00' : '#06c'; say('blink', now()); };
hear.flash = () => { $('t').style.background = '#0a0'; setTimeout(() => { $('t').style.background = '#06c'; }, 100); };
</script>"""


@dataclass(frozen=True)
class Used:
    """Processor seconds so far, and memory now."""
    ours: float
    compositor: float
    memory: float  # MB, also what is shared with the compositor

    @classmethod
    def now(cls) -> Used:
        ours, compositor = time.process_time(), 0.0
        for process in Path("/proc").iterdir():
            try:
                if (process / "comm").read_text().strip().startswith("Hyprland") \
                        and os.environ["ISO"].encode() in (process / "environ").read_bytes():
                    fields = (process / "stat").read_text().rsplit(")", 1)[1].split()
                    compositor += (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
            except (OSError, ValueError):
                continue
        status = Path("/proc/self/status").read_text()
        return cls(ours, compositor, int(status.split("VmRSS:")[1].split()[0]) / 1024)


def page(name: str = "watch") -> tuple[Site, Client]:
    site = Site({"p": f"<title>{name}</title>" + PAGE})
    chrome(site.root + "p", profile=name, readable=False)
    window(name)
    time.sleep(3)
    return site, fresh(name)


def fresh(name: str) -> Client:
    return next(w for w in hypr.windows() if name.lower() in f"{w.app} {w.title}".lower())


def grim(client: Client) -> tuple[int, int, bytes]:
    raw = subprocess.run(["grim", "-T", client.capture_id, "-t", "ppm", "-"], capture_output=True, check=True, timeout=5).stdout
    _, size, _, pixels = raw.split(b"\n", 3)
    width, height = map(int, size.split())
    return width, height, pixels


def differs(frame: Frame, other: tuple[int, int, bytes]) -> float:
    """Share of the colours that are not the same as in grim's picture, by more than rounding."""
    width, height, pixels = other
    if (width, height) != (frame.width, frame.height):
        return 1.0
    ours = bytes(frame.pixels)
    pairs = [(ours[2 - c::4], pixels[c::3]) for c in range(3)]
    return sum(sum(abs(p - q) > 2 for p, q in zip(a[::7], b[::7])) for a, b in pairs) / (width * height * 3 / 7)


def colour(frame: Frame | None, x: int, y: int) -> tuple[int, int, int]:
    blue, green, red, _ = frame.row(x, y, 1) if frame else b"\0\0\0\0"
    return red, green, blue


def middle(values: list[float]) -> str:
    if not values:
        return "nothing"
    return f"median {statistics.median(values):.1f}, worst {max(values):.1f} (n={len(values)})"


def spot(frame: Frame) -> Box:
    """The target in the page, found by its colour: independent of what is being tested."""
    blue = bytes((0xcc, 0x66, 0x00))
    rows = [y for y in range(0, frame.height, 4) if frame.row(0, y, frame.width).count(blue) > 20]
    line = frame.row(0, rows[0], frame.width)
    lit = [x for x in range(frame.width) if line[x * 4:x * 4 + 3] == blue]
    return Box(lit[0], rows[0], lit[-1] - lit[0], rows[-1] - rows[0])


async def right() -> None:
    site, client = page()
    with Watcher(client) as eyes:
        began = time.monotonic()
        eyes.latest(2)
        print(f"first picture after {1000 * (time.monotonic() - began):.0f} ms; {eyes.problem or 'ok'}")
        for _ in range(5):
            site.order("small")
            time.sleep(0.5)
            site.order("still")
            time.sleep(0.4)
            print("against grim:", differs(eyes.latest(), grim(client)), "of the colours differ")
        frame, times = eyes.latest(), []
        for _ in range(10):
            t = time.monotonic()
            data = jpeg(frame)
            times.append(1000 * (time.monotonic() - t))
        single = picture.take(client) or b""
        print("jpeg", len(data), "bytes, ms:", middle(times), "| picture.take()", len(single), "bytes")
        if out := os.environ.get("KEEP_PICTURES"):
            Path(out, "ours.jpg").write_bytes(data)
            Path(out, "grim.jpg").write_bytes(single)
    clear()


async def cost() -> None:
    site, client = page()
    time.sleep(8)  # a new browser keeps drawing the same for a while
    print("window", client.width, client.height)
    for what in ("still", "small", "whole"):
        site.order(what)
        time.sleep(0.5)
        idle = Used.now()
        time.sleep(4)
        base = (Used.now().compositor - idle.compositor) / 4
        with Watcher(client) as eyes:
            eyes.latest(2)
            time.sleep(1)
            copied, dropped, before = eyes.copied, eyes.dropped, Used.now()
            time.sleep(6)
            after = Used.now()
            frame = eyes.latest()
            print(f"{what}: {frame.width}x{frame.height} {(eyes.copied - copied) / 6:.1f} fps, dropped {eyes.dropped - dropped}, "
                  f"ours {100 * (after.ours - before.ours) / 6:.1f}% of a core, compositor "
                  f"{100 * (after.compositor - before.compositor) / 6:.1f}% (without us {100 * base:.1f}%), "
                  f"memory {after.memory:.0f} MB (before {idle.memory:.0f})")
            del frame
    site.order("small")
    times = []
    for _ in range(10):
        t = time.monotonic()
        picture.take(client)
        times.append(1000 * (time.monotonic() - t))
    print("picture.take() ms:", middle(times))
    clear()


async def latency() -> None:
    """From the page changing its colour to the picture that shows it."""
    site, client = page()
    skew = time.time() - time.monotonic()
    waits, taken = [], []
    with Watcher(client) as eyes:
        box = spot(eyes.latest(2))
        for turn in range(100):
            red, count, end = turn % 2 == 0, site.got("blink"), time.monotonic() + 2
            for listener in site.listeners:
                listener.put("blink")
            while (colour(eyes.latest(), box.x + 5, box.y + 5)[0] > 100) != red and time.monotonic() < end:
                time.sleep(0.001)
            seen = time.monotonic()
            while site.got("blink") == count and time.monotonic() < end:
                time.sleep(0.001)
            waits.append(1000 * (seen + skew - float(site.last("blink")) / 1000))
            time.sleep(random.uniform(0.0, 0.3))  # also while the watcher rests between two pictures
    for _ in range(20):
        t = time.monotonic()
        picture.take(client)
        taken.append(1000 * (time.monotonic() - t))
        time.sleep(0.1)
    print("change to picture ready, ms:", middle(waits), "| which ones took over 50:", {i: round(w) for i, w in enumerate(waits) if w > 50}, "| picture.take() alone, ms:", middle(taken))
    clear()


async def flash() -> None:
    """Something green for 100 ms, that no look before or after can see."""
    site, client = page()
    caught, extra = 0, []
    with Watcher(client) as eyes:
        box = spot(eyes.latest(2))
        for _ in range(20):
            time.sleep(random.uniform(0.3, 0.6))
            since = time.monotonic()
            site.order("flash")
            time.sleep(0.4)
            seen = [colour(f, box.x + 5, box.y + 5) for f in eyes.key_frames(since)]
            caught += any(green > 120 and red < 50 for red, green, _ in seen)
            extra.append(float(len(seen)))
    print(f"flashes of 100 ms on a key frame: {caught} of 20; key frames offered: {middle(extra)}")
    clear()


async def cover() -> None:
    site, client = page()
    with Watcher(client) as eyes:
        eyes.latest(2)
        start("zenity", "--info", "--title=Lid", "--text=" + "I lie over it\n" * 12, "--width=900", GDK_BACKEND="wayland")
        lid = window("Lid")
        if not lid.floating:
            hypr.toggle_floating(lid.address)
        time.sleep(1)
        lid, here = fresh("Lid"), fresh("watch")
        print("lid", lid.x, lid.y, lid.width, lid.height, "over", here.x, here.y, here.width, here.height)
        site.order("fast")
        copied = eyes.copied
        time.sleep(2)
        print("covered:", (eyes.copied - copied) / 2, "fps while it moves underneath")
        site.order("still")
        time.sleep(0.5)
        print("against grim:", differs(eyes.latest(), grim(here)), "size", eyes.latest().width, eyes.latest().height)
        frame, copied = eyes.latest(), eyes.copied
        for step in range(5):  # only the lid moves: nothing of it may show
            hypr.shift(lid.address, ("left", "right")[step % 2])
            time.sleep(0.2)
        print("the lid shows in it:", eyes.latest() is not frame, "| copies while only the lid moved:", eyes.copied - copied)
    clear()


async def hidden() -> None:
    site, client = page()
    with Watcher(client) as eyes:
        eyes.latest(2)
        hypr.go_to("5")
        time.sleep(0.5)
        copied = eyes.copied
        time.sleep(1)
        print("on another workspace: copies", eyes.copied - copied, eyes.problem or "ok", "| has a picture:", bool(eyes.latest()))
        with Watcher(client) as late:
            t = time.monotonic()
            print("started while hidden: picture", bool(late.latest(1)), f"after {1000 * (time.monotonic() - t):.0f} ms", late.problem or "ok")
        hypr.go_to("1")
        site.order("small")
        time.sleep(1)
        print("back again: copies", eyes.copied - copied, eyes.problem or "ok")
    clear()


async def resize() -> None:
    site, client = page()
    eyes = Watcher(client).__enter__()
    first = eyes.latest(2)
    hypr.toggle_floating(client.address)
    time.sleep(1.5)
    now, frame = fresh("watch"), eyes.latest()
    print("was", first.width, first.height, "| window now", now.width, now.height, "| picture now",
          frame and (frame.width, frame.height), eyes.problem or "ok")
    if frame:
        print("against grim:", differs(frame, grim(now)))
    hypr.close(client.address)
    time.sleep(1.5)
    print("closed window:", eyes.latest(), "|", eyes.problem, "| thread alive", eyes._thread.is_alive())
    eyes.close()
    eyes.close()
    site, client = page("second")
    eyes = Watcher(client).__enter__()
    eyes.latest(2)
    site.order("small")
    t = time.monotonic()
    eyes.close()
    eyes._thread.join(2)
    print(f"stopped {1000 * (time.monotonic() - t):.1f} ms after close(); alive", eyes._thread.is_alive())
    watch.UNUSED = 1.0
    for what in ("still", "small"):
        site.order(what)
        with Watcher(client) as forgotten:
            forgotten.latest(2)
            forgotten._thread.join(3)
            print(f"nobody asks for 1 s, page {what}: alive {forgotten._thread.is_alive()}, {forgotten.problem}")
    watch.UNUSED = 60.0
    clear()


async def moving() -> None:
    """Tap a target that moves: where it was in the picture half a second ago, or where find() says it is."""
    site, client = page()
    for path in ("small", "fast", "smooth"):
        site.order(path)
        with Watcher(client) as eyes:
            eyes.latest(2)
            for how in ("old place", "find"):
                kinds: list[str] = []
                hits, misses, costs = site.got("hit"), site.got("miss"), []
                for _ in range(12):
                    old = eyes.latest()
                    box = spot(old)
                    time.sleep(0.5)  # a model thinks
                    place = Box(box.x + box.width // 2 - 28, box.y + box.height // 2 - 28, 56, 56)
                    if how == "find":
                        t = time.monotonic()
                        match = eyes.find(old, place)
                        costs.append(1000 * (time.monotonic() - t))
                        kinds.append(match.kind)
                        place = match.box
                    scale = old.width / client.width
                    hands().click(client.x + round((place.x + 28) / scale), client.y + round((place.y + 28) / scale))
                    time.sleep(0.15)
                print(f"{path}, {how}: hit {site.got('hit') - hits}, missed {site.got('miss') - misses}, "
                      f"{ {k: kinds.count(k) for k in set(kinds)} } ms: {middle(costs)}")
    clear()


async def app() -> None:
    subprocess.run(["hyprctl", "eval", "hl.config({misc={enable_anr_dialog=false}})"], capture_output=True)
    window("youtube_music", 40)
    time.sleep(12)
    client = fresh("youtube_music")
    wake()
    print("controls listed:", len(observe().elements), "| window", client.width, client.height)
    with Watcher(client) as eyes:
        eyes.latest(2)
        time.sleep(1)
        print("against grim:", differs(eyes.latest(), grim(client)))
        for turn in range(4):
            began, before = time.monotonic(), eyes.latest()
            hands().key("/" if turn % 2 == 0 else "escape")  # opens and leaves its search field
            rest = eyes.settle(3, since=began)
            took = time.monotonic() - began
            time.sleep(1)
            print(f"settled after {1000 * took:.0f} ms; changed {rest is not before}; key frames {len(eyes.key_frames(began))}; "
                  f"still the same 1 s later: {rest is eyes.latest()}")
        copied, used = eyes.copied, Used.now()
        time.sleep(5)
        after = Used.now()
        print(f"left alone: {(eyes.copied - copied) / 5:.1f} fps, ours {20 * (after.ours - used.ours):.1f}% of a core")


if __name__ == "__main__":
    main({f.__name__: f for f in (right, cost, latency, flash, cover, hidden, resize, moving, app)})
