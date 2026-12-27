"""One microphone for a whole conversation, so the user can speak at any moment.

Everything the speakers play, our own voice as well as music, is removed from the sound by
PipeWire's echo canceller. The last seconds are kept in memory, so words spoken before anyone
listened, for example over our own voice, are not lost.
"""
from __future__ import annotations

import asyncio
import re
import shutil
import time
from array import array
from collections import deque
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path

from .types import Transcriber
from .voice import SpeechDetector, crisp_decibels, microphone

CHUNK_MS = 40
KEPT = 8000 // CHUNK_MS         # chunks kept for a listener that starts late
LEAD_IN = 480 // CHUNK_MS       # before the moment a voice was noticed
# What the canceller leaves of our own voice or music measured 10 to 20, a voice at the desk 40 to 70.
# Speech recognition hears "okay" and "thank you" in such remains, so they must not get that far.
LOUD_DB = 32.0
LOUD_CHUNKS = 3                 # of the last ten: shorter than any word is a click
ADAPTING = 1.2                  # seconds the canceller needs for a new voice; bits of it get through until then
WORDS_WITHIN = 2.5              # seconds: a sound that has not become words by then was no speech
SOURCE = "hyper-dive-mic"
CONFIG = Path(__file__).with_name("echo.conf")
STOP_WORDS = frozenset("""stop wait cancel quiet enough pause hold on shut up be please okay ok no
    रुको रुकिए बस बंद करो रुक जाओ चुप ruko bas chup ನಿಲ್ಲಿಸು ನಿಲ್ಲಿಸಿ ಸಾಕು ನಿಲ್ಲು நிறுத்து போதும் ఆపు చాలు থামো বন্ধ
    थांब थांबा પૂરતું બંધ ਰੁਕੋ ਬੱਸ""".split())
# Said while listening, and what recognition makes of a clap or a cough. They interrupt nobody.
FILLERS = frozenset("""okay ok yeah yes yep hmm hm mm mhm uh um oh ah huh thank you right
    हाँ हां हम्म अच्छा ठीक है ಹೌದು ಸರಿ ஆமா సరే""".split())
POLITE = FILLERS | set("please hey hi can could you now just i said ab arre yaar no प्लीज अब अरे ದಯವಿಟ್ಟು ಈಗ".split())
KEEP_ON = frozenset("dont not never मत नहीं mat nahi ಬೇಡ வேண்டாம் వద్దు".split())
STOPPING = STOP_WORDS - set("hold on shut up be please okay ok no करो जाओ".split())


def words(text: str) -> list[str]:
    text = re.sub(r"(?<=\w)['’ʼ](?=\w)", "", text)  # don't and don’t
    return re.sub(r"[^\w\s]", "", text.lower().replace("\u0964", " ")).split() if text.isascii() else \
        re.sub(r"[\s.,!?;:\"'\u0964]+", " ", text.lower()).split()


def only_stops(text: str) -> bool:
    """"Stop", "wait, stop" or "बस" end what is going on and ask for nothing else."""
    said = words(text)
    return 0 < len(said) <= 4 and set(said) <= STOP_WORDS and bool(set(said) & STOPPING)


def asks_nothing(text: str) -> bool:
    """"Okay" or "thank you" after something was done. As a request it only made the planner do the last one again."""
    said = words(text)
    return not said or set(said) <= FILLERS | set("thanks very much so nice great good cool perfect awesome धन्यवाद शुक्रिया ಧನ್ಯವಾದ நன்றி".split())


def asks_to_stop(text: str) -> bool:
    """Stricter: talk near the computer must not end work of several minutes, only "stop", also with a reason after it."""
    said = [w for w in words(text) if w not in POLITE]
    # Indian languages put the verb last, so there a short sentence may also end with it.
    said = said if len(said) <= 4 and not all(w.isascii() for w in said) else said[:1]
    return bool(set(said) & STOPPING) and not set(said) & KEEP_ON


def is_echo(heard: str, spoken: str) -> bool:
    """Whether these are our own words coming back. One or two words could be the user's as well."""
    said, ours = words(heard), set(words(spoken))
    return len(said) >= 3 and sum(w in ours for w in said) >= 0.75 * len(said)


