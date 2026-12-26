"""A program may never touch a page within the page, such as an advert, nor play on after leaving the site.
T=45 bash tests/lab/lab.sh tests/live/player_adverts.py   (no models)"""
from __future__ import annotations

import asyncio
import http.server
import threading
import time

from browser_kit import browse, kit, quit_all, tabs
from general_kit import hands
from hyperdive.player import GAME, Player, Round
from hyperdive.types import ProviderError

INNER = """<body style="margin:0;background:#2b87d1" onclick="window.open('http://localhost:{port}/away')"><p>Buy this</p><button>Install now</button>"""
OUTER = """<title>Dots</title><h1>Hit the blue dots</h1><div onclick="document.querySelector('h1').textContent = 'Hit once'"
 style="position:absolute;left:300px;top:300px;width:60px;height:60px;border-radius:30px;background:#2b87d1"></div>
<iframe src="http://localhost:{port}/inner" style="position:absolute;left:900px;top:200px;width:400px;height:300px;border:0"></iframe>"""


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        page = {"/inner": INNER, "/away": "<title>Away</title>away"}.get(self.path, OUTER)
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
    home = player._tab()
    await asyncio.to_thread(hands().web, f"http://localhost:{port}/away")
    time.sleep(1)
    back = player._back_to(home)
    now = player._tab()
    print("PASS" if back and home and now and now[1] == home[1] else "FAIL", "it goes back to its own page")


if __name__ == "__main__":
    asyncio.run(main())
