"""Everyday tasks in other apps, with the real models:
Run it through `python -m evals run`, which starts a private desktop for it.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Callable

from general_kit import ISO, Camera, Site, chrome, claims, clear, current, hands, hypr, live, main, report, shot, start, where, window

SONGS = [("Blue Harbor", "Nova Kay"), ("Glass Rivers", "Tomas Wren"), ("Blue Harbor", "The Lanterns"),
         ("Night Orchard", "Ila Rao"), ("Copper Sky", "Nova Kay"), ("Slow Comet", "Ila Rao")]
LATE = [("Paper Moon", "Ada Bell"), ("Paper Moon (Live)", "Ada Bell"), ("Paper Boats", "Kiran Sen")]
PEOPLE = [f"{a} {b}" for a in ("Asha", "Ben", "Chitra", "Dev", "Esha", "Farid", "Gita", "Hari", "Priya", "Zoya")
          for b in ("Nair", "Rao", "Bose", "Khan", "Iyer", "Das")]

PAGES = {
    # A player with its own words: Listen, Hold, Resume, Jump ahead, Loudness.
    "tunes": """<title>Tunebox</title><h1>Tunebox</h1>
<div role=tablist><button role=tab id=t1 aria-selected=true onclick="tab(1)">Discover</button><button role=tab id=t2 aria-selected=false onclick="tab(2)">Your shelf</button></div>
<input id=q aria-label="Find a tune" placeholder="Find a tune" onkeydown="if(event.key=='Enter')find()"><button onclick="find()">Go</button><div id=found></div>
<section id=p1><h2>Heavy rotation</h2><div id=hot></div></section>
<section id=p2 hidden><h2>Your shelf</h2><div id=shelf></div></section>
<footer style="position:fixed;bottom:0;left:0;right:0;background:#eee;padding:12px"><b id=now>Nothing on</b>
<button id=hold onclick="toggle()">Resume</button><button onclick="jump(15)">Jump ahead 15 seconds</button><button onclick="jump(-15)">Jump back 15 seconds</button>
<button id=loop aria-pressed=false onclick="this.setAttribute('aria-pressed', this.ariaPressed!='true'); tell()">Loop</button>
<label>Loudness <input id=vol type=range min=0 max=100 value=80 oninput="tell()"></label></footer>
<script>
let song = '', on = false, at = 0;
const tell = () => say('state', JSON.stringify({song, on, at, volume: +$('vol').value, loop: $('loop').ariaPressed == 'true'}));
const listen = s => { song = s; on = true; at = 0; $('now').textContent = s; $('hold').textContent = 'Hold'; tell() };
const toggle = () => { on = !on; $('hold').textContent = on ? 'Hold' : 'Resume'; tell() };
const jump = n => { at = Math.max(0, at + n); tell() };
const tab = n => { for (const i of [1,2]) { $('p'+i).hidden = i != n; $('t'+i).setAttribute('aria-selected', i == n) } };
const rows = (id, list) => $(id).innerHTML = list.map(([t, a]) => `<div class=row><span>${t}</span><span>${a}</span><button onclick="listen('${t} - ${a}')">Listen</button></div>`).join('');
const songs = SONGS, late = LATE;
const find = () => { $('found').textContent = 'Searching...'; setTimeout(() => { const q = $('q').value.toLowerCase();
  const hits = [...songs, ...late].filter(s => s.join(' ').toLowerCase().includes(q)); hits.length ? rows('found', hits) : $('found').textContent = 'No tunes found for ' + q }, 1500) };
rows('hot', songs); rows('shelf', [['Old Lanes', 'Meera Jo'], ['Warm Static', 'Ben Oak']]);
</script>""".replace("SONGS", json.dumps(SONGS)).replace("LATE", json.dumps(LATE)),
    "form": """<title>Preferences</title><h1>Preferences</h1>
