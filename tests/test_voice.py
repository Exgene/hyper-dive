"""Turn-taking with scripted sound and a fake speech provider. No network, no microphone."""
from __future__ import annotations

import asyncio
from hyperdive import ears
import math
from array import array
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest

from hyperdive.types import ProviderError, Transcript
from hyperdive.voice import (CHUNK, Reply, SessionLost, SpeechSession, Turn)

CHUNK_MS = 40


def sound(level: int, ms: int) -> bytes:
    """A buzz whose level is a stand-in for the word being said."""
    return array("h", (int(level * math.sin(i * 0.9) * (1 + 0.5 * math.sin(i / 700))) for i in range(16 * ms))).tobytes()


def silence(ms: int) -> bytes:
    return bytes(32 * ms)


WORDS = {4000: "delete", 8000: "all", 12000: "except", 16000: "photos"}


def spoken(pcm: bytes) -> str:
    """Recognise the buzzes: one word per run of sound."""
    said: list[str] = []
    peak = quiet = 0
    for i in range(0, len(pcm), 640):
        loudest = max(map(abs, array("h", pcm[i:i + 640])))
        quiet = quiet + 1 if loudest < 500 else 0
        peak = max(peak, loudest) if loudest >= 500 else peak
        if peak and quiet == 3:
            said.append(WORDS[min(WORDS, key=lambda w: abs(w * 1.5 - peak))])
            peak = 0
    if peak:
        said.append(WORDS[min(WORDS, key=lambda w: abs(w * 1.5 - peak))])
    return " ".join(said)


def say(*words: int, gap: int = 80) -> bytes:
    return silence(gap).join(sound(w, 240) for w in words)


@dataclass
class FakeSession:
    lose_after: int | None = None   # drop the connection after this many sends
    mute: bool = False
    deaf: bool = False              # hears only noise
    utterances: list[bytes] = field(default_factory=list)
    out: asyncio.Queue[Reply | None] = field(default_factory=asyncio.Queue)
    sends: int = 0
    closed: bool = False

    async def start(self, language: str) -> int:
        self.utterances.append(b"")
        return len(self.utterances) - 1

    async def send(self, pcm: bytes) -> None:
        self.sends += 1
        if self.lose_after is not None and self.sends > self.lose_after:
            raise SessionLost("gone")
        self.utterances[-1] += pcm
        if not self.deaf and (text := spoken(self.utterances[-1])):
            self.out.put_nowait(Reply(len(self.utterances) - 1, "partial", text))

    async def finish(self) -> None:
        if not self.mute:
            text = "" if self.deaf else spoken(self.utterances[-1])
            self.out.put_nowait(Reply(len(self.utterances) - 1, "finished", text))

    async def replies(self) -> AsyncIterator[Reply]:
        while (reply := await self.out.get()) is not None:
            yield reply

    async def close(self) -> None:
        self.closed = True


@dataclass
class FakePool:
    sessions: list[FakeSession]
    returned: list[SpeechSession] = field(default_factory=list)

    async def take(self, language: str) -> SpeechSession:
        return self.sessions.pop(0)

    def give_back(self, session: SpeechSession) -> None:
        self.returned.append(session)


@dataclass
class Clock:
    ms: int = 0


async def play(pcm: bytes, clock: Clock, hold: bool = True) -> AsyncIterator[bytes]:
    for i in range(0, len(pcm), CHUNK):
        await asyncio.sleep(0.0005)
        clock.ms += CHUNK_MS
        yield pcm[i:i + CHUNK]
    if hold:
        await asyncio.sleep(5)


async def hear(pcm: bytes, *sessions: FakeSession, hold: bool = True) -> tuple[list[Transcript], int]:
    clock = Clock()
    turn = Turn(FakePool(list(sessions or [FakeSession()])), play(pcm, clock, hold), "en-IN", 460)
    async with asyncio.timeout(4):
        return [t async for t in turn.run()], clock.ms


