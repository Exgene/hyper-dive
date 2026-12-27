"""The microphone, and deciding on this machine when the user has finished speaking.

A short pause already asks the speech provider for the finished text, so it is in hand when the
full pause has passed. If the user carries on instead, everything said so far is sent again as
one new utterance, which a provider reads much faster than real time. The final text of a short
request therefore comes from a single pass over it, and no word is lost or doubled at a join.
Who speaks for long without stopping is not sent again from the start at every breath: what was
said up to a pause is kept as text, and only what follows is sent.
"""
from __future__ import annotations

import asyncio
import math
import re
from array import array
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from .types import ProviderError, Transcript

RATE = 16000
CHUNK = 1280  # 40 ms of 16 kHz mono PCM16
FRAME_MS = 20
_FRAME = 2 * RATE * FRAME_MS // 1000
BYTES_PER_MS = 2 * RATE // 1000

FLUSH_MS = 160          # pause after which the text so far is requested
MASKED_EXTRA_MS = 200   # wait longer when noise hides the weak edges of words
STALE_EXTRA_MS = 340    # and longer still when it is too loud to hear pauses: words arrive late
WORDLESS_MS = 5000      # sound kept while no words have been recognised
RESEND_LIMIT_MS = 8_000     # longer stretches are kept as text instead of being sent again
LONGEST_MS = 14_000         # who does not pause for so long is cut at the quietest moment: Sarvam divides at 19 s by itself, and counts on
CUT_WITHIN_MS = 3000        # looked for in the last seconds
LEAD_IN_MS = 300
REPLY_TIMEOUT = 6.0


