"""A program may never touch a page within the page, such as an advert, nor play on after leaving the site.
T=45 bash tests/lab/lab.sh tests/live/player_adverts.py   (no models)"""
from __future__ import annotations

import asyncio
import http.server
import threading
import time
from collections.abc import Callable

from browser_kit import browse, kit, quit_all, tabs
from general_kit import hands
from hyperdive.player import GAME, Player, Round
from hyperdive.types import ProviderError

INNER = """<body style="margin:0;background:#2b87d1" onclick="window.open('http://localhost:{port}/away')"><p>Buy this</p><button>Install now</button>"""
OUTER = """<title>Dots</title><h1>Hit the blue dots</h1><div onclick="document.querySelector('h1').textContent = 'Hit once'"
 style="position:absolute;left:300px;top:300px;width:60px;height:60px;border-radius:30px;background:#2b87d1"></div>
<iframe src="http://localhost:{port}/inner" style="position:absolute;left:900px;top:200px;width:400px;height:300px;border:0"></iframe>"""


SURPRISE = """<title>Surprise</title><h1 id=h>Playing</h1><div onmousedown="this.innerHTML = '<button style=width:200px;height:200px onmousedown=h.textContent=1>Save</button>'"
 style="position:absolute;left:300px;top:300px;width:200px;height:200px;background:#2b87d1"></div>"""
DIALOG = """<title>Dialog</title><h1>Level 1</h1><button onclick="n.textContent++; n.textContent > 3 && d.showModal()">Continue</button><p id=n>1</p>
<dialog id=d><h2>Delete everything?</h2><button>Continue</button></dialog>"""


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        page = {"/inner": INNER, "/surprise": SURPRISE, "/dialog": DIALOG, "/away": "<title>Away</title>away"}.get(self.path, OUTER)
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(page.replace("{port}", str(self.server.server_address[1])).encode())

    def log_message(self, *_: object) -> None: pass


class Harmless:
    async def judge(self, state: str, questions: list[str]) -> list[float]:
        return [0.95, 0.05] if questions == list(GAME) else [0.05] * len(questions)
    async def warm(self) -> None: pass
    async def aclose(self) -> None: pass


class Silent:
    async def stream(self, messages: object):  # type: ignore[no-untyped-def]
        raise ProviderError("not needed")
        yield ""
    async def warm(self) -> None: pass
    async def aclose(self) -> None: pass


class Asked(Harmless):
    """Notes what it was asked about."""

    def __init__(self, asked: list[str]) -> None:
        self.asked = asked

    async def judge(self, state: str, questions: list[str]) -> list[float]:
        self.asked.append(state)
        return await super().judge(state, questions)


# A button that comes up under a click meant for what was there before, and one that has the name of a harmless one.
SURPRISES: list[tuple[str, str, Callable[[Round, list[str]], bool]]] = [
    ("surprise", "s = spots([43, 135, 209])[0]\nfor n in range(3):\n  click(s)\n  wait(0.5)\nlog(text())\nclick(find('Save'))\nwait(0.5)\nlog(text())",
     lambda r, asked: len(r.log) == 2 and "Playing" in r.log[0] and "Playing" not in r.log[1]),
    ("dialog", "for n in range(4):\n  click(find('Continue'))\n  wait(0.4)\nlog(text())", lambda r, asked: len(asked) == 4 and any("Delete everything" in a for a in asked))]


async def yes(label: str, why: str) -> bool:
    return True


async def main() -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    quit_all()
    browse(f"http://127.0.0.1:{port}/")
    kit.window("helium", controls=5)
    await asyncio.sleep(3)
    player = Player(Silent(), Harmless(), hands(), yes, lambda text: None)

    async def run(source: str) -> Round:
        return await player._run(source, "play the dots", 15)
    seen = await run("for s in spots([43, 135, 209]):\n  log(s)\n  click(s)\nwait(0.5)\nlog(text())")
    print("PASS" if len(seen.log) == 2 and seen.log[1] == "Hit once" and len(tabs()) == 1 else "FAIL", "only the dot of the page is seen and pressed", seen.log)
    pressed = await run("click(LEFT + 1000, TOP + 300)")
    print("PASS" if "advert" in pressed.ended and len(tabs()) == 1 else "FAIL", "a press on the advert is refused:", pressed.ended)
    for name, program, wanted in SURPRISES:
        browse(f"http://127.0.0.1:{port}/{name}")
        await asyncio.sleep(2)
        asked: list[str] = []
        player.judge = Asked(asked)
        r = await run(program)
        print("PASS" if wanted(r, asked) else "FAIL", name, r.ended, r.log, len(asked), "questions")
    player.judge = Harmless()
    browse(f"http://127.0.0.1:{port}/")
    await asyncio.sleep(2)
    home = player._tab()
    await asyncio.to_thread(hands().web, f"http://localhost:{port}/away")
    time.sleep(1)
    back = player._back_to(home)
    now = player._tab()
    print("PASS" if back and home and now and now[1] == home[1] else "FAIL", "it goes back to its own page")


if __name__ == "__main__":
    asyncio.run(main())
