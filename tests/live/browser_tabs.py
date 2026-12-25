"""Opening the browser, addresses, searches and tabs. Run with lab.sh; NOAPP=1 LIVE=1."""
from __future__ import annotations

import asyncio
import re

from browser_kit import CLASS, NAME, Site, browse, browsers, front, hypr, kit, quit_all, seen, started, tabs, until
from general_kit import live, main, report

FILL = "<p>Lorem ipsum dolor sit amet.</p>"
site = Site({
    "shop": "<title>Tulip Shop</title><h1>Tulip Shop</h1><a href='/care'>Care guide</a> <a href='/prices'>Price list</a>" + FILL,
    "care": "<title>Care guide</title><h1>Care guide</h1><a href='/shop'>Back to the shop</a>" + FILL,
    "news": "<title>Mysuru News</title><h1>Mysuru News</h1><a href='/care'>A story</a>" + FILL,
    "wiki": "<title>Garden Wiki</title><h1>Garden Wiki</h1><input type=search placeholder='Search Garden Wiki'>" + FILL,
    "tube": "<title>YouTube</title><h1>YouTube</h1><input type=search placeholder='Search'>" + FILL,
})


def titles() -> list[str]:
    return sorted(t.title for t in tabs())


async def cold() -> None:
    quit_all()
    run = await live(f"open {NAME}")
    ok = until(lambda: len(browsers()) == 1 and CLASS in front(), 6)
    report("open browser, not running", run, ok, seen())


async def warm() -> None:
    quit_all(); started(site, "shop"); hypr.go_to("4"); await asyncio.sleep(.5)
    before = len(tabs())
    run = await live(f"open {NAME}")
    await asyncio.sleep(1)
    report("open browser, running elsewhere", run, len(browsers()) == 1 and CLASS in front() and len(tabs()) == before, seen())


async def app_elsewhere() -> None:
    """The user's own example: the music app is on workspace 10, and "open" should go there."""
    quit_all()
    hypr.go_to("10")
    kit.start("/opt/YouTube Music/youtube-music", "--ozone-platform=wayland", "--force-renderer-accessibility", ACCESSIBILITY_ENABLED="1")
    kit.window("youtube_music", 30)
    await asyncio.sleep(5)
    hypr.go_to("1"); started(site, "shop")
    for goal in ("open youtube music", "go to youtube music"):
        hypr.go_to("1"); await asyncio.sleep(.5)
        run = await live(goal)
        await asyncio.sleep(1)
        apps = [w for w in hypr.windows() if "youtube_music" in w.app]
        report(f"{goal}, open on workspace 10", run, len(apps) == 1 and apps[0].active and apps[0].workspace == "10" and len(tabs()) == 1, seen())


async def new_tab() -> None:
    quit_all(); started(site, "shop")
    run = await live("open a new tab")
    await asyncio.sleep(1)
    report("new tab", run, len(tabs()) == 2 and len(browsers()) == 1 and "Tulip" not in front(), seen())


async def address() -> None:
    quit_all(); started(site, "shop")
    run = await live("go to example.com")
    report("address", run, until(lambda: "Example Domain" in front(), 5), seen())


async def address_cold() -> None:
    quit_all()
    run = await live("open example.com in the browser")
    report("address, not running", run, until(lambda: "Example Domain" in front(), 6), seen())


async def by_name() -> None:
    quit_all(); started(site, "shop"); hypr.go_to("4"); await asyncio.sleep(.5)
    run = await live("open the wikipedia website")
    ok = until(lambda: any(re.match(r"https?://[a-z.]*wikipedia.org", t.url) for t in tabs()) and "ikipedia" in front(), 6)
    report("site by name, from elsewhere", run, ok, seen())


async def search() -> None:
    quit_all(); started(site, "shop"); hypr.go_to("4"); await asyncio.sleep(.5)
    run = await live("search the web for monsoon in kerala")
    ok = until(lambda: any(re.search(r"monsoon.*kerala", t.url) and "127.0.0.1" not in t.url for t in tabs())
               and "monsoon" in front(), 6)
    report("web search, from elsewhere", run, ok, seen())


async def search_here() -> None:
    quit_all(); started(site, "shop")
    run = await live("google best biryani in hyderabad")
    ok = until(lambda: "biryani" in front().lower(), 6)
    report("web search, browser in front", run, ok, seen())


async def switch() -> None:
    quit_all(); started(site, "shop", "news", "wiki")
    run = await live("switch to the tulip shop tab")
    await asyncio.sleep(.5)
    report("switch tab", run, "Tulip Shop" in front() and len(tabs()) == 3, seen())


async def switch_far() -> None:
    quit_all(); started(site, "shop", "news")
    browse(site.root + "wiki", site.root + "tube", new_window=True)
    until(lambda: len(browsers()) == 2)
    await asyncio.sleep(1)
    hypr.send_to(next(w.address for w in browsers() if "News" not in w.title), "7"); hypr.go_to("4"); await asyncio.sleep(.5)
    run = await live("open youtube")
    await asyncio.sleep(1)
    here = next((w for w in hypr.windows() if w.active), None)
    report("open a site that is a background tab elsewhere", run, bool(here) and "YouTube" in here.title and here.workspace == "7"
           and len(tabs()) == 4, seen())


async def close() -> None:
    quit_all(); started(site, "shop", "news", "wiki")
    run = await live("close the mysuru news tab")
    await asyncio.sleep(.7)
    report("close the right tab", run, titles() == ["Garden Wiki", "Tulip Shop"], seen())


async def close_this() -> None:
    quit_all(); started(site, "shop", "news", "wiki")
    run = await live("close this tab")
    await asyncio.sleep(.7)
    report("close this tab", run, titles() == ["Mysuru News", "Tulip Shop"], seen())


async def reopen() -> None:
    quit_all(); started(site, "shop", "news", "wiki")
    kit.hands().key("ctrl+w"); until(lambda: len(tabs()) == 2); await asyncio.sleep(.5)
    run = await live("reopen the tab I just closed")
    await asyncio.sleep(.7)
    report("reopen closed tab", run, titles() == ["Garden Wiki", "Mysuru News", "Tulip Shop"], seen())


async def back() -> None:
    quit_all(); started(site, "shop")
    link = next(e for e in kit.observe().elements if e.name == "Care guide")
    kit.hands().click(link.x, link.y); until(lambda: "Care guide" in front()); await asyncio.sleep(.5)
    run = await live("go back")
    report("back", run, until(lambda: "Tulip" in front(), 2), seen())
    run = await live("go forward")
    report("forward", run, until(lambda: "Care guide" in front(), 2), seen())


CASES = {f.__name__: f for f in (cold, warm, app_elsewhere, new_tab, address, address_cold, by_name, search, search_here, switch, switch_far,
                                 close, close_this, reopen, back)}
if __name__ == "__main__":
    main(CASES)