async def microphone(source: str = "") -> AsyncIterator[bytes]:
    # The default source is the microphone, never what the speakers are playing.
    # pw-record buffers 100 ms unless told otherwise.
    proc = await asyncio.create_subprocess_exec(
        "pw-record", "--latency", "20ms", "--rate", str(RATE), "--channels", "1", "--format", "s16", "--raw",
        *(["--target", source] if source else []), "-",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    assert proc.stdout is not None
    try:
        while True:
            yield await proc.stdout.readexactly(CHUNK)
    except asyncio.IncompleteReadError:
        raise RuntimeError("microphone capture stopped (pw-record exited)") from None
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()


def _decibels(samples: array[int]) -> float:
    return 20 * math.log10(math.sqrt(sum(s * s for s in samples) / max(1, len(samples))) + 1)


def loudness(chunk: bytes) -> float:
    """0..1 on a decibel scale, for the orb."""
    return max(0.0, min(1.0, (_decibels(array("h", chunk)) - 38) / 38))


async def tap_levels(audio: AsyncIterator[bytes], on_level: Callable[[float], None]) -> AsyncIterator[bytes]:
    """Pass audio through unchanged, reporting the loudness of each chunk."""
    async for chunk in audio:
        on_level(loudness(chunk))
        yield chunk


def crisp_decibels(samples: array[int]) -> float:
    """Level with the low frequencies turned down: fans and hum sit there, and they hide the
    weak "s" and "k" sounds that begin and end words."""
    return _decibels(array("i", (b - a * 15 // 16 for a, b in zip(samples, samples[1:]))))


class SpeechDetector:
    """Tells speech from background by loudness above an adapting noise floor.

    It errs towards "still speaking": an unknown room is assumed quiet until its sound proves
    otherwise, because ending early would cut a sentence in half.
    """
    MARGIN_DB = 7.0         # above the noise floor
    BELOW_PEAK_DB = 36.0    # room echo and breath this far below the voice are not speech
    CLEAR_DB = 26.0         # weak consonants are this far below the loudest vowels
    QUIET_ROOM_DB = 22.0    # assumed noise floor before anything is known
    ONSET_FRAMES = 3        # a shorter sound is a click, not a voice
    RESUME_FRAMES = 2       # but mid-sentence, trust shorter sounds
    SMOOTH_FRAMES = 5
    FLOOR_FRAMES = 4000 // FRAME_MS
    # A level this even for this long is a machine, not a voice, unless it is as loud as one.
    STEADY_FRAMES = 300 // FRAME_MS
    STEADY_SPREAD_DB = 5.0
    STEADY_BELOW_PEAK_DB = 15.0
    STEADY_ALWAYS_DB = 45.0

    def __init__(self) -> None:
        self.heard = False      # a voice has been heard
        self.silence_ms = 0     # since the voice was last heard
        self.masked = False     # background is loud enough to hide weak sounds, so pauses look longer
        self._known = False     # the noise floor was measured, not assumed
        self._run = 0           # consecutive loud frames up to now
        self._peak = 0.0
        self._recent: deque[float] = deque(maxlen=self.STEADY_FRAMES)
        self._smooth: deque[float] = deque(maxlen=self.FLOOR_FRAMES)
        self._rest = b""

    @property
    def quiet_now(self) -> bool:
        """False while a sound that may turn out to be speech is in progress."""
        return self._run == 0

    def forget(self) -> None:
        """What was heard turned out not to be speech."""
        self.heard = False

    def feed(self, chunk: bytes) -> None:
        data = self._rest + chunk
        whole = len(data) - len(data) % _FRAME
        self._rest = data[whole:]
        for i in range(0, whole, _FRAME):
            self._frame(crisp_decibels(array("h", data[i:i + _FRAME])))

    def _frame(self, level: float) -> None:
        self._recent.append(level)
        last = list(self._recent)[-self.SMOOTH_FRAMES:]
        if len(last) == self.SMOOTH_FRAMES:
            self._smooth.append(sum(last) / self.SMOOTH_FRAMES)
        self.silence_ms += FRAME_MS
        if not self._known:
            self._learn_room()
        floor = min(self._smooth, default=self.QUIET_ROOM_DB)
        if not self._known:
            floor = min(floor, self.QUIET_ROOM_DB)
        self.masked = floor + self.MARGIN_DB > self._peak - self.CLEAR_DB
        if level > max(floor + self.MARGIN_DB, self._peak - self.BELOW_PEAK_DB):
            self._run += 1
            if self._run >= (self.RESUME_FRAMES if self.heard else self.ONSET_FRAMES):
                self.heard = True
                self.silence_ms = 0
                self._peak = max(self._peak, level)
        else:
            self._run = 0

    def _learn_room(self) -> None:
        if len(self._smooth) == self.FLOOR_FRAMES:
            self._known = True
            return
        loudest = max(self._recent)
        if (len(self._recent) < self.STEADY_FRAMES or loudest - min(self._recent) > self.STEADY_SPREAD_DB
                or loudest > max(self._peak - self.STEADY_BELOW_PEAK_DB, self.STEADY_ALWAYS_DB)):
            return
        self._known = True
        if self._peak < loudest + self.MARGIN_DB:  # what seemed a voice was only the room
            self.heard, self._peak = False, 0.0
        self.silence_ms = max(self.silence_ms, self.STEADY_FRAMES * FRAME_MS)


def quietest(pcm: bytes | bytearray, after: int) -> int:
    """Where to cut, in bytes: the middle of the quietest 100 ms."""
    start = max(0, after) // _FRAME * _FRAME
    levels = [_decibels(array("h", bytes(pcm[i:i + _FRAME]))) for i in range(start, len(pcm) - _FRAME + 1, _FRAME)]
    least = min(range(2, len(levels) - 2), key=lambda i: sum(levels[i - 2:i + 3]), default=len(levels))
    return start + least * _FRAME


class SessionLost(Exception):
    """The connection dropped; a new one may work."""


@dataclass(frozen=True)
class Reply:
    utterance: int
    kind: Literal["partial", "finished"]
    text: str


class SpeechSession(Protocol):
    """A provider connection that turns utterances into text. Any method may raise SessionLost."""
    async def start(self, language: str) -> int:
        """Begin a new utterance, dropping any unfinished one. Returns its number for replies."""
        ...
    async def send(self, pcm: bytes) -> None: ...
    async def finish(self) -> None:
        """Ask for the text of everything sent since start; answered by one "finished" reply."""
        ...
    def replies(self) -> AsyncIterator[Reply]:
        """Until the connection ends. Raises ProviderError if trying again is pointless."""
        ...
    async def close(self) -> None: ...


class SessionPool(Protocol):
    async def take(self, language: str) -> SpeechSession: ...
    def give_back(self, session: SpeechSession) -> None: ...


@dataclass(frozen=True)
class _Received:
    session: SpeechSession
    reply: Reply | SessionLost | ProviderError


@dataclass(frozen=True)
class _AudioEnd:
    error: Exception | None = None


_Input = bytes | _Received | _AudioEnd


def _letters(text: str) -> str:
    return re.sub(r"[\s.,!?\u0964]+", "", text)


class Turn:
    """One spoken request: audio in, partial texts and then one final text out."""

    def __init__(self, pool: SessionPool, audio: AsyncIterator[bytes], language: str, pause_ms: int) -> None:
        self._pool, self._source, self._language = pool, audio, language
        self._pause_ms, self._stale_ms = pause_ms, pause_ms + STALE_EXTRA_MS
        self._inputs: asyncio.Queue[_Input] = asyncio.Queue()
        self._detector = SpeechDetector()
        self._session: SpeechSession | None = None
        self._reader: asyncio.Task[None] | None = None
        self._refusal: ProviderError | None = None
        self._retried = False
        self._utterance = -1
        self._audio = bytearray()    # of the current utterance, kept so it can be sent again
        self._kept = ""              # text of earlier stretches of a very long turn
        self._audio_ended = False
        self._asked_at: int | None = None   # length of the audio the requested text covers
        self._deadline: float | None = None # when the requested text is overdue
        self._reply: str | None = None      # the requested text
        self._shown = ""
        self._longest = 0            # most text recognised so far, in letters
        self._unchanged_ms = 0       # audio since that grew
        self._went_on = False        # the user spoke on while the text of a long stretch was awaited
        self._stale = False          # asked because the words stopped, not because of a pause

    async def run(self) -> AsyncIterator[Transcript]:
        # Recording starts before the connection is up, so the first words are not lost.
        recorder = asyncio.create_task(self._record())
        try:
            await self._open()
            while True:
                try:
                    async with asyncio.timeout_at(self._deadline):
                        item = await self._inputs.get()
                except TimeoutError:
                    if self._retried:
                        raise ProviderError("speech recognition did not answer in time") from None
                    await self._reopen(SessionLost("no answer in time"))
                    continue
                try:
                    if isinstance(item, bytes):
                        await self._on_audio(item)
                    elif isinstance(item, _AudioEnd):
                        await self._on_audio_end(item)
                    elif item.session is self._session:
                        if isinstance(item.reply, Exception):
                            raise item.reply
                        if update := await self._on_reply(item.reply):
                            yield update
                except SessionLost as e:
                    await self._reopen(e)
                if (final := self._final()) is not None:
                    await self._release()
                    if final:
                        yield Transcript("final", final)
                    return
        finally:
            tasks = [t for t in (recorder, self._reader) if t]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self._session:
                await self._session.close()

    async def _record(self) -> None:
        try:
            async for chunk in self._source:
                self._inputs.put_nowait(chunk)
        except Exception as e:
            self._inputs.put_nowait(_AudioEnd(e))
        else:
            self._inputs.put_nowait(_AudioEnd())

    async def _read(self, session: SpeechSession) -> None:
        try:
            async for reply in session.replies():
                self._inputs.put_nowait(_Received(session, reply))
            self._inputs.put_nowait(_Received(session, SessionLost("connection closed")))
        except (SessionLost, ProviderError) as e:
            if isinstance(e, ProviderError):
                self._refusal = e
            self._inputs.put_nowait(_Received(session, e))

    async def _open(self) -> None:
        self._session = await self._pool.take(self._language)
        self._reader = asyncio.create_task(self._read(self._session))
        try:
            await self._begin()
        except SessionLost as e:
            await self._reopen(e)

    async def _reopen(self, reason: SessionLost) -> None:
        """A dropped connection loses nothing: the audio is still here."""
        if self._reader:  # a failed send may only be the echo of a refusal still being read
            await asyncio.wait({self._reader}, timeout=0.2)
        if self._refusal:
            raise self._refusal
        if self._retried:
            raise ProviderError(f"speech recognition stopped: {reason}") from reason
        self._retried = True
        if self._reader:
            self._reader.cancel()
        if self._session:
            old, self._session = self._session, None
            await old.close()
        asked = self._asked_at is not None
        await self._open()
        if asked:
            try:
                await self._ask(stale=self._stale)
            except SessionLost as e:
                await self._reopen(e)

    async def _begin(self) -> None:
        """Start an utterance with all the audio held so far."""
        assert self._session
        self._asked_at = self._deadline = self._reply = None
        self._went_on = False
        self._utterance = await self._session.start(self._language)
        if self._audio:
            await self._session.send(bytes(self._audio))

    async def _ask(self, stale: bool = False) -> None:
        assert self._session
        self._stale = stale
        self._asked_at = len(self._audio)
        self._deadline = asyncio.get_running_loop().time() + REPLY_TIMEOUT
        await self._session.finish()

    async def _on_audio(self, chunk: bytes) -> None:
        assert self._session
        self._audio += chunk
        self._detector.feed(chunk)
        self._unchanged_ms += len(chunk) // BYTES_PER_MS
        if self._asked_at is None:
            await self._session.send(chunk)
            if not self._longest:
                del self._audio[:-WORDLESS_MS * BYTES_PER_MS]
            if self._detector.heard and self._detector.quiet_now and self._detector.silence_ms >= FLUSH_MS:
                await self._ask()
            elif self._longest and self._unchanged_ms >= self._stale_ms:
                await self._ask(stale=True)
            elif self._longest and len(self._audio) >= LONGEST_MS * BYTES_PER_MS:
                await self._cut()
        elif not self._stale and self._detector.silence_ms < FLUSH_MS:
            if self._reply is None and self._long():
                self._went_on = True  # its text is on the way; what is said meanwhile is held here
            else:
                await self._resume()

    async def _cut(self) -> None:
        """Ask for the text up to the quietest moment just now, and hold what follows until it is here."""
        assert self._session
        at = quietest(self._audio, len(self._audio) - CUT_WITHIN_MS * BYTES_PER_MS)
        await self._session.finish()  # or the provider would add what comes now to it
        self._utterance = await self._session.start(self._language)
        await self._session.send(bytes(self._audio[:at]))
        await self._ask()
        self._asked_at, self._went_on = at, True

    def _long(self) -> bool:
        return self._asked_at is not None and self._asked_at > RESEND_LIMIT_MS * BYTES_PER_MS

    async def _resume(self) -> None:
        assert self._asked_at is not None
        if self._reply is not None and self._long():
            self._kept = self._joined(self._reply)
            del self._audio[:self._asked_at]
            self._longest, self._unchanged_ms = len(_letters(self._kept)), 0  # what was recognised beyond the cut comes again
            self._retried = False  # a new stretch, which may lose its connection as well
        await self._begin()

    async def _on_audio_end(self, end: _AudioEnd) -> None:
        if end.error:
            raise end.error
        self._audio_ended = True
        if self._asked_at is not None and self._asked_at < len(self._audio) and not self._went_on:
            await self._begin()
        if self._asked_at is None:
            await self._ask()

    async def _on_reply(self, reply: Reply) -> Transcript | None:
        if reply.utterance != self._utterance:
            return None  # that audio has since been sent again
        if reply.kind == "finished":
            return await self._on_finished(reply.text.strip()) if self._asked_at is not None else None
        if self._reply is not None:
            return None
        self._note_growth(reply.text)
        text = self._joined(reply.text)
        # After a resend the text grows from nothing again; do not show that.
        if not self._detector.heard or len(text) <= len(self._shown):
            return None
        self._shown = text
        return Transcript("partial", text)

    async def _on_finished(self, words: str) -> Transcript | None:
        self._deadline = None
        if self._audio_ended:
            self._reply = words
            if self._went_on:
                await self._resume()
                await self._ask()
            return None
        if not words and not self._kept:
            # A noise, not words. Keep only enough sound not to clip a word starting right now.
            del self._audio[:-LEAD_IN_MS * BYTES_PER_MS]
            self._detector.forget()
            self._longest = 0
            await self._begin()
            return None
        if self._note_growth(words) and self._stale:
            await self._begin()  # the words had not stopped, they were only late
            return None
        if self._went_on:
            self._reply = words
            await self._resume()
            return self._show(self._kept)
        self._stale = self._unchanged_ms >= self._stale_ms
        self._reply = words
        text = self._joined(words)
        if text == self._shown or self._final() is not None:
            return None
        self._shown = text
        return Transcript("partial", text)

    def _show(self, text: str) -> Transcript | None:
        if len(text) <= len(self._shown):
            return None
        self._shown = text
        return Transcript("partial", text)

    def _note_growth(self, text: str) -> bool:
        letters = len(_letters(self._joined(text)))
        if letters <= self._longest:
            return False
        self._longest, self._unchanged_ms = letters, 0
        return True

    def _joined(self, text: str) -> str:
        return f"{self._kept} {text}".strip()

    def _final(self) -> str | None:
        """The finished text, once it covers everything said and the pause is long enough."""
        if self._reply is None:
            return None
        pause = self._pause_ms + (MASKED_EXTRA_MS if self._detector.masked else 0)
        if (self._audio_ended or self._stale
                or (self._detector.quiet_now and self._detector.silence_ms >= pause)):
            return self._joined(self._reply)
        return None

    async def _release(self) -> None:
        assert self._session and self._reader
        self._reader.cancel()
        await asyncio.gather(self._reader, return_exceptions=True)  # only one may read at a time
        self._pool.give_back(self._session)
        self._session = None