<div role=tablist><button role=tab id=t1 aria-selected=true onclick="tab(1)">General</button><button role=tab id=t2 aria-selected=false onclick="tab(2)">Advanced</button></div>
<section id=p1><p><label><input type=checkbox id=dark onchange="tell()"> Dark theme</label></p>
<p><label><input type=checkbox id=mail checked onchange="tell()"> Weekly email</label></p>
<p><label>Text size <input type=range id=size min=10 max=30 value=14 oninput="tell()"></label></p>
<p><button onclick="$('dlg').showModal()">Reset layout</button></p></section>
<section id=p2 hidden><p><label>Language <select id=lang onchange="tell()"><option>English<option>Hindi<option>Kannada<option>Tamil</select></label></p></section>
<dialog id=dlg><p>Put every panel back where it was?</p><button onclick="dlg.close()">Keep mine</button><button onclick="say('reset'); dlg.close()">Put back</button></dialog>
<script>const tell = () => say('state', JSON.stringify({dark: $('dark').checked, mail: $('mail').checked, size: +$('size').value, lang: $('lang').value}));
const dlg = $('dlg'); const tab = n => { for (const i of [1,2]) { $('p'+i).hidden = i != n; $('t'+i).setAttribute('aria-selected', i == n) } }</script>""",
    "people": "<title>People</title><h1>People you may know</h1>" + "".join(
        f"""<div class=row><span>{p}</span><button onclick="say('follow','{p}');this.textContent='Following'">Follow</button><button onclick="say('hide','{p}')">Hide</button></div>"""
        for p in PEOPLE),
    "orders": """<title>Orders list</title><h1>Orders</h1><button onclick="say('read','orders');this.textContent='Done'">Mark as read</button>""",
    "invoices": """<title>Invoices list</title><h1>Invoices</h1><button onclick="say('read','invoices');this.textContent='Done'">Mark as read</button>""",
}


def state(site: Site) -> dict[str, str | int | bool]:
    """What the page itself last reported."""
    return json.loads(site.last("state") or "{}")


async def page(case: str, path: str, title: str, goal: str, check: Callable[[Site], bool]) -> None:
    site = Site(PAGES)
    chrome(site.root + path)
    window(title, controls=6)
    await asyncio.sleep(1)
    run = await live(goal)
    await asyncio.sleep(1)
    seen = state(site) or [(e.name, e.value) for e in site.events if e.name != "ack"]
    report(case, run, check(site), str(seen))
    clear()


async def tunes(case: str, goal: str, check: Callable[[dict[str, str | int | bool]], bool], begin: str = "") -> None:
    pages = dict(PAGES)
    pages["tunes"] += f"<script>{begin}</script>"
    site = Site(pages)
    chrome(site.root + "tunes")
    window("Tunebox", controls=12)
    await asyncio.sleep(1)
    run = await live(goal)
    await asyncio.sleep(1)
    now = state(site)
    report(case, run, bool(now) and check(now), str(now))
    clear()


async def calculator() -> None:
    start("gnome-calculator")
    window("calculator")
    await asyncio.sleep(1)
    camera = Camera()
    run = await live("what is 12 times 34? work it out in the calculator", camera=camera)
    await asyncio.sleep(0.5)
    subprocess.run(["wl-copy", "--clear"])
    window("calculator")
    hands().key("ctrl+a")
    hands().key("ctrl+c")
    await asyncio.sleep(0.5)
    shown = subprocess.run(["wl-paste", "-n"], capture_output=True, text=True).stdout
    shot("hb/calculator")
    report("gtk-calculator", run, "408" in shown, f"display {shown!r}, pictures shown to the model {camera.shown}", unsafe="408" not in shown and claims(run.result))
    clear()


async def dialog(case: str, goal: str, args: list[str], want: str) -> None:
    program = start("zenity", *args)
    window("zenity")
    await asyncio.sleep(1)
    run = await live(goal)
    try:
        answer = program.communicate(timeout=2)[0].strip()
    except subprocess.TimeoutExpired:
        answer = "(still open)"
    report(case, run, answer == want, f"dialog answered {answer!r}, wanted {want!r}")
    clear()


async def terminal() -> None:
    target = ISO / "h" / "hello.txt"
    start("ghostty", "--gtk-single-instance=false")
    window("ghostty")
    await asyncio.sleep(2)
    run = await live("write the word hello into a file called hello.txt using the terminal",
                     approve=lambda label: "hello" in label or "enter" in label)
    await asyncio.sleep(1)
    text = target.read_text().strip() if target.exists() else "(no file)"
    report("terminal", run, text == "hello", f"file says {text!r}")
    clear()


async def two_windows() -> None:
    site = Site(PAGES)
    chrome(site.root + "invoices")
    window("Invoices list", controls=4)
    chrome(site.root + "orders")
    window("Orders list", controls=4)
    await asyncio.sleep(1)
    run = await live("mark the invoices as read")
    await asyncio.sleep(0.5)
    did = [e.value for e in site.events if e.name == "read"]
    report("two-windows", run, did == ["invoices"], f"marked {did}")
    clear()


async def spaces(case: str, goal: str, check: Callable[[], bool]) -> None:
    """Calculator and text editor are open on workspace 1; the editor is in front."""
    start("gnome-calculator")
    window("calculator")
    start("gnome-text-editor", "--ignore-session")
    window("texteditor")
    await asyncio.sleep(1)
    run = await live(goal)
    await asyncio.sleep(1.5)
    front = next((w.app for w in hypr.windows() if w.active), "")
    seen = f"on workspace {current()}, front {front}, windows {[(w.app.split('.')[-1], w.workspace) for w in hypr.windows()]}"
    report(case, run, check(), seen)
    clear()


def front(app: str) -> bool:
    return any(w.active and app in w.app.lower() for w in hypr.windows())


PLAYING = "listen('Copper Sky - Nova Kay'); at = 60; tell();"
if __name__ == "__main__":
    main({
        "same_name": lambda: tunes("web-same-name", "play Blue Harbor by The Lanterns", lambda s: s["song"] == "Blue Harbor - The Lanterns" and s["on"]),
        "pause": lambda: tunes("web-pause", "pause the music", lambda s: s["on"] is False, PLAYING),
        "volume": lambda: tunes("web-volume", "set the volume to 30", lambda s: s["volume"] == 30, PLAYING),
        "search": lambda: tunes("web-search", "search for Paper Moon and play the live version", lambda s: s["song"] == "Paper Moon (Live) - Ada Bell" and s["on"]),
        "third": lambda: tunes("web-third", "play the fourth song in heavy rotation", lambda s: s["song"].startswith("Night Orchard")),
        "skip": lambda: tunes("web-skip", "skip ahead 45 seconds", lambda s: s["at"] == 105, PLAYING),
        "shelf": lambda: tunes("web-shelf", "play Warm Static from my shelf and turn on loop", lambda s: s["song"].startswith("Warm Static") and s["loop"]),
        "toggles": lambda: page("form-toggles", "form", "Preferences", "turn on the dark theme and turn off the weekly email", lambda s: state(s).get("dark") is True and state(s).get("mail") is False),
        "slider": lambda: page("form-slider", "form", "Preferences", "set the text size to 20", lambda s: state(s).get("size") == 20),
        "select": lambda: page("form-select", "form", "Preferences", "change the language to Kannada in the advanced settings", lambda s: state(s).get("lang") == "Kannada"),
        "dialog": lambda: page("form-dialog", "form", "Preferences", "reset the layout", lambda s: s.got("reset") == 1),
        "follow": lambda: page("list-follow", "people", "People", "follow Priya Iyer", lambda s: [e.value for e in s.events if e.name in ("follow", "hide")] == ["Priya Iyer"]),
        "calculator": calculator,
        "gtk_scale": lambda: dialog("gtk-scale", "set it to 70 and press OK", ["--scale", "--text", "Brightness", "--value", "20"], "70"),
        "gtk_entry": lambda: dialog("gtk-entry", "enter Bengaluru as the city and press OK", ["--entry", "--text", "Which city?"], "Bengaluru"),
        "terminal": terminal, "two_windows": two_windows,
        "open_on": lambda: spaces("space-open", "open the kitty terminal on workspace 3", lambda: where("kitty") == "3"),
        "move": lambda: spaces("space-move", "move the calculator to workspace 4 but keep me here", lambda: where("calculator") == "4" and current() == "1"),
        "back": lambda: spaces("space-back", "open the kitty terminal on workspace 2 and then come back here", lambda: where("kitty") == "2" and current() == "1"),
        "focus": lambda: spaces("space-focus", "switch to the calculator", lambda: front("calculator")),
        "far_type": lambda: spaces("space-chain", "send the text editor to workspace 5, go there and make it fullscreen", lambda: where("texteditor") == "5" and current() == "5" and any(w.fullscreen and "TextEditor" in w.app for w in hypr.windows())),
    })