class Microphone:
    def __init__(self) -> None:
        self.clean = False                      # the echo is being removed
        self.now = 0                            # number of the next chunk
        self._kept: deque[bytes] = deque(maxlen=KEPT)
        self._more = asyncio.Condition()
        self._error: Exception | None = None
        self._canceller: asyncio.subprocess.Process | None = None
        self._pump: asyncio.Task[None] | None = None

    async def open(self) -> None:
        self._pump = asyncio.create_task(self._run())

    async def _cancel_echo(self) -> bool:
        if not (shutil.which("pipewire") and shutil.which("pw-cli")):
            return False
        # The kernel ends it with us, even if we crash.
        guard = ["setpriv", "--pdeathsig", "TERM"] if shutil.which("setpriv") else []
        quiet = asyncio.subprocess.DEVNULL
        try:
            self._canceller = await asyncio.create_subprocess_exec(
                *guard, "pipewire", "-c", str(CONFIG), stdin=quiet, stdout=quiet, stderr=quiet)
            for _ in range(40):
                await asyncio.sleep(0.02)
                if self._canceller.returncode is not None:
                    return False
                look = await asyncio.create_subprocess_exec(
                    "pw-cli", "info", SOURCE, stdout=asyncio.subprocess.PIPE, stderr=quiet)
                if b"id:" in (await look.communicate())[0]:  # its exit code is 0 either way
                    return True
        except OSError:
            pass
        return False

    async def _run(self) -> None:
        try:
            self.clean = await self._cancel_echo()
            async for chunk in microphone(SOURCE if self.clean else ""):
                async with self._more:
                    self._kept.append(chunk)
                    self.now += 1
                    self._more.notify_all()
        except Exception as e:  # whoever listens has to hear about it
            async with self._more:
                self._error = e
                self._more.notify_all()

    async def listen(self, since: int | None = None) -> AsyncGenerator[bytes]:
        """Everything from chunk number `since` on, as far as it is still kept."""
        at = self.now if since is None else since
        while True:
            async with self._more:
                await self._more.wait_for(lambda: self.now > at or self._error)
                if self.now <= at:
                    raise RuntimeError(str(self._error)) from self._error
                at = max(at, self.now - len(self._kept))
                new = list(self._kept)[at - self.now:]
                at = self.now
            for chunk in new:
                yield chunk

    async def close(self) -> None:
        if self._pump:
            self._pump.cancel()
            await asyncio.gather(self._pump, return_exceptions=True)
        if self._canceller and self._canceller.returncode is None:
            self._canceller.terminate()
            try:
                await asyncio.wait_for(self._canceller.wait(), 2)
            except TimeoutError:
                self._canceller.kill()


@dataclass
class Voice:
    """What we are saying right now, and how loud."""
    text: str = ""
    gain: float = 1.0
    began: float = 0.0      # when its sound came out first

    def say(self, text: str) -> None:
        self.text, self.gain, self.began = text, 1.0, 0.0

    def level(self) -> float:
        """Asked for before each piece of sound."""
        self.began = self.began or time.monotonic()
        return self.gain


async def interruption(mic: Microphone, transcriber: Transcriber, language: str, voice: Voice, busy: Callable[[], bool],
                       wanted: Callable[[str], bool] = lambda text: True) -> int:
    """Wait until the user says something. Returns the number of the chunk where it began.

    A sound only turns our own voice down. Words are what interrupts, so a cough, a door or what is
    left of the echo does not stop anything. `busy()` is true while someone else needs the microphone.
    `wanted` can ask for certain words."""
    at = mic.now
    while True:
        start = await _sound(mic, at, busy)
        voice.gain = 0.2
        try:
            if await _words(mic, transcriber, language, start, voice, busy, wanted):
                return start
        except Exception as e:  # it may work again for the next words. If the microphone is gone, the next look at it says so
            print(f"listening for an interruption: {type(e).__name__}: {e}", flush=True)
        finally:
            voice.gain = 1.0
        at = mic.now  # what came until now was heard already


async def _sound(mic: Microphone, at: int, busy: Callable[[], bool]) -> int:
    """Wait for a voice from chunk `at` on. Returns the number of the chunk where it began."""
    detector = SpeechDetector()
    loud: deque[bool] = deque(maxlen=10)
    async with aclosing(mic.listen(at)) as sound:
        async for chunk in sound:
            at += 1
            if busy():
                detector = SpeechDetector()
                loud.clear()
                continue
            detector.feed(chunk)
            loud.append(crisp_decibels(array("h", chunk)) >= LOUD_DB)
            if detector.heard and sum(loud) >= LOUD_CHUNKS:
                return max(0, at - LEAD_IN)
    raise RuntimeError("the microphone stopped")


async def _words(mic: Microphone, transcriber: Transcriber, language: str, start: int, voice: Voice, busy: Callable[[], bool],
                 wanted: Callable[[str], bool]) -> bool:
    # With the echo still in the sound, or not fully out of it yet, a word or two may well be ours.
    adapting = not voice.began or time.monotonic() - voice.began < ADAPTING
    enough = 3 if not mic.clean else 2 if voice.text and adapting else 1
    try:
        async with asyncio.timeout(WORDS_WITHIN):
            async for heard in transcriber.listen(mic.listen(start), language, 600):
                said = words(heard.text)
                if busy():
                    return False
                clear = len(said) >= enough or mic.clean and only_stops(heard.text)
                if set(said) - FILLERS and clear and wanted(heard.text) and not is_echo(heard.text, voice.text):
                    return True
    except TimeoutError:
        pass
    return False