@pytest.mark.parametrize("pause", [200, 300, 400])
async def test_mid_sentence_pause_is_not_the_end(pause: int):
    session = FakeSession()
    seen, _ = await hear(silence(400) + say(4000, 8000) + silence(pause) + say(12000, 16000) + silence(2000), session)
    assert seen[-1] == Transcript("final", "delete all except photos")
    assert len(session.utterances) > 1  # it did ask early
    lengths = [len(t.text) for t in seen]
    assert lengths == sorted(lengths)  # the shown text never shrinks


async def test_long_turn_joins_stretches_without_loss(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("hyperdive.voice.RESEND_LIMIT_MS", 500)
    seen, _ = await hear(silence(400) + say(4000, 8000) + silence(320) + say(12000) + silence(320)
                         + say(16000) + silence(2000))
    assert seen[-1] == Transcript("final", "delete all except photos")


@dataclass
class SlowSession(FakeSession):
    """Answers later than the speaker goes on, and falls silent when a single stretch gets long."""
    async def finish(self) -> None:
        at, pcm = len(self.utterances) - 1, self.utterances[-1]

        async def answer():
            await asyncio.sleep(0.01)
            if len(pcm) < 32 * 2500:
                self.out.put_nowait(Reply(at, "finished", spoken(pcm)))
        self.answering = asyncio.create_task(answer())


@pytest.mark.parametrize("gap", [80, 200])  # without a pause, and with breaths too short for an answer
async def test_who_talks_on_and_on_is_heard_to_the_end(monkeypatch: pytest.MonkeyPatch, gap: int):
    for name, value in {"RESEND_LIMIT_MS": 800, "LONGEST_MS": 2000, "CUT_WITHIN_MS": 700, "REPLY_TIMEOUT": 0.5}.items():
        monkeypatch.setattr(f"hyperdive.voice.{name}", value)
    session, said = SlowSession(), [4000, 8000, 12000, 16000] * 8
    pcm = silence(400) + say(*said, gap=gap) + silence(2500)
    seen, _ = await hear(pcm, session)
    assert seen[-1] == Transcript("final", " ".join(["delete all except photos"] * 8))
    assert sum(map(len, session.utterances)) < 4 * len(pcm)


async def test_no_answer_in_time_is_asked_for_again(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("hyperdive.voice.REPLY_TIMEOUT", 0.05)
    seen, _ = await hear(silence(400) + say(4000, 8000) + silence(4000), FakeSession(mute=True), FakeSession())
    assert seen[-1] == Transcript("final", "delete all")


async def test_noise_without_words_keeps_listening():
    session = FakeSession(deaf=True)
    clock = Clock()
    turn = Turn(FakePool([session]), play(silence(400) + sound(4000, 200) + silence(2000), clock, hold=False), "en-IN", 460)
    assert [t async for t in turn.run()] == []
    assert clock.ms >= 2600


async def test_dropped_connection_replays_everything():
    broken, good = FakeSession(lose_after=16), FakeSession()
    seen, _ = await hear(silence(400) + say(4000, 8000, 16000) + silence(2000), broken, good)
    assert seen[-1] == Transcript("final", "delete all photos")
    assert broken.closed


async def test_a_longer_pause_setting_lets_the_user_think():
    pcm = silence(400) + say(4000, 8000) + silence(1000) + say(12000, 16000) + silence(3000)
    turn = Turn(FakePool([FakeSession()]), play(pcm, Clock()), "en-IN", 1200)
    async with asyncio.timeout(8):
        seen = [t async for t in turn.run()]
    assert [t.text for t in seen if t.kind == "final"] == ["delete all except photos"]


async def test_listening_for_an_interruption_goes_on_after_the_provider_failed():
    class Mic:
        now, clean = 0, True
        async def listen(self, since=None):
            for n in range(400):
                await asyncio.sleep(0)
                loud = n % 60 > 20  # words with pauses between them
                yield array("h", [int((9000 if loud else 20) * math.sin(i * (0.3 + 0.4 * (n % 3)))) for i in range(CHUNK // 2)]).tobytes()

    class Fails:
        tries = 0
        async def listen(self, audio, language, pause_ms):
            self.tries += 1
            if self.tries == 1:
                raise ProviderError("the connection was lost")
            yield Transcript("partial", "wait stop please")
    provider = Fails()
    begun = await asyncio.wait_for(ears.interruption(Mic(), provider, "en-IN", ears.Voice(), lambda: False), 10)
    assert provider.tries == 2 and begun >= 0


def test_dont_stop_is_no_stop_however_it_is_written():
    for text in ("Don't stop", "Don’t stop", "Please don’t stop now"):
        assert not ears.asks_to_stop(text)
    assert ears.asks_to_stop("Stop, that’s wrong") and ears.asks_to_stop("इसे बंद करो")


async def test_a_false_alarm_does_not_move_where_the_next_words_begin(monkeypatch):
    mic = ears.Microphone()
    mic.clean = True
    loud = array("h", [int(9000 * math.sin(i * 0.3)) for i in range(CHUNK // 2)]).tobytes()

    async def feed(sound, n):
        for _ in range(n):
            async with mic._more:
                mic._kept.append(sound)
                mic.now += 1
                mic._more.notify_all()
            await asyncio.sleep(0)
    began = []

    async def heard(mic, transcriber, language, start, voice, busy, wanted):
        began.append(start)
        if len(began) == 1:
            await feed(bytes(CHUNK), 60)  # it takes a while to find out that it was no speech
            return False
        return True

    class Detector:
        heard = False
        def feed(self, chunk): self.heard = any(chunk)
    monkeypatch.setattr(ears, "_words", heard)
    monkeypatch.setattr(ears, "SpeechDetector", Detector)
    listening = asyncio.create_task(ears.interruption(mic, None, "en-IN", ears.Voice(), lambda: False))
    await asyncio.sleep(0)
    await feed(bytes(CHUNK), 30)
    await feed(loud, 5)
    await asyncio.sleep(0.05)
    at = mic.now
    await feed(bytes(CHUNK), 20)
    await feed(loud, 5)
    assert await asyncio.wait_for(listening, 2) <= at + 20 < mic.now


def test_only_markup_is_left_unsaid():
    from hyperdive.providers import speakable
    assert speakable("3 < 5 and 7 > 2") == "3 < 5 and 7 > 2"
    assert speakable('Say <break time="1s"/> <b>this</b> now') == "Say this now"


class Device:
    """A keyboard that can be unplugged."""
    def __init__(self, path, name="keyboard"):
        self.path, self.name, self.events = path, name, asyncio.Queue()

    def capabilities(self):
        return {1: [1]}

    async def async_read_loop(self):
        while True:
            if (event := await self.events.get()) is None:
                raise OSError("no such device")
            yield event

    def close(self): pass


async def test_stopping_works_with_what_is_plugged_in_now(monkeypatch):
    import evdev
    from hyperdive import stop as stopping
    plugged = {"a": Device("a")}
    monkeypatch.setattr(evdev, "list_devices", lambda: list(plugged))
    monkeypatch.setattr(evdev, "InputDevice", lambda path: plugged[path])
    monkeypatch.setattr(stopping, "LOOK_AGAIN", 0.02)
    monkeypatch.setattr(stopping, "GONE", 0.1)
    stopped = []
    watch = stopping.StopWatch()
    watching = asyncio.create_task(stopping.watch(watch, lambda: stopped.append(1)))
    await asyncio.sleep(0.03)
    plugged.pop("a").events.put_nowait(None)
    late = plugged["b"] = Device("b")
    await asyncio.sleep(0.2)
    assert not watching.done()
    for _ in range(2):
        late.events.put_nowait(evdev.InputEvent(0, 0, 1, 1, 1))
    await asyncio.wait_for(watching, 1)
    assert stopped and watch.reason == "Esc pressed twice"
    watching = asyncio.create_task(stopping.watch(stopping.StopWatch(), lambda: None))
    await asyncio.sleep(0.03)
    plugged.pop("b").events.put_nowait(None)
    with pytest.raises(RuntimeError, match="emergency stop"):
        await asyncio.wait_for(watching, 1)
