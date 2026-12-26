"""Memory games of our own, so the right answer is known: squares that light up together or one after another and often the
same one twice, lives that appear and stay, squares that light up when clicked, a page that lights up as a whole after each level. T=50 bash tests/lab/lab.sh tests/live/player_flashes.py   (no models)"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from browser_kit import browse, kit, quit_all
from general_kit import hands
from hyperdive.player import Player
from player_adverts import Harmless, Silent, yes

PAGE = """<title>Lights</title><body style="background:#2b87d1;margin:0;color:#fff"><h1>Level <b id=l>0</b></h1><h1 id=t style="position:absolute;left:500px;top:190px;font-size:64px;margin:0;white-space:nowrap">Lights that flash here</h1><p id=w></p><button onclick="go()">Start</button><div id=v></div><div id=o style="position:absolute;inset:0;background:#35a1ea;opacity:0;pointer-events:none"></div>
<div id=g style="display:grid;grid-template-columns:repeat(4,100px);gap:10px;margin:40px 500px"></div><script>
const order = location.hash == '#order', all = [...Array(16)].map((_, i) => { const d = document.createElement('div');
 d.style = 'height:100px;border-radius:8px;background:#2573c1;transition:background .15s'; d.onclick = () => hit(i); g.append(d); return d });
let level = 0, want = [], got = [], open = false; const on = i => all[i].style.background = '#fff', off = i => all[i].style.background = '#2573c1';
const later = (f, t) => setTimeout(f, t);
function go() { t.remove(); v.innerHTML = '<i style="display:inline-block;width:30px;height:30px;margin:5px;background:#fff"></i>'.repeat(3); next() }
function next() { level++; l.textContent = level; got = []; open = false; all.forEach((_, i) => off(i));
 if (order) want.push(level % 3 ? 5 : Math.floor(Math.random() * 16)); else { want = []; while (want.length < level + 2) { const i = Math.floor(Math.random() * 16); want.includes(i) || want.push(i) } }
 if (order) want.forEach((i, n) => { later(() => on(i), 700 + n * 500); later(() => off(i), 975 + n * 500) });
 else { later(() => want.forEach(on), 700); later(() => want.forEach(off), 1700) }
 later(() => open = true, order ? 700 + want.length * 500 : 1900) }
function hit(i) { if (!open) { w.textContent = 'TOO EARLY'; return } got.push(i); on(i); if (order) later(() => off(i), 200);
 if (order ? want[got.length - 1] != i : !want.includes(i)) { w.textContent = 'WRONG at level ' + level; open = false; return }
 if (got.length == want.length) { open = false; o.animate([{opacity: 0}, {opacity: 1}, {opacity: 0}], 350); later(next, 500) } }
</script>"""

PROGRAM = """click(find("Start", "button"))
while left() > 3:
  seen = flashes()
  if not seen: break
  for s in seen:
    click(s)
    wait(0.08)
log(text())
result(text())"""


async def main() -> None:
    page = Path(os.environ.get("TMPDIR", "/tmp")) / "lights.html"
    page.write_text(PAGE)
    for kind in ("together", "order"):
        quit_all()
        browse(f"file://{page}#{kind}")
        kit.window("helium", controls=5)
        await asyncio.sleep(2)
        r = await Player(Silent(), Harmless(), hands(), yes, lambda text: None)._run(PROGRAM, "play the lights", 22)
        level = int(next((w for w in r.page.replace("/", " ").split() if w.isdigit()), 0))
        good = level >= (5 if kind == "together" else 4) and "WRONG" not in r.page and "EARLY" not in r.page
        print("PASS" if good else "FAIL", kind, "reached level", level, "|", r.page[:120], "|", r.ended[:200])
        if not good:
            print("\n".join(r.story[-25:]))


if __name__ == "__main__":
    asyncio.run(main())
