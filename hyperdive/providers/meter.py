"""Counts the calls to model services during an eval run, and ends the run at its limit or when credits run out.

Only a run of `python -m evals` turns this on, with EVAL_CALLS, a folder that all its processes share. Otherwise
meter() gives None once for each provider and nothing else happens. Everything that goes through Connections is
counted; a provider that talks to its service in another way calls ask() and the rest itself, as sarvam_stt.py does.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import IO, Any, Literal

import httpx
from pydantic import AliasChoices, BaseModel, Field, ValidationError

from ..types import ProviderError

FOLDER, ROUND = "EVAL_CALLS", "EVAL_ROUND"
TAIL = 8000  # characters at the end of a stream; the tokens are reported in its last lines
# Not "quota exceeded", which some services say about calls a minute.
NO_CREDITS = re.compile(r"insufficient[_ ](quota|credit|balance|fund)|(out of|no|not enough) (more )?credits|credit balance is too low"
                        r"|credits? (is |are |was |were |has been |have been )?(all )?(used up|exhausted|depleted|expired)", re.IGNORECASE)
FAILED = re.compile(rb'"error"\s*:\s*[{"]')  # in the middle of an answer that began well
_role: ContextVar[str] = ContextVar("role", default="other")


@contextmanager
def serving(role: str) -> Iterator[None]:
    """Whatever connects in here does so for this role."""
    before = _role.set(role)
    try:
        yield
    finally:
        _role.reset(before)


class Tokens(BaseModel):
    read: int = Field(0, validation_alias=AliasChoices("read", "prompt_tokens", "input_tokens"))
    written: int = Field(0, validation_alias=AliasChoices("written", "completion_tokens", "output_tokens"))


class Event(BaseModel):
    """One line in the shared list of calls. One that was abandoned is asked and never answered."""
    kind: Literal["asked", "answered"]
    round: str
    role: str
    service: str  # as in error messages, so without the name of a private voice model
    tokens: Tokens = Tokens()


class Ledger:
    """The calls of one run, in files, as they come from many processes."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.events = folder, folder / "events.jsonl"
        self._limit, self._taken, self._stop = folder / "limit", folder / "taken", folder / "stopped"

    def open(self, limit: int) -> None:
        """limit: how many calls may be made. 0 means any number."""
        self.folder.mkdir(parents=True)
        self._limit.write_text(str(limit))
        self._taken.touch()

    @property
    def stopped(self) -> str:
        """Why no more calls may be made, or nothing."""
        return self._stop.read_text() if self._stop.exists() else ""

    def take(self) -> str:
        """Room for one more call, or why there is none."""
        with self._locked() as taken:
            limit = int(self._limit.read_text())
            if not self.stopped and limit and os.fstat(taken.fileno()).st_size >= limit:
                self._end(f"the limit of {limit} calls was reached")
            if not (why := self.stopped):
                taken.write(b".")
            return why

    def stop(self, why: str) -> None:
        with self._locked():
            if not self.stopped:
                self._end(why)

    def add(self, event: Event) -> None:
        with self.events.open("a") as out:
            out.write(event.model_dump_json() + "\n")

    def _end(self, why: str) -> None:
        draft = self.folder / "stopping"
        draft.write_text(why)
        draft.rename(self._stop)  # so that nobody reads half of it

    @contextmanager
    def _locked(self) -> Iterator[IO[bytes]]:
        with self._taken.open("ab") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield file


class Meter:
    """What one provider tells the ledger."""

    def __init__(self, ledger: Ledger, service: str) -> None:
        self.ledger, self.service, self.role, self.round = ledger, service, _role.get(), os.environ.get(ROUND, "")

    def ask(self) -> None:
        """Before every call. An error means that it must not be made."""
        if why := self.ledger.take():
            raise ProviderError(f"{self.service} was not asked, as this eval run is over: {why}")
        self.ledger.add(Event(kind="asked", round=self.round, role=self.role, service=self.service))

    def answered(self, text: str = "") -> None:
        self.ledger.add(Event(kind="answered", round=self.round, role=self.role, service=self.service, tokens=tokens_in(text)))

    def refused(self, status: int, text: str) -> None:
        """Without credits every further call fails too. A web search is not a model, and has another service to fall back on."""
        if self.role != "searcher" and (status == 402 or NO_CREDITS.search(text)):
            self.ledger.stop(f"{self.service} says that the credits are used up")


def ledger() -> Ledger | None:
    folder = os.environ.get(FOLDER)
    return Ledger(Path(folder)) if folder else None


def meter(service: str) -> Meter | None:
    return Meter(shared, service) if (shared := ledger()) else None


def tokens_in(text: str) -> Tokens:
    """What the service reports last, as some repeat it with every piece."""
    for found in reversed([*re.finditer(r'"usage"\s*:\s*(?=\{)', text)]):
        try:
            return Tokens.model_validate(json.JSONDecoder().raw_decode(text, found.end())[0])
        except (ValueError, ValidationError):
            continue
    return Tokens()


class CountedClient(httpx.AsyncClient):
    """Sends the same requests as any client, and counts them."""

    def __init__(self, count: Meter, free: str, **options: Any) -> None:
        super().__init__(**options)
        self.count, self.free = count, free

    async def send(self, request: httpx.Request, **options: Any) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/" + self.free):
            return await super().send(request, **options)
        self.count.ask()
        response = await super().send(request, **options)
        if not response.is_success:
            try:
                await response.aread()
            finally:  # it is read whole or not needed
                await response.aclose()
            self.count.refused(response.status_code, response.text)
        if response.is_stream_consumed:
            self.count.answered(response.text if _readable(response) else "")
        else:
            response.aiter_bytes = self._watched(response, response.aiter_bytes())  # type: ignore[method-assign]
        return response

    def _watched(self, response: httpx.Response, pieces: AsyncIterator[bytes]) -> Any:
        async def watched(chunk_size: int | None = None) -> AsyncIterator[bytes]:
            tail, readable = "", _readable(response)
            async with aclosing(pieces):  # type: ignore[type-var]
                async for piece in pieces:
                    if readable:
                        tail = (tail + piece.decode(errors="ignore"))[-TAIL:]
                        if FAILED.search(piece):
                            self.count.refused(response.status_code, piece.decode(errors="ignore"))
                    yield piece
            self.count.answered(tail)
        return watched


def _readable(response: httpx.Response) -> bool:
    return any(kind in response.headers.get("content-type", "") for kind in ("json", "text"))
