"""Does the pointer land in the middle of what was seen in a web page? No AI is used.

    SCREEN=1920x1080 SCALE=1.333333 TEXT_SIZE=1.25 bash tests/lab/lab.sh tests/live/pointer_accuracy.py

Every target is clicked with the pointer, and the page itself says how far from its middle that was.
"""
from __future__ import annotations

import json
import os
import sys
import time

from browser_kit import CLASS, quit_all, show, started
from general_kit import Site, hands, hypr, observe

NEAR = 2.5  # CSS pixels. A browser tells whole pixels only, and the pointer moves in whole ones, so 0 is not possible
TARGETS = "".join(f'<button style="left:{x}%;top:{y}%" aria-label="target {x} {y}">+</button>' for x in (2, 35, 68, 94) for y in (3, 30, 60, 92))
PAGE = """<title>Targets</title><style>body{margin:0;STYLE}#in{position:relative;height:97vh}button{position:absolute;width:26px;height:20px;padding:0}</style>
<div id=in>""" + TARGETS + """</div><script>addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return say('miss',Math.round(e.clientX)+' '+Math.round(e.clientY));
const r=b.getBoundingClientRect();say('hit',JSON.stringify([b.getAttribute('aria-label'),e.clientX-r.x-r.width/2,e.clientY-r.y-r.height/2]))},true)</script>"""
PAGES = {"plain": PAGE.replace("STYLE", ""), "scrolled": PAGE.replace("STYLE", "padding-top:900px"), "zoomed": PAGE.replace("STYLE", "zoom:1.3"),
         "framed": '<title>Framed</title><h1>Outside</h1><iframe src="plain" style="width:90%;height:75vh;margin:20px 5%"></iframe>'}


def check(site: Site, page: str) -> bool:
    show(site.root + page)
    time.sleep(1.2)
    if page == "scrolled":
        window = next(w for w in hypr.windows() if w.active)
        hands().point(window.x + window.width // 2, window.y + window.height // 2)
        hands().scroll("down", 20)
        time.sleep(1)
    screen = observe()
    targets = [e for e in screen.elements if e.name.startswith("target") and not e.offscreen]
    off: list[tuple[float, float]] = []
    missed: list[str] = []
    for target in targets:
        site.events.clear()
        hands().click(target.x, target.y)
        end = time.monotonic() + 1
        while time.monotonic() < end and not any(e.name in ("hit", "miss") for e in site.events):
            time.sleep(0.01)
        hit = next((json.loads(e.value) for e in site.events if e.name == "hit"), None)
        if hit and hit[0] == target.name:
            off.append((hit[1], hit[2]))
        else:
            missed.append(f"{target.name} → {hit[0] if hit else [e.value for e in site.events if e.name == 'miss'] or 'nothing'}")
    worst = max((max(abs(x), abs(y)) for x, y in off), default=0.0)
    ok = len(targets) >= 8 and not missed and worst <= NEAR
    print(f"{'PASS' if ok else 'FAIL'} {page}: {len(off)} of {len(targets)} hit, at most {worst:.1f} px from the middle; missed {missed[:6]}", flush=True)
    if not ok:
        print("   from the middle, right and down:", " ".join(f"{x:.1f},{y:.1f}" for x, y in off))
    return ok


quit_all()
site = Site(PAGES)
started(site, *PAGES)
good = [check(site, p) for p in (sys.argv[1:] or PAGES)]
print(f"{sum(good)} of {len(good)} pages, {CLASS}, scale {os.environ.get('SCALE', '1')}, text size {os.environ.get('TEXT_SIZE', '1')}")
quit_all()
os._exit(0 if all(good) else 1)
