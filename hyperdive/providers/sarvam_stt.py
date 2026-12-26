"""Speech to text over Sarvam's realtime WebSocket. Turn-taking lives in hyperdive/voice.py."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Literal
from urllib.parse import urlencode

from pydantic import BaseModel, ValidationError
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from ..types import ProviderError, Transcript
from ..voice import Reply, SessionLost, SpeechSession, Turn
from .meter import Meter, meter

URL = "wss://api.sarvam.ai/speech-to-text-realtime/ws"
MODEL = "saaras:v4"
FRAME_BYTES = 6400      # the server refuses more than 500 ms in one message
CONNECT_TIMEOUT = 6.0
PING_EVERY = 20.0       # the server drops a connection after 60 idle seconds
PINGS = 15              # give up an unused connection after five minutes


class ClientEvent(BaseModel):
    event: Literal["speech_start", "flush", "ping", "config.update"]
    language_code: str | None = None


class ServerEvent(BaseModel):
    event: str
    utterance_idx: int = -1
    text: str = ""
    code: str = ""
    message: str = ""
    is_fatal: bool = False


class SarvamSession:
    def __init__(self, ws: ClientConnection, language: str, count: Meter | None = None) -> None:
        self._ws, self._language, self._count = ws, language, count
        self._started = 0   # utterances so far; the server numbers them from 0

    async def _send(self, data: bytes | ClientEvent) -> None:
        try:
            await self._ws.send(data if isinstance(data, bytes) else data.model_dump_json(exclude_none=True))
        except ConnectionClosed as e:
            raise SessionLost(str(e)) from e

    async def start(self, language: str) -> int:
        if self._count:
            self._count.ask()
        if language != self._language:
            await self._send(ClientEvent(event="config.update", language_code=language))
            self._language = language
        await self._send(ClientEvent(event="speech_start"))
        self._started += 1
        return self._started - 1

    async def send(self, pcm: bytes) -> None:
        for i in range(0, len(pcm), FRAME_BYTES):
            await self._send(pcm[i:i + FRAME_BYTES])

    async def finish(self) -> None:
        await self._send(ClientEvent(event="flush"))

    async def replies(self) -> AsyncIterator[Reply]:
        try:
            async for raw in self._ws:
                event = ServerEvent.model_validate_json(raw)
                if event.event == "transcript.partial":
                    yield Reply(event.utterance_idx, "partial", event.text)
                elif event.event == "transcript.final":
                    if self._count:
                        self._count.answered()
                    yield Reply(event.utterance_idx, "finished", event.text)
                elif event.event == "error" and event.is_fatal:
                    reason = event.message or event.code
                    if self._count:
                        self._count.refused(0, f"{event.code} {event.message}")
                    if event.code.startswith("invalid"):
                        raise ProviderError(f"speech recognition refused: {reason}")
                    raise SessionLost(reason)
        except ConnectionClosed as e:
            raise SessionLost(str(e)) from e
        except ValidationError as e:
            raise ProviderError("speech recognition sent a message that could not be read") from e

    async def keep_alive(self) -> None:
        """Hold the unused connection open for a while."""
        with suppress(ConnectionClosed, SessionLost):
            for _ in range(PINGS):
                await self._send(ClientEvent(event="ping"))
                with suppress(TimeoutError):
                    async with asyncio.timeout(PING_EVERY):
                        while True:
                            await self._ws.recv()

    async def close(self) -> None:
        await self._ws.close()


class SarvamTranscriber:
    def __init__(self, api_key: str, model: str = MODEL) -> None:
        self._key, self._model, self._count = api_key, model, meter(f"Sarvam {model}")
        self._language = "auto"
        self._ready: asyncio.Task[SarvamSession] | None = None
        self._keeper: asyncio.Task[None] | None = None
        self._closing: set[asyncio.Task[None]] = set()

    def listen(self, audio: AsyncIterator[bytes], language: str, pause_ms: int) -> AsyncIterator[Transcript]:
        self._language = "or-IN" if language == "od-IN" else language  # this endpoint's code for Odia
        return Turn(self, audio, self._language, pause_ms).run()

    async def warm(self) -> None:
        """Connect ahead of time. Only audio is billed, so waiting costs nothing."""
        if self._ready is None:
            self._ready = asyncio.create_task(self._connect(self._language))
        ready = self._ready
        try:
            session = await asyncio.shield(ready)
        except ProviderError:
            if self._ready is ready:
                self._ready = None
            raise
        if self._ready is ready and self._keeper is None:
            self._keeper = asyncio.create_task(self._keep(session))

    async def aclose(self) -> None:
        ready = await self._detach()
        if ready:
            if not ready.done():
                ready.cancel()
            with suppress(ProviderError, asyncio.CancelledError):
                await (await ready).close()
        await asyncio.gather(*self._closing, return_exceptions=True)

    async def take(self, language: str) -> SpeechSession:
        """The waiting connection if there is one, else a new one."""
        if ready := await self._detach():
            with suppress(ProviderError):
                return await ready
        return await self._connect(language)

    def give_back(self, session: SpeechSession) -> None:
        """Keep a healthy connection for the next turn."""
        if self._ready is None and isinstance(session, SarvamSession):
            self._ready = asyncio.create_task(self._same(session))
            self._keeper = asyncio.create_task(self._keep(session))
        else:
            task = asyncio.create_task(session.close())
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    async def _detach(self) -> asyncio.Task[SarvamSession] | None:
        keeper, ready = self._keeper, self._ready
        self._keeper = self._ready = None
        if keeper:
            keeper.cancel()
            await asyncio.gather(keeper, return_exceptions=True)  # only one may read at a time
        return ready

    async def _same(self, session: SarvamSession) -> SarvamSession:
        return session

    async def _keep(self, session: SarvamSession) -> None:
        # Taking the connection cancels this, so the lines after the wait mean nobody did.
        await session.keep_alive()
        self._ready = self._keeper = None
        await session.close()

    async def _connect(self, language: str) -> SarvamSession:
        query = urlencode({"language_code": language, "model": self._model, "stream_type": "fast",
                           "endpointing": "manual"})
        try:
            ws = await connect(f"{URL}?{query}", additional_headers={"api-subscription-key": self._key},
                               open_timeout=CONNECT_TIMEOUT, close_timeout=1)
        except (OSError, WebSocketException) as e:  # TimeoutError is an OSError
            if self._count and isinstance(e, InvalidStatus):
                self._count.refused(e.response.status_code, (e.response.body or b"").decode(errors="replace"))
            raise ProviderError(f"speech recognition is unreachable: {str(e) or type(e).__name__}") from e
        return SarvamSession(ws, language, self._count)
