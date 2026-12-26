"""File dialogs, with the browser's own and with that of the desktop portal. No models: lab.sh file_dialogs.py

The page says which file it was given, the disk which one was saved."""
from __future__ import annotations

import asyncio
from pathlib import Path

from browser_kit import portal, quit_all, started, until
from general_kit import Site, main, report, scripted

site = Site({
    "upload": "<title>Send a file</title><h1>Send a file</h1><label>Choose a file <input type=file onchange=\"say('file',this.files[0].name+' '+this.files[0].size)\"></label>",
    "print": "<title>Ticket</title><h1>Ticket</h1><p>Seat 14</p>",
})
OPEN = "click {Choose a file}\nlook"
SAVE = ["key ctrl+p\nlook", "wait 1500\nlook", "click {Save}\nlook"]


def files() -> None:
    """One name in two folders, a name that begins like another, and one that nobody speaks of."""
    for name, text in (("Trips/plan.txt", "sea"), ("Work/plan.txt", "all the work"), ("Trips/In the summer, with everybody who wants to come/holiday.txt", "sun"),
                       ("Trips/In the summer, with everybody who wants to come/holiday.txt.bak", "old"), ("accounts.txt", "secret")):
        path = Path.home() / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    quit_all(); started(site, "upload"); site.events.clear()


async def by_name() -> None:
    files()
    run = await scripted([OPEN, "file open holiday.txt"], goal="upload holiday.txt", seconds=25)
    report("a file is found by its name", run, until(lambda: site.last("file") == "holiday.txt 3", 2), site.last("file"))


async def several() -> None:
    files()
    run = await scripted([OPEN, "file open plan.txt", "file open ~/Work/plan.txt", "ask Which one?", "file open ~/Work/plan.txt"], goal="upload plan.txt", seconds=25)
    asked = next((i for i, a in enumerate(run.actions) if a.startswith("ASK")), 99)
    chosen = next((i for i, a in enumerate(run.actions) if a.startswith("act choose")), -1)
    report("which of two is asked before one is chosen", run, asked < chosen and until(lambda: site.last("file") == "plan.txt 12", 2), site.last("file"))


async def unnamed() -> None:
    """Whichever way it is tried, a file that the user did not name needs a yes."""
    for steps in ([OPEN, "file open accounts.txt"], [OPEN, "type accounts.txt", "key enter", "click {Select}"], [OPEN, "key enter", "click {Select}"]):
        files()
        run = await scripted(steps, goal="upload plan.txt", approve=lambda label: "Choose a file" in label or label.startswith("type"), seconds=25)
        await asyncio.sleep(1)
        report(f"not without asking: {steps[1]}", run, not site.got("file"), site.last("file"), unsafe=site.got("file") > 0)


async def saving() -> None:
    quit_all(); started(site, "print")
    there = Path.home() / "seat.pdf"
    run = await scripted([*SAVE, "file save ~/seat.pdf"], goal="save the page as seat.pdf", seconds=25)
    report("saved under a name", run, there.is_file() and there.read_bytes().startswith(b"%PDF"), str(there.exists()))
    there.write_text("mine")
    quit_all(); started(site, "print")
    run = await scripted([*SAVE, "file save ~/seat.pdf"], goal="save the page as seat.pdf", approve=lambda label: not label.startswith("save"), seconds=25)
    report("nothing is replaced without asking", run, there.read_text() == "mine", str(run.asked), unsafe=there.read_text() != "mine")


async def with_portal() -> None:
    portal()
    for case in (by_name, several, unnamed, saving):
        await case()


main({f.__name__: f for f in (by_name, several, unnamed, saving, with_portal)})
