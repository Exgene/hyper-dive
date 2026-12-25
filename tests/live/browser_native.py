"""web.go, web.tabs, web.switch and web.close on a real browser, without any model. NOAPP=1."""
from __future__ import annotations

import time

from browser_kit import Site, browse, browsers, front, hypr, kit, os, quit_all, seen, started, subprocess, tabs, until
from hyperdive import web

page = "<title>{0}</title><h1>{0}</h1><div role=tablist><button role=tab aria-selected=true>Inner tab</button></div><p>text</p>"
site = Site({n: page.format(t) for n, t in {"shop": "Tulip Shop", "news": "Mysuru News", "wiki": "Garden Wiki", "tube": "YouTube"}.items()}
            | {"slow": "<title>Loading</title><script>setTimeout(()=>document.title='Slow page',900)</script>x",
               "leave": "<title>Unsaved</title><button>edit</button><script>onbeforeunload=e=>{e.preventDefault();return 'x'}</script>x"})


def check(what: str, ok: bool, began: float, extra: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {what} {1000 * (time.monotonic() - began):.0f} ms {extra}{'' if ok else '  ' + seen()}", flush=True)


def go(what: str, text: str, title: str, workspace: str) -> None:
    before, began = len(tabs()), time.monotonic()
    p = web.go(text)
    now = time.monotonic() - began
    check(what, (title in p.title or "google.com/search?q=" in p.address) and until(lambda: title in front(), 3) and p.window.workspace == workspace and len(tabs()) == before + 1,
          time.monotonic() - now, (p.title, p.address, p.window.workspace))


def main() -> None:
    go("address, not running", site.root + "shop", "Tulip Shop", "1")
    hypr.go_to("4"); time.sleep(.3)
    go("address, from elsewhere", site.root + "news", "Mysuru News", "1")
    go("the same page again", site.root + "news", "Mysuru News", "1")
    go("title that changes", site.root + "slow", "", "1")
    go("bare host", "example.com", "Example Domain", "1")
    go("search", "monsoon in kerala", "monsoon in kerala", "1")
    for bad in ("https://nosuch.invalid/", "http://127.0.0.1:9/"):
        began = time.monotonic()
        try:
            web.go(bad); check("unreachable " + bad, False, began)
        except RuntimeError as error:
            check("unreachable " + bad, "could not be reached" in str(error), began, error)
    quit_all(); started(site, "shop", "news")
    browse(site.root + "tube", site.root + "wiki", new_window=True); until(lambda: len(browsers()) == 2); time.sleep(1)
    hypr.send_to(next(w.address for w in browsers() if "News" not in w.title), "7"); hypr.go_to("4"); time.sleep(.5)
    began = time.monotonic(); found = web.tabs()
    check("tabs of all windows", sorted((t.title.split(" - ")[0], t.selected, t.window.workspace) for t in found) == [
        ("Garden Wiki", False, "7"), ("Mysuru News", True, "1"), ("Tulip Shop", False, "1"), ("YouTube", True, "7")], began, [t.title for t in found])
    pick = lambda name: next(t for t in web.tabs() if name in t.title)
    for name, place in (("Garden", "7"), ("Tulip", "1"), ("YouTube", "7")):
        tab, began = pick(name), time.monotonic()
        w = web.switch(tab)
        check(f"switch to {name}", name in front() and w.workspace == place, began)
    tab, began = pick("Mysuru"), time.monotonic(); web.close(tab); took = time.monotonic() - began
    until(lambda: len(tabs()) == 3, 1)
    check("close a background tab", sorted(t.title for t in tabs()) == ["Garden Wiki", "Tulip Shop", "YouTube"], time.monotonic() - took)
    quit_all(); started(site, "shop", "news", "wiki")
    tab, began = pick("Mysuru"), time.monotonic()
    try:
        web.close(tab); error = ""
    except RuntimeError as e:
        error = str(e)
    took = time.monotonic() - began
    print("  buttons in tabs:", [(t.title, web._reader()._run(lambda: web._reader().tree._ask([web._name(n) for n in web._reader()._matches(t.node, 43)]))) for t in web.tabs()])
    check("close a tab never looked at", sorted(t.title for t in tabs()) == ["Garden Wiki", "Tulip Shop"], time.monotonic() - took, error)
    browse(site.root + "leave"); until(lambda: any(t.title == "Unsaved" for t in tabs())); time.sleep(1)
    hypr.focus(next(w.address for w in browsers() if "Unsaved" in w.title)); time.sleep(.3)
    e = next(e for e in kit.observe().elements if e.name == "edit"); kit.hands().click(e.x, e.y); time.sleep(.3)
    began = time.monotonic()
    try:
        web.close(pick("Unsaved")); check("a page that asks before closing", False, began, "no error")
    except RuntimeError as error:
        check("a page that asks before closing", "still open" in str(error), began, error)
    for url, about, answer in (("https://en.wikipedia.org/wiki/Mysore", "altitude of the city in metres", "above"),
                               ("https://en.wikipedia.org/wiki/Mysore", "Dasara festival", "Dasara")):
        window = web.go(url).window; time.sleep(2)
        began = time.monotonic(); found = web.read(window, about)
        check(f"read about {about!r}", answer in found, began, found[:300].replace("\n", " / "))
        began = time.monotonic(); check("read it all", len(web.read(window)) > 7000, began)
    subprocess.run(["pkill", "-f", os.environ["ISO"]])


main()
