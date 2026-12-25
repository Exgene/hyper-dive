"""Turn-taking with scripted sound and a fake speech provider. No network, no microphone."""
from __future__ import annotations

import asyncio
import math
from array import array
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest
from websockets.asyncio.server import ServerConnection, serve

from hyperdive.providers import sarvam_stt
from hyperdive.providers.sarvam_stt import ClientEvent, SarvamTranscriber, ServerEvent
from hyperdive.types import ProviderError, Transcript
from hyperdive.voice import (CHUNK, Reply, SessionLost, SpeechDetector, SpeechSession, Turn, loudness,
                             tap_levels)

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


async def test_final_comes_right_after_the_full_pause():
    speech = silence(400) + say(4000, 8000)
    seen, at = await hear(speech + silence(2000))
    assert seen[-1] == Transcript("final", "delete all")
    assert [t.kind for t in seen].count("final") == 1
    assert 440 <= at - len(speech) / 32 <= 620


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


async def test_second_drop_is_an_error():
    with pytest.raises(ProviderError):
        await hear(silence(400) + say(4000) + silence(2000), FakeSession(lose_after=5), FakeSession(lose_after=0))


async def test_no_answer_is_an_error(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("hyperdive.voice.REPLY_TIMEOUT", 0.05)
    session = FakeSession(mute=True)
    with pytest.raises(ProviderError):
        await hear(say(4000) + silence(4000), session)
    assert session.closed


async def test_end_of_audio_ends_the_turn():
    seen, _ = await hear(silence(400) + say(4000, 8000), hold=False)
    assert seen[-1] == Transcript("final", "delete all")


async def test_ends_when_words_stop_under_noise_too_loud_to_hear_pauses():
    # Bursts keep the detector busy, and the fake recogniser ignores anything this quiet.
    babble = (sound(300, 120) + silence(40)) * 25
    seen, at = await hear(silence(400) + say(4000, 8000) + babble)
    assert seen[-1] == Transcript("final", "delete all")
    assert at < 400 + 560 + 1600


async def test_microphone_failure_is_passed_on():
    async def broken() -> AsyncIterator[bytes]:
        yield silence(40)
        raise RuntimeError("microphone capture stopped")
    with pytest.raises(RuntimeError, match="microphone"):
        async for _ in Turn(FakePool([FakeSession()]), broken(), "en-IN", 460).run():
            pass


def test_detector_learns_steady_noise_and_ignores_clicks():
    detector = SpeechDetector()
    detector.feed(silence(400) + sound(4000, 20) + silence(400))
    assert not detector.heard
    detector = SpeechDetector()
    hum = array("h", (int(200 * math.sin(i * 0.9)) for i in range(16 * 1000))).tobytes()
    detector.feed(hum)
    assert not detector.heard
    detector.feed(sound(4000, 200))
    assert detector.heard and detector.silence_ms == 0
    detector.feed(hum)
    assert detector.silence_ms >= 900 and detector.masked


async def test_levels_are_tapped():
    levels: list[float] = []
    chunks = [silence(40), sound(9000, 40)]

    async def source() -> AsyncIterator[bytes]:
        for chunk in chunks:
            yield chunk
    assert [c async for c in tap_levels(source(), levels.append)] == chunks
    assert levels == [loudness(c) for c in chunks]
    assert levels[0] == 0.0 < levels[1] <= 1.0


async def test_sarvam_session_is_warmed_reused_and_switches_language(monkeypatch: pytest.MonkeyPatch):
    events: list[ClientEvent] = []
    paths: list[str] = []

    async def server(ws: ServerConnection) -> None:
        assert ws.request
        paths.append(ws.request.path)
        index, pcm = -1, b""
        async for raw in ws:
            if isinstance(raw, bytes):
                assert len(raw) <= 16000
                pcm += raw
                continue
            event = ClientEvent.model_validate_json(raw)
            events.append(event)
            if event.event == "speech_start":
                index, pcm = index + 1, b""
            elif event.event == "flush":
                await ws.send(ServerEvent(event="transcript.final", utterance_idx=index,
                                          text=spoken(pcm)).model_dump_json())

    async with serve(server, "127.0.0.1", 0) as s:
        monkeypatch.setattr(sarvam_stt, "URL", f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}/")
        transcriber = SarvamTranscriber("key", model="some-model")
        await transcriber.warm()
        for _ in range(2):
            pcm = silence(400) + say(4000, 8000) + silence(1500)
            seen = [t async for t in transcriber.listen(play(pcm, Clock()), "hi-IN", 460)]
            assert seen[-1] == Transcript("final", "delete all")
        await transcriber.aclose()
    assert len(paths) == 1 and "model=some-model" in paths[0]
    assert [e.language_code for e in events if e.event == "config.update"] == ["hi-IN"]


async def test_sarvam_refusal_is_an_error(monkeypatch: pytest.MonkeyPatch):
    async def server(ws: ServerConnection) -> None:
        await ws.send(ServerEvent(event="error", code="invalid_subscription_key", message="bad key",
                                  is_fatal=True).model_dump_json())
        await ws.close(1003)

    async with serve(server, "127.0.0.1", 0) as s:
        monkeypatch.setattr(sarvam_stt, "URL", f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}/")
        with pytest.raises(ProviderError, match="bad key"):
            async for _ in SarvamTranscriber("key").listen(play(silence(2000), Clock()), "hi-IN", 460):
                pass


async def test_unreachable_is_an_error(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sarvam_stt, "URL", "ws://127.0.0.1:9/")
    with pytest.raises(ProviderError, match="unreachable"):
        await SarvamTranscriber("key").warm()


async def test_a_longer_pause_setting_lets_the_user_think():
    pcm = silence(400) + say(4000, 8000) + silence(1000) + say(12000, 16000) + silence(3000)
    turn = Turn(FakePool([FakeSession()]), play(pcm, Clock()), "en-IN", 1200)
    async with asyncio.timeout(8):
        seen = [t async for t in turn.run()]
    assert [t.text for t in seen if t.kind == "final"] == ["delete all except photos"]
