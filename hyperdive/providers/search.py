"""Looking things up on the web in the background, without the user's browser.

Both services answer without a key, a limited number of times a day. With a key in the variable
named below they use that account instead. Only the words searched for are sent.
"""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from ..types import Found, ProviderError, Searcher
from .http import JSON, Connections
from .registry import Choice, Env, Provider, register

FIRECRAWL, TAVILY = "https://api.firecrawl.dev/v2/", "https://api.tavily.com/"


def _bearer(variable: str, env: Env) -> dict[str, str]:
    key = env.get(variable, "").strip()
    return {"authorization": f"Bearer {key}"} if key else {}


class FirecrawlRequest(BaseModel):
    query: str
    limit: int
    lane: Literal["instant"] = "instant"


class FirecrawlPage(BaseModel):
    title: str | None = None
    url: str
    description: str | None = None


class FirecrawlPages(BaseModel):
    web: list[FirecrawlPage] = Field(default_factory=list)


class FirecrawlReply(BaseModel):
    data: FirecrawlPages


class Firecrawl:
    def __init__(self, headers: dict[str, str], transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.net = Connections("Firecrawl", FIRECRAWL, headers, size=1, read_timeout=12, transport=transport)

    async def search(self, query: str, limit: int = 4) -> list[Found]:
        with self.net.request():
            r = await self.net.http.post("search", headers=JSON, content=FirecrawlRequest(query=query, limit=limit).model_dump_json())
            await self.net.check(r)
            pages = FirecrawlReply.model_validate_json(r.content).data.web
        return [Found(p.title or "", p.url, p.description or "") for p in pages]

    async def aclose(self) -> None:
        await self.net.aclose()


class TavilyRequest(BaseModel):
    query: str
    max_results: int


class TavilyPage(BaseModel):
    title: str = ""
    url: str
    content: str = ""


class TavilyReply(BaseModel):
    results: list[TavilyPage]


class Tavily:
    def __init__(self, headers: dict[str, str], transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.net = Connections("Tavily", TAVILY, headers or {"x-tavily-access-mode": "keyless"}, size=1,
                               read_timeout=12, transport=transport)

    async def search(self, query: str, limit: int = 4) -> list[Found]:
        with self.net.request():
            r = await self.net.http.post("search", headers=JSON, content=TavilyRequest(query=query, max_results=limit).model_dump_json())
            await self.net.check(r)
            return [Found(p.title, p.url, p.content) for p in TavilyReply.model_validate_json(r.content).results]

    async def aclose(self) -> None:
        await self.net.aclose()


class InTurn:
    """The next service is asked only if the one before failed or found nothing."""

    def __init__(self, searchers: Sequence[Searcher]) -> None:
        self.searchers = tuple(searchers)

    async def search(self, query: str, limit: int = 4) -> list[Found]:
        problems: list[str] = []
        for searcher in self.searchers:
            try:
                if found := await searcher.search(query, limit):
                    return found
            except ProviderError as e:
                problems.append(str(e))
        if len(problems) == len(self.searchers):
            raise ProviderError("; ".join(problems))
        return []

    async def aclose(self) -> None:
        await asyncio.gather(*(s.aclose() for s in self.searchers))


def _firecrawl(choice: Choice, env: Env) -> Searcher:
    return Firecrawl(_bearer("FIRECRAWL_API_KEY", env))


def _tavily(choice: Choice, env: Env) -> Searcher:
    return Tavily(_bearer("TAVILY_API_KEY", env))


register(Provider("firecrawl", searcher=_firecrawl))
register(Provider("tavily", searcher=_tavily))
