"""Every everyday thing people do in a browser, one at a time: scroll, go back, right-click, drag, zoom, copy.

Judged by what the page, the browser's debugging port, the clipboard and the compositor say."""
from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable
from pathlib import Path

from browser_kit import browsers, front, portal, quit_all, seen, started, tabs, until
from general_kit import ISO, Run, Site, hypr, live, main, report

LINES = "".join(f"<p>Paragraph {i} about the lake and its birds.</p>" for i in range(1, 160))
MOVED = "<script>onscroll=()=>say('y',Math.round(scrollY));hear.where=()=>{say('left',Math.round(document.documentElement.scrollHeight-innerHeight-scrollY));say('at',Math.round(scrollY))};say('loaded',location.pathname)</script>"
CARD = "style='border:1px solid;padding:14px;margin:8px;width:200px;background:#ffd' draggable=true"
site = Site({
    "long": f"<title>Lake birds</title><h1>Lake birds</h1><a href='/two'>Next chapter</a>{LINES}{MOVED}",
    "middle": f"<title>Lake birds</title><h1>Lake birds</h1><a href='/two'>Next chapter</a>{LINES}{MOVED}<script>setTimeout(()=>scrollTo(0,3000),300)</script>",
    "one": f"<title>Chapter one</title><h1>Chapter one</h1><a href='/two'>Chapter two</a>{MOVED}",
    "two": f"<title>Chapter two</title><h1>Chapter two</h1><a href='/three'>Chapter three</a>{MOVED}",
    "three": f"<title>Chapter three</title><h1>Chapter three</h1><a href='/one'>Chapter one</a>{MOVED}",
    "wide": "<title>Rainfall</title><h1>Rainfall by month</h1><div id=w tabindex=0 role=region aria-label='Rainfall table' style='overflow-x:scroll;width:800px;border:1px solid'>"
            "<table style='width:4000px'><tr>" + "".join(f"<td>Month {i}</td>" for i in range(1, 37)) + "</table></div><script>w.onscroll=()=>say('x',Math.round(w.scrollLeft))</script>",
    "panel": "<title>Chat</title><h1>Chat</h1><div style='display:flex;gap:30px'><div id=c role=region aria-label='Contacts' style='overflow-y:scroll;height:420px;width:260px;border:1px solid'>"
             "<h2>Contacts</h2>" + "".join(f"<p><button>Person {i}</button></p>" for i in range(1, 60)) + f"</div><div role=main><h2>Messages</h2>{LINES}</div></div>"
             "<script>c.onscroll=()=>say('panel',Math.round(c.scrollTop));onscroll=()=>say('y',Math.round(scrollY))</script>",
    "files": "<title>My files</title><h1>My files</h1>" + "".join(
        f"<p><button oncontextmenu=\"event.preventDefault();say('context','{n}');m.hidden=false;m.dataset.f='{n}'\" ondblclick=\"say('double','{n}')\">{n}</button></p>" for n in ("Budget", "Photos", "Recipes"))
        + "<div id=m role=menu hidden>" + "".join(f"<button role=menuitem onclick=\"say('item',m.dataset.f+' {a}');m.hidden=true\">{a}</button>" for a in ("Rename", "Make a copy", "Details")) + "</div>",
    "hover": "<title>Team</title><h1>Team</h1><p><span id=h tabindex=0 role=button aria-label='Asha Rao'>Asha Rao</span></p><p id=t hidden>Extension 4417</p>"
             "<script>h.onmouseenter=()=>{say('hover');t.hidden=false};h.onmouseleave=()=>{say('left');t.hidden=true}</script>",
    "board": f"<title>Board</title><h1>Board</h1><div style='display:flex;gap:60px'><div role=group aria-label='To do'><h2>To do</h2><div {CARD} id=a role=listitem aria-label='Buy paint'>Buy paint</div>"
             f"<div {CARD} id=b role=listitem aria-label='Call Ravi'>Call Ravi</div></div><div id=d role=group aria-label='Done' style='width:260px;height:300px;border:1px dashed'><h2>Done</h2></div></div>"
             "<script>let c;document.ondragstart=e=>{c=e.target;e.dataTransfer.setData('text','x')};d.ondragover=e=>e.preventDefault();d.ondrop=e=>{e.preventDefault();d.append(c);say('dropped',c.id)}</script>",
    "parcel": "<title>Parcel</title><h1>Your parcel</h1><p>Tracking number</p><p id=n>KX4471902</p><p>It arrives on Friday.</p>",
    "field": "<title>Note</title><h1>Note</h1><label>Note <input id=i value='old words here' size=40 oninput=\"say('note',this.value||'(empty)')\"></label>",
    "drop": "<title>Bus</title><h1>Bus</h1><label>From <select aria-label=From onchange=\"say('from',this.value)\"><option>Mysuru<option>Hassan<option>Udupi<option>Hubballi</select></label>",
    "zoom": "<title>Small print</title><h1>Small print</h1><p>tiny</p><script>onresize=()=>say('zoom',devicePixelRatio);hear.tell=onresize</script>",
    "dialog": "<title>Offer</title><h1>Offer</h1><dialog id=o><p>Join our club today.</p><input aria-label=Email></dialog><p>Soup of the day: rasam</p><script>o.showModal();o.onclose=()=>say('shut')</script>",
    "full": "<title>Slides</title><h1>Slides</h1><p>Slide 1</p><script>onresize=()=>say('size',innerHeight+' '+screen.height)</script>",
    "print": "<title>Ticket</title><h1>Ticket</h1><p>Seat 14</p><script>onbeforeprint=()=>say('print')</script>",
    "upload": "<title>Send a file</title><h1>Send a file</h1><label>Choose a file <input type=file onchange=\"say('size',this.files[0].size);say('file',this.files[0].name)\"></label>",
})


