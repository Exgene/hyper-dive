import asyncio
import json
import subprocess
import sys
from dataclasses import replace

import pytest

from hyperdive import core, journal, server
from hyperdive.client import socket_path
from hyperdive.hands import DryHands
from hyperdive.screen import Element, Screen
from hyperdive.types import Providers, Transcript, UiEvent, Window


class Hands(DryHands):
    def __init__(self): self.log = []
    def click(self, x, y, button="left", count=1, held=""): self.log.append((x, y))


class Planner:
    def __init__(self, reply): self.reply = reply
    async def stream(self, messages):
        yield self.reply
    async def warm(self): pass
    async def aclose(self): pass


class Judge(Planner):
    async def judge(self, state, questions):
        met = any("everything the user asked for" in q for q in questions)
        return [0.0, 1.0, 0.0, 1.0, 0.0] if met else [0.0] * len(questions)


class Ear(Planner):
    async def listen(self, audio, language, pause_ms):
        if not self.reply:
            await asyncio.Event().wait()
        yield Transcript("partial", self.reply)
        yield Transcript("final", self.reply)


class Quiet:
    """A microphone in a silent room."""
    clean, now = True, 0
    async def open(self): pass
    async def close(self): pass
    async def listen(self, since=None):
        await asyncio.Event().wait()
        yield b""


class Ui:
    """A UI written from the protocol alone."""
    def __init__(self): self.states = []

    async def attach(self):
        self.r, self.w = await asyncio.open_unix_connection(str(socket_path()))
        self.send("attach")
        return self

    def send(self, event, text=""):
        self.w.write(UiEvent(event=event, text=text).model_dump_json().encode() + b"\n")

    async def until(self, state):
        async with asyncio.timeout(3):
            while True:
                m = json.loads(await self.r.readline())
                if m.get("state"):
                    self.states.append(m["state"])
                    if m["state"] == state:
                        return m


@pytest.fixture
async def start(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    screen = Screen([Window("0x1", "app", "t", 1, 0, 0, 9, 9, active=True)],
                    [Element(1, "button", "Open", 10, 20), Element(2, "button", "Send", 30, 40)])
    monkeypatch.setattr(core.hypr, "active_address", lambda: "0x1")
    clicks = []  # every click changes the title, as in an app that reacts
    monkeypatch.setattr(core, "observe", lambda *_: replace(screen, windows=[
        replace(screen.windows[0], title=f"after {len(clicks)}")]))

    async def never(*_): await asyncio.Event().wait()
    monkeypatch.setattr(core, "watch", never)
    monkeypatch.setattr(core, "Microphone", Quiet)
    tasks = []

    async def go(plan="click 1\ndone ok", heard="open it"):
        hands = Hands()
        hands.log = clicks
        s = server.Server(Providers(Planner(plan), Judge(""), Ear(heard), None), hands)
        ready = asyncio.Event()
        tasks.append(asyncio.create_task(s.run(ready)))
        await asyncio.wait_for(ready.wait(), 3)
        return s, hands
    yield go
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_voice_request_through_the_socket(start):
    _, hands = await start()
    ui = await Ui().attach()
    await ui.until("hidden")
    ui.send("toggle")
    assert (await ui.until("done"))["text"] == "ok"
    assert hands.log == [(10, 20)] and ui.states[1:3] == ["listening", "thinking"]


async def test_typed_request(start):
    _, hands = await start(heard="")
    ui = await Ui().attach()
    ui.send("toggle")
    await ui.until("listening")
    ui.send("typing")
    ui.send("submit", "open it")
    await ui.until("done")
    assert hands.log == [(10, 20)]


async def test_every_ui_sees_it_and_a_late_one_catches_up(start):
    _, hands = await start("click 2\ndone ok")
    a = await Ui().attach()
    a.send("toggle")
    await a.until("confirm")
    b = await Ui().attach()
    assert "Send" in (await b.until("confirm"))["text"]
    assert hands.log == []
    b.send("allow")
    await a.until("done")
    assert hands.log == [(30, 40)]


async def test_losing_the_last_ui_stops_the_task(start):
    s, hands = await start("click 2\ndone ok")
    ui = await Ui().attach()
    ui.send("toggle")
    await ui.until("confirm")
    ui.w.close()
    await asyncio.wait({s.core.task}, timeout=3)
    assert s.core.task.done() and hands.log == []


async def test_only_an_attached_ui_can_approve(start):
    s, hands = await start("click 2\ndone ok")
    ui = await Ui().attach()
    ui.send("toggle")
    await ui.until("confirm")
    _, w = await asyncio.open_unix_connection(str(socket_path()))
    w.write(b'{"event":"allow"}\nnot json\n')
    await asyncio.sleep(0.1)
    assert hands.log == [] and not s.core.task.done()
    w.close()


async def test_hotkey_waits_for_a_ui_that_is_still_starting(start):
    s, _ = await start(heard="")
    _, w = await asyncio.open_unix_connection(str(socket_path()))
    w.write(b'{"event":"toggle"}\n')
    await asyncio.sleep(0.05)
    assert s.core.task is None              # nothing starts without a UI
    ui = await Ui().attach()
    await ui.until("listening")
    w.close()


async def test_socket_is_private(start):
    await start()
    assert socket_path().stat().st_mode & 0o077 == 0


def test_core_and_ui_do_not_load_each_other():
    def loaded(module):
        code = f"import sys, hyperdive.{module}; print(*(m for m in sys.modules if m.startswith('hyperdive.')))"
        return set(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                                  check=True).stdout.split())
    assert not loaded("server") & {"hyperdive.ui", "hyperdive.shaders"}
    assert not loaded("client") & {"hyperdive.core", "hyperdive.agent", "hyperdive.providers", "hyperdive.hands"}


