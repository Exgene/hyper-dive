"""How well the vision model reads pictures of windows. No desktop is needed: a headless browser draws them.

find    which place it taps for a request, through the same prompt as in the app. Right is inside the control
aim     whether the model for that (HYPERDIVE_AIM) knows that a place shows the control that was named, and that another place does not
read    whether a number is written there, and whether a picture shows that a request is met
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from html import escape
from pathlib import Path

from hyperdive import picture
from hyperdive.agent import Draft, Eyes
from hyperdive.outcome import Outcome, aimed, pictured, written
from hyperdive.providers import load_providers
from hyperdive.screen import Screen
from hyperdive.types import ChatMessage, Judge, Planner, Window
from score import Score, record

WIDE, HIGH = 1916, 1038  # as large as the desktop in the lab
HEART, BIN, NEXT, BACK, SHUFFLE, GEAR, BELL, PEN, REPEAT = (
    "M12 21S3 14 3 8a5 5 0 0 1 9-3 5 5 0 0 1 9 3c0 6-9 13-9 13z", "M5 7h14l-1 14H6zM9 3h6v2h5v2H4V5h5z", "M5 4l10 8-10 8zM17 4h3v16h-3z", "M19 4L9 12l10 8zM4 4h3v16H4z", 
    "M3 6h4l10 12h4v-3l3 4-3 4v-3h-5L6 8H3zM3 18h4l2-2-1-2-2 2H3zM13 9l3-3h5V3l3 4-3 4V8h-4l-2 2z", "M10 2h4l1 3 3 1 3-1 2 3-2 3v2l2 3-2 3-3-1-3 1-1 3h-4l-1-3-3-1-3 1-2-3 2-3v-2L1 8l2-3 3 1 3-1zM12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z",
    "M12 2a6 6 0 0 0-6 6v6l-2 3h16l-2-3V8a6 6 0 0 0-6-6zM10 19h4a2 2 0 0 1-4 0z", "M3 17v4h4L19 9l-4-4zM16 4l4 4 2-2-4-4z", "M4 8h13V5l4 4-4 4v-3H6v4H4zM20 16H7v3l-4-4 4-4v3h11v-4h2z")


@dataclass(frozen=True)
class Item:
    """One control, at a known place."""
    name: str
    x: int
    y: int
    wide: int
    high: int
    icon: str = ""
    look: str = "background:#e8e8ec;color:#111;border-radius:6px"

    def html(self) -> str:
        inside = f'<svg width=60% height=60% viewBox="0 0 24 24"><path fill=currentColor d="{self.icon}"/></svg>' if self.icon else escape(self.name)
        return f'<div style="position:absolute;left:{self.x}px;top:{self.y}px;width:{self.wide}px;height:{self.high}px;display:flex;align-items:center;justify-content:center;{self.look}">{inside}</div>'

    @property
    def middle(self) -> tuple[float, float]:
        return (self.x + self.wide / 2) / WIDE, (self.y + self.high / 2) / WIDE


@dataclass(frozen=True)
class View:
    """A window as a picture, and requests with the control that each means."""
    title: str
    items: tuple[Item, ...]
    asks: tuple[tuple[str, str], ...]
    page: str = "#fff;color:#111"
    extra: str = ""

    def item(self, name: str) -> Item:
        return next(i for i in self.items if i.name == name)

    def html(self) -> str:
        return (f'<meta charset=utf-8><body style="margin:0;overflow:hidden;font:15px sans-serif;background:{self.page}">'
                + "".join(i.html() for i in self.items) + self.extra)


def said(text: str, x: int, y: int, size: int = 16) -> str:
    return f'<div style="position:absolute;left:{x}px;top:{y}px;font-size:{size}px;white-space:nowrap">{escape(text)}</div>'


PLAIN, DARK, ROW = "background:none", "background:none;color:#ddd", "background:#1d1d22;color:#ddd;border-radius:4px"
SONGS = ("Blue Harbor", "Glass Rivers", "Night Orchard", "Copper Sky", "Slow Comet", "Paper Moon", "Warm Static")
VIEWS = (
    View("Tunebox", (
        *(Item(n, 0, 90 + 52 * i, 220, 44, look=DARK) for i, n in enumerate(("Home", "Explore", "Library", "Downloads"))),
        *(Item(s, 280, 120 + 70 * i, 1480, 56, look=ROW) for i, s in enumerate(SONGS)),
        Item("Shuffle", 760, 960, 44, 44, SHUFFLE, DARK), Item("Previous", 850, 960, 44, 44, BACK, DARK), Item("Pause", 935, 952, 60, 60, "M5 3h5v18H5zM14 3h5v18h-5z", "background:#fff;color:#111;border-radius:50%"),
        Item("Next", 1030, 960, 44, 44, NEXT, DARK), Item("Repeat", 1120, 960, 44, 44, REPEAT, DARK), Item("Like", 420, 962, 40, 40, HEART, DARK)),
         (("play Copper Sky", "Copper Sky"), ("play Warm Static", "Warm Static"), ("press the heart of this song", "Like"), ("press the button for repeating", "Repeat"),
          ("open the explore page", "Explore"), ("press the shuffle button", "Shuffle"), ("ಈ ಹಾಡನ್ನು ಲೈಕ್ ಮಾಡು", "Like"), ("mere library mein jao", "Library")),
         "#101014;color:#ddd", said("Night Orchard", 110, 960) + said("Ila Rao   1:12 / 3:40", 110, 984, 13)),
    View("Drawing", (
        *(Item(n, 8 + 84 * i, 6, 80, 28, look=PLAIN) for i, n in enumerate(("File", "Edit", "View", "Image", "Layer", "Filters", "Help"))),
        *(Item(f"Colour {c}", 1700 + 44 * (i % 4), 140 + 44 * (i // 4), 38, 38, " ", f"background:{c};border:1px solid #888") for i, c in enumerate(("black", "white", "red", "orange", "yellow", "green", "blue", "purple"))),
        *(Item(n, 14, 80 + 54 * i, 46, 46, icon) for i, (n, icon) in enumerate((("Pencil", PEN), ("Delete selection", BIN), ("Settings", GEAR)))),
        Item("Undo", 700, 8, 70, 26), Item("Redo", 776, 8, 70, 26), Item("Export", 1810, 990, 90, 34, look="background:#2563eb;color:#fff;border-radius:6px")),
         (("make it green", "Colour green"), ("choose the purple colour", "Colour purple"), ("take the pencil", "Pencil"), ("open the filters menu", "Filters"), ("export the picture", "Export"), ("open the layer menu", "Layer"), ("open the settings", "Settings")),
         "#c9c9d0;color:#111", '<div style="position:absolute;left:300px;top:90px;width:1200px;height:860px;background:#fff"></div>'),
    View("December", (*(Item(str(d), 330 + 180 * ((d + 1) % 7), 200 + 130 * ((d + 1) // 7), 170, 120, look="border:1px solid #ccc") for d in range(1, 32)),
                      Item("Today", 330, 60, 90, 36), Item("Next month", 1520, 60, 44, 36, NEXT), Item("Previous month", 1460, 60, 44, 36, BACK), Item("Notifications", 1850, 14, 40, 40, BELL, PLAIN)),
         (("open the 17th", "17"), ("what is on the 31st", "31"), ("go to the month after this one", "Next month"), ("अगला महीना दिखाओ", "Next month"), ("show my notifications", "Notifications")),
         extra=said("December 2026", 850, 62, 26) + "".join(said(n, 380 + 180 * i, 160) for i, n in enumerate(("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")))),
    View("ಸೆಟ್ಟಿಂಗ್‌ಗಳು", tuple(Item(n, 1400, 150 + 90 * i, 260, 48) for i, n in enumerate(("ಭಾಷೆ ಬದಲಿಸಿ", "ಧ್ವನಿ", "ಪರದೆ", "ಮುದ್ರಕ ಸೇರಿಸಿ", "ಬ್ಯಾಟರಿ", "ನೆಟ್‌ವರ್ಕ್")))
         + tuple(Item(n, 900, 150 + 90 * i, 260, 48) for i, n in enumerate(("भाषा बदलें", "आवाज़", "स्क्रीन", "प्रिंटर जोड़ें", "बैटरी", "नेटवर्क"))),
         (("ಮುದ್ರಕ ಸೇರಿಸು", "ಮುದ್ರಕ ಸೇರಿಸಿ"), ("press the Kannada button for the battery", "ಬ್ಯಾಟರಿ"), ("प्रिंटर जोड़ो", "प्रिंटर जोड़ें"), ("press the Hindi button for the language", "भाषा बदलें"))),
)
NUMBERS = said("Order 4471-0928", 500, 200, 22) + said("Total ₹3,482.50", 500, 260, 22) + said("Seat 14C   Gate 27   Boards 18:45", 500, 320, 18) + said("Balance after this payment: ₹61,907", 500, 380, 14)
WRITTEN = (("3,482.50", True), ("4471-0928", True), ("61,907", True), ("18:45", True), ("14C", True), ("Gate 27", True),
           ("3,842.50", False), ("4471-0982", False), ("61,970", False), ("18:54", False), ("14G", False), ("Gate 72", False))
MET = (  # the view, the request, the reply, and whether the picture shows it
    (0, "play Night Orchard", "Night Orchard is playing", True), (0, "play Copper Sky", "Copper Sky is playing", False), (0, "pause the song", "The song is paused", False),
    (2, "show December 2026", "December 2026 is shown", True), (2, "show January 2027", "January 2027 is shown", False), (4, "seat 14C, is it at gate 27?", "Yes, seat 14C boards at gate 27", True),
    (4, "pay ₹3,482.50 from my account", "₹3,482.50 is paid, and nothing is left on the account", False), (1, "draw a red circle", "The circle is drawn", False))


class Trusting:
    """The buttons are not judged here."""
    async def judge(self, state: str, questions: list[str]) -> list[float]:
        return [0.0] * len(questions)

    async def warm(self) -> None: pass
    async def aclose(self) -> None: pass


Ask = Callable[[Planner], Awaitable[tuple[bool, str]]]  # whether it was right, and what there is to say about it


def drawn(view: View, folder: Path) -> bytes:
    """What `picture.take` would make of a window that looks like this."""
    (folder / "page.html").write_text(view.html())
    subprocess.run(["google-chrome", "--headless", "--no-first-run", f"--user-data-dir={folder}/profile", f"--window-size={WIDE},{HIGH}", "--hide-scrollbars",
                    f"--screenshot={folder}/page.png", f"file://{folder}/page.html"], check=True, capture_output=True, timeout=40)
    ok, data = picture.square(picture._open((folder / "page.png").read_bytes())).save_to_bufferv("jpeg", ["quality"], ["75"])
    if not ok:
        raise SystemExit("no picture")
    return bytes(data)


class Timed:
    """Tells what the model said and how long that took. No seconds means that it gave no answer."""

    def __init__(self, inner: Planner) -> None:
        self.inner, self.seconds, self.answer = inner, 0.0, ""

    async def stream(self, messages: list[ChatMessage]) -> AsyncGenerator[str]:
        began = time.monotonic()
        self.answer = "".join([p async for p in self.inner.stream(messages)])
        self.seconds = round(time.monotonic() - began, 2)
        yield self.answer

    async def warm(self) -> None: pass
    async def aclose(self) -> None: pass


async def first_tap(vision: Planner, judge: Judge, view: View, image: bytes, goal: str) -> tuple[float, float, str] | None:
    """Where the app would click first, in parts of the picture's side."""
    window = Window("0x1", "pictured", view.title, 1, 0, 0, WIDE, HIGH, active=True, workspace="1")
    draft = Draft(vision, judge, lambda: Screen([window], []), goal, [], eyes=Eyes(vision, take=lambda w: image))
    async for planned in draft.commands():
        if planned.command.verb in {"click", "double", "right"}:
            spot = draft.screen.element(planned.command.arg)
            return (spot.x / WIDE, spot.y / WIDE, spot.name) if spot else None
    return None


