"""Ask several models at once and follow whichever gives a usable command first."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from dataclasses import dataclass

from ..commands import CommandError, LineParser
from ..types import ChatMessage, Planner, ProviderError


@dataclass(frozen=True)
class Lead:
    """A model that has written its first valid command, and the text read so far."""
    text: str
    rest: AsyncIterator[str]

    async def aclose(self) -> None:
        await _close(self.rest)


async def _close(stream: AsyncIterator[str]) -> None:
    if isinstance(stream, AsyncGenerator):
        await stream.aclose()


async def _lead(planner: Planner, messages: list[ChatMessage]) -> Lead:
    stream, parser, text = planner.stream(messages), LineParser(), ""
    try:
        async for piece in stream:
            text += piece
            # Line by line, so a bad second line does not spoil a good first one.
            if any(parser.feed(line) for line in piece.splitlines(keepends=True)):
                return Lead(text, stream)
        if not parser.close():
            raise CommandError("empty answer")
        return Lead(text, stream)
    except BaseException:
        await _close(stream)
        raise


class RacingPlanner:
    def __init__(self, planners: Sequence[Planner], patience: float = 8.0) -> None:
        """patience: seconds to wait for the first command from any model."""
        self.planners, self.patience = tuple(planners), patience
        self._cleanup: set[asyncio.Task[None]] = set()

    async def stream(self, messages: list[ChatMessage]) -> AsyncGenerator[str]:
        lead = await self._first([asyncio.create_task(_lead(p, messages)) for p in self.planners])
        try:
            yield lead.text
            async for piece in lead.rest:
                yield piece
        finally:
            await lead.aclose()

    async def _first(self, racers: list[asyncio.Task[Lead]]) -> Lead:
        winner: asyncio.Task[Lead] | None = None
        waiting = set(racers)
        try:
            async with asyncio.timeout(self.patience):
                while waiting:
                    done, waiting = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                    winner = next((r for r in racers if r in done and not r.exception()), None)
                    if winner:
                        return winner.result()
        except TimeoutError:
            raise ProviderError(f"no model answered within {self.patience:g} seconds") from None
        finally:
            for racer in racers:
                if racer is not winner:
                    self._drop(racer)
        raise ProviderError("every model failed: " + "; ".join(str(r.exception()) for r in racers))

    def _drop(self, racer: asyncio.Task[Lead]) -> None:
        """Stop a loser without making the winner wait for it."""
        racer.cancel()

        async def finish() -> None:
            await asyncio.wait([racer])
            if not racer.cancelled() and not racer.exception():
                await racer.result().aclose()
        task = asyncio.create_task(finish())
        self._cleanup.add(task)
        task.add_done_callback(self._cleanup.discard)

    async def warm(self) -> None:
        await asyncio.gather(*(p.warm() for p in self.planners), return_exceptions=True)

    async def aclose(self) -> None:
        await asyncio.gather(*self._cleanup)
        await asyncio.gather(*(p.aclose() for p in self.planners))