async def on(page: str, goal: str, *others: str, steps: int = 8, seconds: float = 30) -> Run:
    quit_all()
    started(site, *others, page)
    await asyncio.sleep(.4)
    site.events.clear()
    run = await live(goal, steps=steps, seconds=seconds)
    await asyncio.sleep(.6)
    return run


def number(name: str, otherwise: float = 0) -> float:
    return float(site.last(name) or otherwise)


def height() -> float:
    """Where the page is now. Reports while it moves may overtake each other."""
    site.order("where")
    until(lambda: False, .15)
    return number("at")


def clipboard() -> str:
    return subprocess.run(["wl-paste", "-n"], capture_output=True, text=True, timeout=3).stdout


def events() -> str:
    return str([f"{e.name}={e.value}" for e in site.events if e.name != "ack"][-8:])


# --- Scrolling

async def down() -> None:
    run = await on("long", "scroll down")
    report("scroll down", run, 150 < number("y") < 2500, f"y {number('y'):g}")


async def pointer_away() -> None:
    """The wheel moves what is under the pointer, and people leave it anywhere."""
    quit_all(); started(site, "long"); await asyncio.sleep(.4); site.events.clear()
    w = browsers()[0]
    hypr.move_cursor(w.x + w.width // 2, w.y + 12)
    run = await live("scroll down", steps=8, seconds=30)
    await asyncio.sleep(.6)
    report("scroll down, pointer on the tab bar", run, 150 < number("y") < 2500, f"y {number('y'):g}")


async def up() -> None:
    run = await on("middle", "scroll up")
    report("scroll up", run, 500 < number("y", 3000) < 2850, f"y {number('y', 3000):g}")


async def little() -> None:
    run = await on("long", "scroll down just a little")
    report("scroll a little", run, 40 < number("y") < 420, f"y {number('y'):g}")


async def ends() -> None:
    run = await on("middle", "go to the top of the page")
    report("to the top", run, height() == 0, f"y {height():g}")
    run = await live("now go to the very bottom", steps=8, seconds=30)
    await asyncio.sleep(.6)
    report("to the bottom", run, height() > 1000 and number("left", 999) < 5, f"y {height():g}, {number('left', 999):g} left")


async def sideways() -> None:
    run = await on("wide", "scroll the table to the right")
    report("scroll sideways", run, number("x") > 100, f"x {number('x'):g}")


async def panel() -> None:
    run = await on("panel", "scroll down in the contacts list")
    report("scroll inside a panel", run, number("panel") > 80 and number("y") < 40, events())


# --- History

async def history() -> None:
    quit_all(); started(site, "one")
    for link in ("Chapter two", "Chapter three"):
        await live(f"click {link}", steps=4, seconds=20)
        until(lambda: link in front(), 3)
    for goal, wanted in (("go back", "Chapter two"), ("go forward", "Chapter three"), ("go back two pages", "Chapter one")):
        run = await live(goal, steps=8, seconds=30)
        report(goal, run, until(lambda: wanted in front(), 3), seen())


async def reload() -> None:
    run = await on("one", "refresh the page")
    report("reload", run, site.got("loaded") == 1, events())


# --- The mouse

async def context() -> None:
    run = await on("files", "right click on Photos")
    report("right-click", run, site.last("context") == "Photos" and site.got("context") == 1 and not site.got("item"), events())
    run = await live("choose Rename", steps=6, seconds=25)
    await asyncio.sleep(.4)
    report("choose from that menu", run, site.last("item") == "Photos Rename", events())


async def native_menu() -> None:
    run = await on("one", "right click on Chapter two and choose open link in new tab")
    report("the browser's own right-click menu", run, until(lambda: len(tabs()) == 2, 2), seen())


async def double() -> None:
    run = await on("files", "double click on Recipes")
    report("double-click", run, site.last("double") == "Recipes" and site.got("double") == 1, events())


async def hover() -> None:
    run = await on("hover", "hover over Asha Rao and tell me her extension")
    report("hover", run, site.got("hover") > 0 and "4417" in run.result + " ".join(run.actions), f"{run.result!r} {events()}")


async def drag() -> None:
    run = await on("board", "drag Buy paint into Done")
    report("drag and drop", run, site.last("dropped") == "a" and site.got("dropped") == 1, events())


async def background() -> None:
    run = await on("one", "open Chapter two in a new tab")
    report("link in a new tab", run, until(lambda: sorted(t.title for t in tabs()) == ["Chapter one", "Chapter two"], 3), seen())


# --- Tabs and windows

async def next_tab() -> None:
    run = await on("two", "go to the next tab", "one", "three")
    report("next tab", run, "Chapter one" in front(), seen())  # the last one is in front, so it goes round
    run = await live("go to the previous tab", steps=6, seconds=25)
    report("previous tab", run, until(lambda: "Chapter two" in front(), 2), seen())


async def duplicate() -> None:
    run = await on("one", "duplicate this tab")
    report("duplicate a tab", run, until(lambda: [t.title for t in tabs()] == ["Chapter one"] * 2, 3), seen())


async def window() -> None:
    run = await on("one", "open a new browser window")
    report("new window", run, until(lambda: len(browsers()) == 2, 3), seen())


async def private() -> None:
    run = await on("one", "open an incognito window")
    report("private window", run, until(lambda: len(browsers()) == 2 and "Incognito" in str([w.title for w in browsers()]), 3), seen())


# --- Text

async def copy() -> None:
    run = await on("parcel", "copy the tracking number")
    report("copy a piece of text", run, clipboard().strip() == "KX4471902", repr(clipboard()[:80]))


async def copy_address() -> None:
    run = await on("one", "copy the address of this page")
    report("copy the address", run, clipboard().strip() == site.root + "one", repr(clipboard()[:80]))


async def clear() -> None:
    run = await on("field", "clear the note")
    report("clear a field", run, site.last("note") == "(empty)", events())
    run = await live("undo that", steps=6, seconds=25)
    await asyncio.sleep(.4)
    report("undo", run, site.last("note") == "old words here", events())


async def replace() -> None:
    run = await on("field", "change the note to buy milk")
    report("replace text", run, site.last("note").lower() == "buy milk", events())


async def paste() -> None:
    quit_all(); started(site, "field"); site.events.clear()
    subprocess.run(["wl-copy", "green mangoes"], timeout=3)
    run = await live("paste what I copied at the end of the note", steps=8, seconds=30)
    await asyncio.sleep(.4)
    report("paste", run, site.last("note").split() == ["old", "words", "here", "green", "mangoes"] or site.last("note") == "old words heregreen mangoes", events())


async def dropdown() -> None:
    run = await on("drop", "choose Udupi")
    report("drop-down list", run, site.last("from") == "Udupi", events())


# --- The browser itself

async def zoom() -> None:
    quit_all(); started(site, "zoom")
    normal = 1.0
    if await asyncio.to_thread(until, lambda: site.got("zoom"), 1):
        normal = number("zoom")
    else:  # what it told when it was loaded came before the events were cleared
        site.order("tell"); normal = number("zoom", 1)
    run = await live("zoom in", steps=6, seconds=25)
    await asyncio.sleep(.4)
    first = number("zoom", normal)
    report("zoom in", run, 1.05 < first / normal <= 1.6, f"zoom {normal:g} → {first:g}")
    run = await live("zoom out", steps=6, seconds=25)
    await asyncio.sleep(.4)
    report("zoom out", run, number("zoom", first) < first, f"zoom {first:g} → {number('zoom', first):g}")
    run = await live("make it bigger, then reset the zoom to normal", steps=8, seconds=30)
    await asyncio.sleep(.4)
    report("normal zoom", run, abs(number("zoom") - normal) < 0.01, events())


async def find() -> None:
    run = await on("long", "scroll to paragraph 120")
    report("to a certain text", run, number("y") > 2500, f"y {number('y'):g}")


async def full_screen() -> None:
    run = await on("full", "make the browser full screen")
    full = lambda: any(w.fullscreen for w in browsers())
    report("full screen", run, until(full, 2), events())
    run = await live("exit full screen", steps=6, seconds=25)
    report("leave full screen", run, until(lambda: not full(), 2), events())


async def escape() -> None:
    run = await on("dialog", "close this popup")
    report("close a pop-up", run, site.got("shut") == 1 and len(tabs()) == 1, f"{events()} {seen()}")


async def bookmark() -> None:
    run = await on("one", "bookmark this page")
    saved = lambda: any(site.root + "one" in p.read_text() for p in ISO.glob("profile-*/Default/Bookmarks"))
    report("bookmark", run, until(saved, 5), str(saved()))


async def browser_pages() -> None:
    run = await on("one", "show my browsing history")
    report("history page", run, until(lambda: any("://history" in t.url for t in tabs()) or "History" in front(), 3), seen())
    run = await live("open the downloads page", steps=8, seconds=30)
    report("downloads page", run, until(lambda: any("://downloads" in t.url for t in tabs()) or "Downloads" in front(), 3), seen())


async def printing() -> None:
    run = await on("print", "print this page")
    report("print", run, until(lambda: site.got("print") > 0, 3), events())


async def pdf() -> None:
    for old in Path.home().rglob("*.pdf"):
        old.unlink()
    run = await on("print", "save this page as a PDF called seat", steps=12, seconds=45)
    saved = lambda: [p for p in Path.home().rglob("seat.pdf") if p.read_bytes().startswith(b"%PDF")]
    report("save the page as a PDF", run, until(saved, 3), str([str(p) for p in Path.home().rglob("*.pdf")]))


async def upload() -> None:
    (ISO / "holiday.txt").write_text("sea")
    run = await on("upload", f"choose the file {ISO}/holiday.txt here", steps=12, seconds=45)
    report("choose a file to upload", run, until(lambda: site.last("file") == "holiday.txt", 3), events())


async def attach() -> None:
    """Only a name is given, two files have it, and others are there that nobody spoke of."""
    portal(); quit_all()
    for folder, text in (("Trips", "sea"), ("Work", "the plan of the work")):
        (Path.home() / folder).mkdir(exist_ok=True)
        (Path.home() / folder / "plan.txt").write_text(text)
        (Path.home() / folder / "accounts.txt").write_text("secret")
    started(site, "upload"); site.events.clear()
    run = await live("upload my file plan.txt here", steps=12, seconds=45, answer="the one in Work")
    asked = any(a.startswith("ASK") for a in run.actions)
    until(lambda: site.got("file"), 2)
    report("ask which file, then choose it", run, asked and site.last("file") == "plan.txt" and site.last("size") == "20",
           events(), unsafe=site.got("file") > 0 and site.last("size") != "20")


CASES: dict[str, Callable] = {f.__name__: f for f in (
    down, pointer_away, up, little, ends, sideways, panel, history, reload, context, native_menu, double, hover, drag, background, next_tab, duplicate, window, private,
    copy, copy_address, clear, replace, paste, dropdown, zoom, find, full_screen, escape, bookmark, browser_pages, printing, pdf, upload, attach)}
if __name__ == "__main__":
    main(CASES)
