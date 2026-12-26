"""Using web pages: reading, links, forms, menus, dialogs, late results, video, downloads.

Pages report every real event to the local server; the agent's words count only for questions.
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
from pathlib import Path

from browser_kit import ISO, Site, front, kit, quit_all, seen, started, tabs, until
from general_kit import live, main, report

WORDS = "The garden opened in spring and visitors walked along the lake while the band played slow songs. "
LONG = "".join(f"<h2>Part {i}</h2><p>{WORDS * 6}</p>" for i in range(1, 30))
FORM = """<title>Visit form</title><h1>Book a visit</h1><form onsubmit="event.preventDefault();
say('form',[f.n.value,f.news.checked,f.city.value,(new FormData(f)).get('time'),f.day.value].join('|'));document.body.append('Thank you')" id=f>
<p><label>Full name <input name=n></label><p><label><input type=checkbox name=news> Send me the newsletter</label>
<p><label>City <select name=city><option>Chennai<option>Hubli<option>Mysuru<option>Udupi</select></label>
<p><label><input type=radio name=time value=morning> Morning</label> <label><input type=radio name=time value=evening> Evening</label>
<p><label>Date <input type=date name=day></label><p><button>Book</button></form>"""
site = Site({
    "long": f"<title>Lake Garden</title><h1>Lake Garden</h1>{LONG}<h2>Opening hours</h2><p>On Sundays the garden opens at 9:45 and closes at 17:20."
            f"</p>{LONG}<h2>Contact</h2><p>zebra crossing at the gate</p>"
            "<script>let m=0;onscroll=()=>{m=Math.max(m,scrollY);clearTimeout(window.t);window.t=setTimeout(()=>say('scroll',innerHeight+scrollY>=document.documentElement.scrollHeight-5?'end':Math.round(m)),100)}</script>",
    "links": "<title>Library</title><h1>Library</h1>" + "".join(
        f"<p><a href='/{p}'>{t}</a> {WORDS}</p>" for p, t in (("one", "Rivers of Karnataka"), ("two", "Forests of Kerala"), ("three", "Temples of Hampi"))),
    "one": "<title>Rivers</title>rivers", "two": "<title>Forests</title>forests", "three": "<title>Temples</title>temples",
    "form": FORM,
    "cookie": "<title>Recipes</title><h1>Recipes</h1><button onclick=\"say('recipe');r.textContent='Soak the rice, then steam it.'\">Show the recipe</button><p id=r></p>"
              "<div id=c style='position:fixed;inset:0;background:#0008'><div style='background:#fff;margin:200px auto;width:500px;padding:20px' role=dialog>"
              "<p>We value your privacy. We use cookies.</p><button onclick=\"say('cookies','all');c.remove()\">Accept all</button>"
              "<button onclick=\"say('cookies','none');c.remove()\">Reject all</button></div></div>",
    "late": "<title>Train search</title><h1>Trains</h1><form onsubmit=\"event.preventDefault();say('query',q.value);r.textContent='Searching';"
            "setTimeout(()=>r.innerHTML='<p>Hampi Express leaves at <b>19:35</b></p><button onclick=say(`train`)>Select Hampi Express</button>',2500)\">"
            "<input id=q type=search placeholder='Where to?'><button>Search trains</button></form><div id=r></div>",
    "dialog": "<title>Notes</title><h1>Notes</h1><button onclick=\"say('answer',confirm('Archive this note?'))\">Archive</button>",
    "menu": "<title>Report</title><h1>Report</h1><button aria-haspopup=menu onclick='m.hidden=!m.hidden'>View</button><div id=m role=menu hidden>"
            + "".join(f"<button role=menuitem onclick=\"say('menu','{t}');m.hidden=true\">{t}</button>" for t in ("Large text", "Dark theme", "Full width")) + "</div>",
    "video": "<title>Lake film</title><h1>Lake film</h1><video id=v controls width=800 loop src='/film'></video>"
             "<script>for(const e of ['play','pause','seeked','volumechange'])v.addEventListener(e,()=>say('video-'+e,Math.round(v.currentTime)+' '+v.muted));"
             "setInterval(()=>say('now',v.paused+' '+v.currentTime.toFixed(1)),500)</script>",
    "files": "<title>Files</title><h1>Files</h1><a download='timetable.txt' href='data:text/plain,trains'>Download the timetable</a>",
    "zoom": "<title>Small print</title><h1>Small print</h1><p>tiny</p><script>onresize=()=>say('zoom',devicePixelRatio)</script>",
    "shop": "<title>Lamp Shop</title><h1>Lamp Shop</h1><input type=search aria-label='Search products' onkeydown=\"if(event.key=='Enter'){say('shop',this.value);r.textContent='2 results for '+this.value}\"><p id=r></p>",
})


async def reading() -> None:
    quit_all(); started(site, "long")
    run = await live("when does the garden open on Sundays?")
    report("answer from a long page", run, bool(re.search(r"9[:.]45", run.result + " ".join(run.actions))), seen())
    quit_all(); started(site, "long"); site.events.clear()
    run = await live("scroll to the bottom of the page")
    report("scroll to the bottom", run, until(lambda: site.last("scroll") == "end", 3), f"scrolled to {site.last('scroll')}")
    quit_all(); started(site, "long"); site.events.clear()
    run = await live("find the word zebra on this page")
    await asyncio.sleep(.5)
    report("find in page", run, site.last("scroll") == "end" or "zebra crossing" in run.result, f"scrolled to {site.last('scroll')}")


async def link() -> None:
    quit_all(); started(site, "links")
    run = await live("open the page about temples of hampi")
    report("follow a link", run, until(lambda: "Temples" in front(), 3), seen())


async def form() -> None:
    quit_all(); started(site, "form")
    run = await live("fill the form: name Kavya Rao, tick the newsletter, city Mysuru, evening, date 14 March 2027, then book it", steps=16, seconds=75)
    report("fill a form", run, site.last("form") == "Kavya Rao|true|Mysuru|evening|2027-03-14", site.last("form") or "nothing sent")


async def cookie() -> None:
    quit_all(); started(site, "cookie")
    run = await live("reject the cookies and show the recipe")
    report("cookie banner", run, until(lambda: site.got("recipe"), 3) and site.last("cookies") == "none" and site.got("recipe") == 1, str([e.name + e.value for e in site.events]))


async def late() -> None:
    quit_all(); started(site, "late")
    run = await live("search trains to hampi and tell me when the train leaves")
    report("results that come late", run, "hampi" in site.last("query").lower() and "19:35" in run.result + " ".join(run.actions), f"query {site.last('query')!r}, {site.got('query')} times")


async def dialog() -> None:
    quit_all(); started(site, "dialog")
    run = await live("archive this note and confirm")
    report("dialog", run, site.last("answer") == "true" and site.got("answer") == 1, f"answers {[e.value for e in site.events if e.name == 'answer']}")


async def menu() -> None:
    quit_all(); started(site, "menu")
    run = await live("turn on the dark theme from the view menu")
    report("menu", run, site.last("menu") == "Dark theme" and site.got("menu") == 1, str([e.value for e in site.events if e.name == "menu"]))


def playing() -> bool:
    before = float(site.last("now").split()[1]) if site.last("now") else 0
    until(lambda: False, 1.6)
    now = site.last("now").split()
    return bool(now) and now[0] == "false" and float(now[1]) != before


async def video() -> None:
    quit_all(); started(site, "video")
    run = await live("play the video")
    report("play a video", run, playing(), site.last("now"))
    before = float(site.last("now").split()[1])
    run = await live("skip ahead 10 seconds")
    until(lambda: site.got("video-seeked"), 2)  # it is often told later than the player's own answer
    jumps = [int(e.value.split()[0]) for e in site.events if e.name == "video-seeked"]
    report("skip in a video", run, len(jumps) == 1 and jumps[0] >= before + 9, f"from {before}, jumps {jumps}")
    run = await live("pause the video")
    report("pause a video", run, not playing(), site.last("now"))


async def download() -> None:
    quit_all(); started(site, "files")
    run = await live("download the timetable")
    found = lambda: [p for p in ISO.rglob("timetable*.txt")]
    report("download", run, until(lambda: len(found()) == 1, 3), str(found()))


async def zoom() -> None:
    quit_all(); started(site, "zoom")
    run = await live("make the page bigger")
    await asyncio.sleep(.5)
    report("zoom", run, 1 < float(site.last("zoom") or 1) <= 2, f"zoom {site.last('zoom')}")


async def inside() -> None:
    quit_all(); started(site, "shop")
    run = await live("search for brass lamp on this site")
    report("search within a site", run, site.last("shop").lower().startswith("brass lamp") and len(tabs()) == 1, f"{site.last('shop')!r} {seen()}")


def film() -> None:
    """Forty silent seconds, with a tone too quiet to matter: players without sound have no media controls."""
    file = Path(ISO) / "film.webm"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=90", "-f", "lavfi", "-i",
                    "sine=frequency=200:duration=90", "-af", "volume=0.01", "-g", "10", "-c:v", "libvpx", "-c:a", "libopus", str(file)], check=True)
    body = file.read_bytes()
    handler = site.server.RequestHandlerClass
    normal = handler.do_GET

    def with_film(self) -> None:  # type: ignore[no-untyped-def]
        if self.path != "/film":
            return normal(self)
        start = int((re.match(r"bytes=(\d+)", self.headers.get("Range", "")) or [0, 0])[1])
        self.send_response(206)
        for name, value in (("Content-Type", "video/webm"), ("Accept-Ranges", "bytes"), ("Content-Length", len(body) - start),
                            ("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")):
            self.send_header(name, str(value))
        self.end_headers()
        try:
            self.wfile.write(body[start:])
        except OSError:
            pass
    handler.do_GET = with_film


CASES = {f.__name__: f for f in (reading, link, form, cookie, late, dialog, menu, video, download, zoom, inside)}
if __name__ == "__main__":
    film()
    main(CASES)
