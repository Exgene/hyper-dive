"""Pooled HTTP connections and readable errors, shared by every provider."""
from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from functools import partial

import httpx
from pydantic import BaseModel, ValidationError

from ..types import ProviderError
from .meter import CountedClient, meter

JSON = {"content-type": "application/json"}
KEEP_IDLE = 600  # seconds; a new connection costs about 160 ms
HINTS = {401: "key rejected", 402: "out of credits", 403: "key rejected", 404: "model not found",
         429: "rate limited", 503: "busy, try again"}


class ErrorDetail(BaseModel):
    message: str = ""


class ErrorReply(BaseModel):
    error: ErrorDetail | str | None = None

    @property
    def message(self) -> str:
        return self.error.message if isinstance(self.error, ErrorDetail) else self.error or ""


class Connections:
    """A private pool for one provider, so warming it never gets in another one's way."""

    def __init__(self, name: str, base_url: str, headers: Mapping[str, str], size: int,
                 read_timeout: float, warm_path: str = "models",
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.name, self.size, self.warm_path = name, size, warm_path
        count = meter(name)
        self.http = (partial(CountedClient, count, warm_path) if count else httpx.AsyncClient)(
            base_url=base_url, headers=headers, transport=transport,
            timeout=httpx.Timeout(read_timeout, connect=5),
            limits=httpx.Limits(max_keepalive_connections=size, keepalive_expiry=KEEP_IDLE))
        self._refilling: asyncio.Task[None] | None = None

    async def warm(self) -> None:
        """Open connections ahead of time with free requests. Failures show up on real use."""
        await asyncio.gather(*(self.http.get(self.warm_path) for _ in range(self.size)),
                             return_exceptions=True)

    def _refill(self) -> None:
        """Abandoning a response closes its connection, so open another before it is needed."""
        if self._refilling is None or self._refilling.done():
            self._refilling = asyncio.create_task(self.warm())

    async def aclose(self) -> None:
        if self._refilling:
            self._refilling.cancel()
            await asyncio.wait([self._refilling])
        await self.http.aclose()

    @contextmanager
    def request(self) -> Iterator[None]:
        """Wrap every request: readable errors, and a fresh connection if it is abandoned."""
        try:
            yield
        except (asyncio.CancelledError, GeneratorExit):
            self._refill()
            raise
        except httpx.TimeoutException:
            raise ProviderError(f"{self.name} did not answer in time") from None
        except httpx.HTTPError as e:
            raise ProviderError(f"cannot reach {self.name}: {e or type(e).__name__}") from e
        except ValidationError as e:
            raise ProviderError(f"{self.name} sent a reply that could not be read") from e

    async def check(self, response: httpx.Response) -> None:
        if response.is_success:
            return
        body = await response.aread()
        try:
            detail = ErrorReply.model_validate_json(body).message
        except ValidationError:
            detail = body.decode(errors="replace")
        hint = HINTS.get(response.status_code, "request failed")
        raise ProviderError(f"{self.name}: {hint} ({response.status_code}) {detail[:200]}".rstrip())
