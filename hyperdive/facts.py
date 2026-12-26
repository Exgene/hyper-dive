"""What the user told us about themselves: names for things, tastes, places. Off unless remember_me is on.

Mem0 finds the facts in what was asked and keeps them on this computer; only its two models are ours, from
the same settings as every other. Nothing but the user's own words is learned from, never what was on the screen,
so a page cannot plant a "fact". Requests that may hold a secret are left out as a whole.
"""
from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .types import ChatMessage, Embedder, Planner, ProviderError

if TYPE_CHECKING:
    from mem0 import Memory as Mem0

SECRET = re.compile(r"\d[\d\s-]{3,}\d|\bsk[-_]\w|pass\s?(word|code|phrase)|\b(otp|cvv|pin|secret|token|api key)\b|पासवर्ड|ओटीपी|ಪಾಸ್‌?ವರ್ಡ್|ಒಟಿಪಿ", re.IGNORECASE)
AT_ONCE = 30  # so few facts can all be shown to the planner, which takes no search and no time
USER = "me"
WANTED = """Keep only lasting facts the user states about themselves: names they use for people, apps, lists or places, tastes, habits,
standing wishes ("always", "I prefer"). A request on its own is not a fact: "play Kesariya" or "open the mail" gives nothing."""


def folder() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "hyper-dive" / "facts"


class Facts:
    def __init__(self, embedder: Embedder, thinker: Planner, place: Path | None = None) -> None:
        self.embedder, self.thinker, self.place = embedder, thinker, place or folder()
        self.known: tuple[str, ...] = ()   # what the planner is told
        self.more = False                  # there are others, to be searched for
        self._store: Mem0 | None = None
        self._thread = ThreadPoolExecutor(1, "facts")  # the store may only be used from one thread

    async def load(self) -> None:
        found = await self._run(lambda store: store.get_all(filters={"user_id": USER}, top_k=AT_ONCE + 1))
        self.more, self.known = len(found) > AT_ONCE, found[:AT_ONCE]

    async def look_up(self, request: str) -> None:
        if self.more and request:
            self.known = await self._run(lambda store: store.search(request, filters={"user_id": USER}, top_k=10)) or self.known

    async def learn(self, requests: list[str]) -> tuple[str, ...]:
        safe = [{"role": "user", "content": r} for r in requests if not SECRET.search(r)]
        return await self._run(lambda store: store.add(safe, user_id=USER)) if safe else ()

    async def _run(self, ask) -> tuple[str, ...]:  # noqa: ANN001  a function of Mem0's store
        loop = asyncio.get_running_loop()

        def work() -> tuple[str, ...]:
            self._store = self._store or self._open(loop)
            return tuple(str(r["memory"]) for r in ask(self._store)["results"])
        return await loop.run_in_executor(self._thread, work)

    def _open(self, loop: asyncio.AbstractEventLoop) -> Mem0:
        self.place.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Read when it is imported. It would otherwise report its use to its makers.
        os.environ.update(MEM0_TELEMETRY="False", MEM0_DIR=str(self.place))
        try:
            from mem0 import Memory as Mem0
            from mem0.embeddings.base import EmbeddingBase
            from mem0.llms.base import LLMBase
        except ImportError:
            raise ProviderError("remember_me needs Mem0: uv sync --extra memory") from None

        def wait(answer: Coroutine[Any, Any, Any]) -> Any:
            return asyncio.run_coroutine_threadsafe(answer, loop).result(60)
        embedder, thinker = self.embedder, self.thinker

        class OurEmbedder(EmbeddingBase):
            def embed(self, text: str, memory_action: str | None = None) -> list[float]:
                return wait(embedder.embed([text], memory_action == "search"))[0]

            def embed_batch(self, texts: list[str], memory_action: str = "add") -> list[list[float]]:
                return wait(embedder.embed(texts, memory_action == "search")) if texts else []

        class OurModel(LLMBase):
            def generate_response(self, messages: list[dict[str, str]], *_: object, **__: object) -> str:
                async def ask() -> str:
                    said = [ChatMessage("system" if m["role"] == "system" else "user", m["content"]) for m in messages]
                    return "".join([piece async for piece in thinker.stream(said)])
                return wait(ask())
        size = len(wait(embedder.embed(["size"], False))[0])
        unused = {"provider": "openai", "config": {"api_key": "unused"}}  # replaced below, before anything is asked
        store = Mem0.from_config({
            "llm": unused, "embedder": unused, "custom_instructions": WANTED, "history_db_path": str(self.place / "history.db"),
            "vector_store": {"provider": "qdrant", "config": {"path": str(self.place / "vectors"), "embedding_model_dims": size, "on_disk": True}}})
        store.embedding_model, store.llm = OurEmbedder(), OurModel()
        return store

    async def aclose(self) -> None:
        self._thread.shutdown(wait=False, cancel_futures=True)
