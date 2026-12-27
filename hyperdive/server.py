"""The server: lets any number of UIs talk to the core over a private unix socket.

Protocol: one JSON object per line. A UI sends UiEvent, starting with {"event": "attach"},
and receives UiUpdate. A hotkey only needs to send {"event": "toggle"}.
"""
from __future__ import annotations

import asyncio
import os
import signal
import time

from pydantic import ValidationError

from .client import connect, socket_path
from .core import Core
from .hands import DryHands, RealHands
from .providers import load_providers
from .types import ProviderError, Providers, UiEvent, UiState, UiUpdate

MAX_BACKLOG = 1 << 20  # a UI this many bytes behind is stuck
TOGGLE_WAIT = 5.0      # how long a hotkey press waits for a UI that is still starting


class Server:
    def __init__(self, providers: Providers, hands: DryHands) -> None:
        self.core = Core(providers, hands, self.show)
        self.uis: set[asyncio.StreamWriter] = set()
        self.shown = UiUpdate(state=UiState.HIDDEN)
        self.toggled = -TOGGLE_WAIT

    def show(self, update: UiUpdate) -> None:
        self._remember(update)
        line = update.model_dump_json(exclude_none=True).encode() + b"\n"
        for ui in list(self.uis):
            if ui.transport.get_write_buffer_size() > MAX_BACKLOG:
                ui.transport.abort()  # its reader then ends and detaches it
            else:
                ui.write(line)

    def _remember(self, update: UiUpdate) -> None:
        """Keep the full picture, so a UI that connects halfway can catch up."""
        base = UiUpdate() if update.state else self.shown
        self.shown = base.model_copy(update={
            k: v for k in ("state", "text", "sub", "label", "hint", "grab") if (v := getattr(update, k)) is not None})

    async def client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while line := await reader.readline():
                try:
                    event = UiEvent.model_validate_json(line)
                except ValidationError:
                    print("server: ignored a bad message", flush=True)
                    continue
                self._handle(event, writer)
        except (ValueError, ConnectionError):  # an endless line, or the client vanished
            pass
        finally:
            self._detach(writer)
            writer.close()

    def _handle(self, event: UiEvent, writer: asyncio.StreamWriter) -> None:
        if event.event == "attach":
            self.uis.add(writer)
            writer.write(self.shown.model_dump_json(exclude_none=True).encode() + b"\n")
            if time.monotonic() - self.toggled < TOGGLE_WAIT:
                self.toggled = -TOGGLE_WAIT
                self.core.toggle()
        elif event.event == "toggle" and not self.uis:
            self.toggled = time.monotonic()
        elif event.event == "toggle" or writer in self.uis:  # only a UI may answer or approve
            self.core.handle(event)

    def _detach(self, writer: asyncio.StreamWriter) -> None:
        if writer in self.uis:
            self.uis.discard(writer)
            if not self.uis:
                self.core.cancel()  # never act when nobody can see it or say no

    async def run(self, ready: asyncio.Event | None = None) -> None:
        path = socket_path()
        if probe := connect():
            probe.close()
            raise ProviderError("hyper-dive is already running")
        path.unlink(missing_ok=True)
        old = os.umask(0o177)  # only this user may connect
        try:
            server = await asyncio.start_unix_server(self.client, str(path))
        finally:
            os.umask(old)
        try:
            if ready:
                ready.set()
            await self.core.warm_up()
            await asyncio.Event().wait()
        finally:
            server.close()
            path.unlink(missing_ok=True)
            await self.core.aclose()
            for ui in list(self.uis):
                ui.close()


async def serve() -> None:
    task = asyncio.current_task()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    print("hyper-dive server is ready", flush=True)
    await Server(load_providers(), RealHands()).run()