async def test_conversation_continues_and_remembers(start):
    s, hands = await start(heard="")
    seen = []
    plan = s.core.ai.planner.stream

    def spy(messages):
        seen.append(messages)
        return plan(messages)
    s.core.ai.planner.stream = spy
    ui = await Ui().attach()
    ui.send("toggle")
    first = await ui.until("listening")
    assert first["grab"] is True
    ui.send("typing"); ui.send("submit", "open it")
    await ui.until("done")
    again = await ui.until("listening")
    assert again["grab"] is False and again["sub"] == "ok"   # the user keeps their keyboard
    ui.send("typing"); ui.send("submit", "once more")
    await ui.until("done")
    assert "user: open it" in seen[-1][1].content and len(hands.log) == 2


async def test_follow_up_can_be_turned_off_and_silence_closes(start, monkeypatch):
    monkeypatch.setenv("HYPERDIVE_FOLLOW_UP_SECONDS", "0")
    monkeypatch.setenv("HYPERDIVE_RESULT_SECONDS", "1")
    await start()
    ui = await Ui().attach()
    ui.send("toggle")
    await ui.until("done")
    await ui.until("hidden")
    assert ui.states.count("listening") == 1


async def test_bad_setting_is_shown_not_fatal(start, tmp_path):
    (tmp_path / "hyper-dive").mkdir()
    (tmp_path / "hyper-dive/config.toml").write_text("pause_ms = 5\n")
    await start()
    ui = await Ui().attach()
    ui.send("toggle")
    assert "pause_ms" in (await ui.until("error"))["sub"]


async def test_long_answers_are_said_to_the_end_and_never_over_each_other(start, monkeypatch):
    said, sounding = [], 0

    class Mouth(Planner):
        async def stream(self, text):
            assert len(text) <= 500  # what a voice takes at once
            said.append(text)
            yield b"\0\0"

    async def play(audio, **_):
        nonlocal sounding
        sounding += 1
        assert sounding == 1
        async for _ in audio:
            await asyncio.sleep(0.02)
        sounding -= 1
    monkeypatch.setattr(core, "play", play)
    lines = [f"Part {n} of the answer has several words in it, as answers do" for n in "abcdefghijklmnopqrstuvwxyz"]
    s, _ = await start(plan="click 1\nsay One moment.\ndone " + "\n".join(lines))
    s.core.ai = replace(s.core.ai, speaker=Mouth(""))
    ui = await Ui().attach()
    ui.send("toggle")
    assert (await ui.until("done"))["text"] == "\n".join(lines)
    async with asyncio.timeout(3):
        while not said or "Part z" not in said[-1]:
            await asyncio.sleep(0.01)
    assert said[0] == "One moment." and " ".join(said[1:]) == ". ".join(lines)


async def test_the_next_request_knows_what_was_done_and_okay_is_none(start, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HYPERDIVE_KEEP_LOG", "true")
    s, hands = await start()
    asked = []

    class Speaks(Ear):
        said = iter(["open it", "Okay, thank you.", "and what now"])
        async def listen(self, audio, language, pause_ms):
            if not (text := next(self.said, "")):
                await asyncio.Event().wait()
            yield Transcript("final", text)

    class Notes(Planner):
        async def stream(self, messages):
            asked.append(messages[-1].content)
            yield "click 1\ndone ok" if len(asked) == 1 else "done nothing"
    s.core.ai = replace(s.core.ai, transcriber=Speaks(""), planner=Notes(""))
    ui = await Ui().attach()
    ui.send("toggle")
    async with asyncio.timeout(12):
        while len(asked) < 2:
            await asyncio.sleep(0.05)
    assert len(hands.log) == 1 and "GOAL: and what now" in asked[-1] and "done for it: click “Open” →" in asked[-1]
    kept = journal.told()
    assert "open it  (spoken)" in kept and "act         click “Open”" in kept and "not taken as a request" in kept
    assert oct(next(journal.folder().glob("*.jsonl")).stat().st_mode)[-3:] == "600"
