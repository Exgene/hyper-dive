"""Targets that jump elsewhere when hit: a program must never aim at the picture or read the words from before its last click.
T=60 bash tests/lab/lab.sh tests/live/player_targets.py   (no models)"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from browser_kit import browse, kit, quit_all
from general_kit import hands
from hyperdive.player import Player
from player_adverts import Harmless, Silent, yes

PAGE = """<title>Targets</title><body style="background:#2b87d1;margin:0;color:#fff"><div id=b style="height:500px;position:relative"></div><script>
let left = 31, missed = 0; b.onmousedown = () => missed++;
function next() { const say = left > 30 ? 'Hit the target to begin' : left ? 'Remaining ' + left : 'Finished, missed ' + missed;
 b.innerHTML = '<h1>' + say + '</h1>'; if (!left) return; const d = document.createElement('div');
 d.style = `position:absolute;width:90px;height:90px;border-radius:45px;background:#95c3e8;left:${100 + Math.random() * (innerWidth - 300)}px;top:${80 + Math.random() * 300}px`;
 d.onmousedown = e => { e.stopPropagation(); left--; next() }; b.append(d) }
next()</script>"""

AIM = "s = spots([149, 195, 232], near=40, smallest=30)[0]\n"
PROGRAMS = {
    "by picture": f"for n in range(31):\n  {AIM}  click(s)\n",
    "by waiting": f"for n in range(31):\n  {AIM}  click(s.x, s.y)\n  wait_change(s.x, s.y, 2)\n",
    "by words": f"click(spots([149, 195, 232], near=40, smallest=30)[0])\nwhile 'Remaining' in text():\n  {AIM}  click(s)\n"}


async def main() -> None:
    page = Path(os.environ.get("TMPDIR", "/tmp")) / "targets.html"
    page.write_text(PAGE)
    quit_all()
    browse(f"file://{page}")
    kit.window("helium", controls=5)
    await asyncio.sleep(2)
    for name, program in PROGRAMS.items():
        r = await Player(Silent(), Harmless(), hands(), yes, lambda text: None)._run(program, "hit the targets", 15, fresh=True)
        print("PASS" if "Finished" in r.page else "FAIL", name, "|", r.page[:120], "|", r.ended[:200])
        if "Finished" not in r.page:
            print("\n".join(r.story[-20:]))


if __name__ == "__main__":
    asyncio.run(main())