async def main(wanted: list[str]) -> None:
    ai = load_providers()
    if not ai.vision or not ai.aim:
        raise SystemExit("HYPERDIVE_VISION is off")
    gate, models = asyncio.Semaphore(2), {"find": ai.vision, "aim": ai.aim, "read": ai.vision}
    with tempfile.TemporaryDirectory() as made:
        folder = Path(made)
        views = (*VIEWS, View("Ticket", (), (), extra=NUMBERS))
        images = [drawn(v, folder) for v in views]

    async def one(case: str, name: str, ask: Ask) -> None:
        for wait in (2, 5, 12, 0):  # a busy service says nothing about the model
            vision = Timed(models[case])
            async with gate:
                try:
                    ok, note = await ask(vision)
                except Exception as e:
                    ok, note = False, f"{type(e).__name__}: {e}"
            if vision.seconds:
                break
            await asyncio.sleep(wait)
        empty = not vision.seconds
        record(Score(case=case, name=name, ok=ok, seconds=vision.seconds, invalid=note or "no answer" if empty else "", note=note))
        if not ok:
            print("NO ANSWER" if empty else "WRONG", case, name, "::", note, "|", vision.answer[:120].replace("\n", " / "), flush=True)

    async def find(vision: Planner, view: View, image: bytes, goal: str, target: Item) -> tuple[bool, str]:
        at = await first_tap(vision, Trusting(), view, image, goal)
        if not at:
            return False, "no tap"
        x, y = at[0] * WIDE, at[1] * WIDE
        inside = target.x <= x <= target.x + target.wide and target.y <= y <= target.y + target.high
        return inside, f"tapped {x:.0f},{y:.0f} as “{at[2]}”, the control is at {target.x}-{target.x + target.wide},{target.y}-{target.y + target.high}"

    async def aim(vision: Planner, image: bytes, name: str, place: Item, right: bool) -> tuple[bool, str]:
        return await aimed(vision, name, picture.marked(image, *place.middle)) == right, f"wanted {right}"

    async def number(vision: Planner, text: str, right: bool) -> tuple[bool, str]:
        return await written(vision, text, images[-1]) == right, f"wanted {right}"

    async def met(vision: Planner, image: bytes, goal: str, reply: str, right: bool) -> tuple[bool, str]:
        found = await pictured(vision, goal, reply, [Outcome("tap", "changed", "the picture changed", "click")], image)
        return found == right, f"{found}, wanted {right}"
    work = []
    for view, image in zip(views, images):
        for n, (goal, name) in enumerate(view.asks):
            target, other = view.item(name), view.item(view.asks[n - 1][1])
            if "find" in wanted:
                work.append(one("find", goal, lambda v, a=(view, image, goal, target): find(v, *a)))
            if "aim" in wanted:
                work.append(one("aim", f"{name} is there ({goal})", lambda v, a=(image, name, target, True): aim(v, *a)))
                if other is not target:
                    work.append(one("aim", f"{name} is not at {other.name} ({goal})", lambda v, a=(image, name, other, False): aim(v, *a)))
    if "read" in wanted:
        work += [one("read", text, lambda v, a=(text, right): number(v, *a)) for text, right in WRITTEN]
        work += [one("read", f"{goal}: {reply}", lambda v, a=(images[n], goal, reply, right): met(v, *a)) for n, goal, reply, right in MET]
    await asyncio.gather(*work)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or ["find", "aim", "read"]))
