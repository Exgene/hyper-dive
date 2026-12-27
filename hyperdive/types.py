"""Shared typed contract between the parts of hyper-dive. No logic lives here."""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, fields
from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict


class ProviderError(RuntimeError):
    """Any failure from an AI provider, with a message fit to show the user."""


@dataclass(frozen=True)
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    content: str
    image: bytes | None = None  # JPEG


@dataclass(frozen=True)
class Transcript:
    kind: Literal["partial", "final"]
    text: str


class Planner(Protocol):
    def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str]: ...
    async def warm(self) -> None: ...
    async def aclose(self) -> None: ...


class Judge(Protocol):
    async def judge(self, state: str, questions: list[str]) -> list[float]:
        """Probability of "yes" for each question, in order."""
        ...
    async def warm(self) -> None: ...
    async def aclose(self) -> None: ...


class Transcriber(Protocol):
    def listen(self, audio: AsyncIterator[bytes], language: str, pause_ms: int) -> AsyncIterator[Transcript]:
        """One turn of 16 kHz mono PCM16. Ends after the first final transcript, which comes
        once the user has been silent for pause_ms."""
        ...
    async def warm(self) -> None: ...
    async def aclose(self) -> None: ...


class Speaker(Protocol):
    def stream(self, text: str) -> AsyncIterator[bytes]:
        """24 kHz mono PCM16."""
        ...
    async def warm(self) -> None: ...
    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class Found:
    """One page that a web search found, with the part that fits the question. Untrusted."""
    title: str
    url: str
    text: str


class Embedder(Protocol):
    async def embed(self, texts: list[str], query: bool) -> list[list[float]]:
        """The meaning of each text as numbers. query: these look for something, rather than being looked for."""
        ...
    async def warm(self) -> None: ...
    async def aclose(self) -> None: ...


class Searcher(Protocol):
    async def search(self, query: str, limit: int = 4) -> list[Found]: ...
    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class Providers:
    """Every AI model hyper-dive uses. Nothing else may call a model directly."""
    planner: Planner
    judge: Judge
    transcriber: Transcriber
    speaker: Speaker | None
    vision: Planner | None = None  # a planner that also understands ChatMessage.image
    aim: Planner | None = None  # the same, asked before each click in a picture whether the right thing is there
    thinker: Planner | None = None  # works out long tasks; may be slower than the planner. Its text is not commands
    searcher: Searcher | None = None  # looks things up for long tasks
    embedder: Embedder | None = None  # finds facts about the user by meaning

    def every(self) -> list[Planner | Judge | Transcriber | Speaker | Searcher | Embedder]:
        """Those that are in use."""
        return [p for p in (getattr(self, f.name) for f in fields(self)) if p]


@dataclass(frozen=True)
class Window:
    address: str
    app: str        # Hyprland "class"
    title: str
    pid: int
    x: int
    y: int
    width: int
    height: int
    active: bool = False
    workspace: str = ""
    floating: bool = False
    fullscreen: bool = False
    scale: float = 0.0  # of the monitor it is on, as the compositor tells it; 0 if unknown


@dataclass(frozen=True)
class Workspace:
    name: str
    monitor: str
    windows: int
    visible: bool  # shown on its monitor right now
    current: bool  # and that monitor has focus


class UiState(StrEnum):
    LISTENING = "listening"
    THINKING = "thinking"
    ACTING = "acting"
    CONFIRM = "confirm"
    DONE = "done"
    ERROR = "error"
    HIDDEN = "hidden"


class Point(BaseModel):
    model_config = ConfigDict(frozen=True)
    x: int
    y: int


class UiUpdate(BaseModel):
    """Core to any UI. Fields left as None do not change, except that a new state clears
    text, sub and label unless they are given."""
    model_config = ConfigDict(extra="forbid")
    state: UiState | None = None
    text: str | None = None
    sub: str | None = None
    label: str | None = None
    level: float | None = None
    ring: Point | None = None
    hint: str | None = None   # shown where the request will appear
    grab: bool | None = None  # False: listen without taking the keyboard from the app in use


class UiEvent(BaseModel):
    """Any UI to the core. `attach` subscribes to updates; `toggle` opens or stops."""
    model_config = ConfigDict(extra="forbid")
    event: Literal["attach", "toggle", "submit", "typing", "allow", "refuse", "dismiss"]
    text: str = ""
