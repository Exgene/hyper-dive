"""Talking over hyper-dive: real speech both ways through a simulated room (see SPEAKERS, USER, below).

Needs a PipeWire of its own whose microphone hears the sink `lab-user` and, later and quieter, whatever
the default sink plays. Never run it on a real desktop. Arguments: the names of the cases to run.
"""
from __future__ import annotations

import asyncio
import os
import random
import re
import sys
import tempfile
import time
from array import array
from dataclasses import dataclass, field, replace
from pathlib import Path

from hyperdive import core as core_module
from hyperdive.core import Core
from hyperdive.hands import DryHands
from hyperdive.providers import RATE, load_providers
from hyperdive.types import ChatMessage, UiUpdate
from score import Score, online, record

assert os.environ["XDG_RUNTIME_DIR"].startswith("/tmp/"), "only for a private desktop"
USER = "lab-user"
REPLY = ("Kesariya is playing now. After this I will play three more songs by the same singer, and then we can look "
         "for something new together, maybe some older songs from the nineties that you liked last week.")
LONG = " ".join(["The first result is a guide to the history of the railway, with many old photographs. It tells how the "
                 "first train ran from Bombay to Thane, and which bridges had to be built for it.\n",
                 "The second part is about the mountain lines, which are still in use and popular with visitors.\n",
                 "After that it describes how the network was joined together, and what changed for the people who worked "
                 "there, with many letters and reports from that time.\n",
                 "Then come the electric trains, the new stations in the large cities, and the lines under the ground.\n",
                 "The last part looks at the fast corridor that is being built now, what it will cost, and when it opens."])
SONG = ("Tum hi ho, ab tum hi ho, zindagi ab tum hi ho, chain bhi, mera dard bhi, meri aashiqui ab tum hi ho. "
        "Hum tere bin ab reh nahi sakte, tere bina kya wajood mera.")


@dataclass
class Script:
    """A planner that answers at once, or works for a while first, and notes what it was asked."""
    works: float = 0.0
    reply: str = REPLY
    goals: list[str] = field(default_factory=list)

    async def stream(self, messages: list[ChatMessage]):
        goal = messages[-1].content.split("GOAL", 1)[-1][:160].replace("\n", " ")
        self.goals.append(goal)
        if len(self.goals) == 1 and self.works:
            await asyncio.sleep(self.works)
        yield f"done {self.reply}" if not self.works else "done ok"

    async def judge(self, state, questions):
        return [0.0, 1.0, 0.0, 1.0, 0.0] if len(questions) == 5 else [0.0] * len(questions)

    async def warm(self) -> None: ...
    async def aclose(self) -> None: ...


@dataclass
class Seen:
    listening: list[float] = field(default_factory=list)
    requests: list[str] = field(default_factory=list)
    broken: str = ""             # the network or the speech service, which says nothing about us


NO_SERVICE = re.compile(r"unreachable|cannot reach|did not answer|name resolution|\(429\)|\(5\d\d\)", re.IGNORECASE)


async def sound(path: Path, target: str = "", volume: float = 1.0) -> None:
    p = await asyncio.create_subprocess_exec(
        "pw-cat", "-p", "--raw", "--rate", str(RATE), "--channels", "1", "--format", "s16", "--volume", str(volume),
        *(["--target", target] if target else []), str(path))
    try:
        await p.wait()
    finally:
        if p.returncode is None:
            p.kill()


async def case(name: str, ai, voices: dict[str, Path], say: str, after: float, works: float = 0.0,
               music: bool = False, expect: str = "", reply: str = REPLY) -> None:
    """`say` is what the user says `after` seconds into our reply or our work; `expect` a word to be understood."""
    script, seen = Script(works, reply), Seen()

    def show(u: UiUpdate) -> None:
        if u.state == "listening":
            seen.listening.append(time.monotonic())
        if u.state == "thinking" and u.text:
            seen.requests.append(u.text)
        if u.state == "error" and NO_SERVICE.search(u.sub or ""):
            seen.broken = u.sub or ""
    core = Core(replace(ai, planner=script, judge=script, vision=None), DryHands(), show)
    noise = asyncio.create_task(sound(voices["song"], volume=0.6)) if music else None
    if music:
        await asyncio.sleep(1.5)
    core.toggle()
    while not core.typed:
        await asyncio.sleep(0.01)
    core.typed.set_result("play something nice")
    while not (core.voice if not works else script.goals) and not seen.broken:
        await asyncio.sleep(0.005)
    if not works:
        await asyncio.sleep(0.8)  # until the first sound comes out
    voice, busy, spoke_from = core.voice, core.task, time.monotonic()
    await asyncio.sleep(after)
    loud = float(os.environ.get("USER_VOLUME", "1"))
    talk = asyncio.create_task(sound(voices[say], USER, loud)) if say else None
    began = time.monotonic()
    ducked = stopped = None
    ended_before = bool(voice and voice.done())
    while time.monotonic() - began < (works or max(16, len(reply) / 11)):
        now = 1000 * (time.monotonic() - began)
        ducked = ducked or (now if core.saying.gain < 1 else None)
        if voice and voice.done() or works and len(seen.listening) > 1:
            stopped = now
            break
        await asyncio.sleep(0.005)
    cut = bool(voice and voice.cancelled()) if not works else stopped is not None and not (len(script.goals) > 1)
    end = time.monotonic() + (7 if expect else 2.5)
    while time.monotonic() < end and not (expect and len(seen.requests) > 1):
        await asyncio.sleep(0.02)
    second = seen.requests[1] if len(seen.requests) > 1 else ""
    understood = expect in second.lower() if expect else not second
    ok = cut and understood if say not in ("", "clap") else not cut and not second
    if seen.broken or ended_before and say:
        why = seen.broken or f"our voice ended by itself {began - spoke_from:.0f} s in, before the user spoke"
        record(Score(case=name, invalid=why))
        print(f"NO RESULT {name}: {why}", flush=True)
        core.cancel()
        await asyncio.wait({busy}, timeout=4)
        for t in (talk, noise):
            if t:
                t.cancel()
        return
    quiet = round(stopped) if cut and stopped else "-"
    record(Score(case=name, ok=ok, value=quiet if isinstance(quiet, int) else None, unit="ms until silent", note=f"understood {second!r}, stopped {cut}"))
    print(f"{'PASS' if ok else 'FAIL'} {name:26} quieter {ducked and round(ducked)} ms, silent {quiet} ms, "
          f"echo removed {core.mic and core.mic.clean}, understood {second!r}, "
          f"spoke {len(reply)} characters and was watched for {time.monotonic() - began + 0.8:.0f} s", flush=True)
    core.cancel()
    await asyncio.wait({busy}, timeout=4)
    for t in (talk, noise):
        if t:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)


async def main() -> None:
    async def never(*_) -> None:
        await asyncio.Event().wait()
    core_module.watch = never  # there is no keyboard in here
    ai = load_providers()
    folder = Path(tempfile.mkdtemp())
    texts = {"next": "Wait, play the next song instead.", "stop": "Stop.", "weather": "What is the weather tomorrow?",
             "song": SONG}
    voices: dict[str, Path] = {}
    for key, text in texts.items():
        voices[key] = folder / key
        voices[key].write_bytes(b"".join([c async for c in ai.speaker.stream(text)]))
    clap = array("h", (int(random.gauss(0, 9000) * (1 - i / 6000)) for i in range(6000)))
    voices["clap"] = folder / "clap"
    voices["clap"].write_bytes(clap.tobytes())
    cases = {
        "nobody speaks": lambda n: case(n, ai, voices, "", 0),
        "a long answer": lambda n: case(n, ai, voices, "", 0, reply=LONG),
        "over a long answer": lambda n: case(n, ai, voices, "next", 30, reply=LONG, expect="next"),
        "a clap": lambda n: case(n, ai, voices, "clap", 1.5),
        "over our voice": lambda n: case(n, ai, voices, "next", 1.5, expect="next"),
        "at the start": lambda n: case(n, ai, voices, "weather", 0.0, expect="weather"),
        "stop": lambda n: case(n, ai, voices, "stop", 1.5),
        "while it works": lambda n: case(n, ai, voices, "next", 1.0, works=6, expect="next"),
        "music, nobody speaks": lambda n: case(n, ai, voices, "", 0, works=9, music=True),
        "music, over our work": lambda n: case(n, ai, voices, "next", 1.5, works=7, music=True, expect="next"),
        "music, over our voice": lambda n: case(n, ai, voices, "weather", 1.5, music=True, expect="weather"),
    }
    for name in sys.argv[1:] or cases:
        await online()
        try:
            async with asyncio.timeout(80):
                await cases[name](name)
        except Exception as e:
            print(f"NO RESULT {name}: {type(e).__name__}: {e}", flush=True)
            record(Score(case=name, invalid=f"{type(e).__name__}: {e}"))
    await asyncio.gather(*(p.aclose() for p in (ai.transcriber, ai.speaker) if p), return_exceptions=True)


asyncio.run(main())
