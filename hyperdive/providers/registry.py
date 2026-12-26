"""Which providers exist and what each can do.

To add one: write a class that implements a protocol from hyperdive/types.py, then call
register(Provider("name", planner=..., judge=...)) with a function that builds it. Send requests through
http.Connections, or evals cannot count them (see meter.py).
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, Self, TypeVar, get_args

from ..types import Embedder, Judge, Planner, ProviderError, Searcher, Speaker, Transcriber
from .meter import serving

T = TypeVar("T")
Env = Mapping[str, str]
Role = Literal["planner", "judge", "transcriber", "speaker", "vision", "searcher", "embedder"]
Effort = Literal["none", "minimal", "low", "medium", "high", "max"]


@dataclass(frozen=True)
class Choice:
    """A setting written as provider, provider:model or provider:model@effort."""
    provider: str
    model: str = ""  # empty means the provider's own default
    effort: Effort | None = None

    @classmethod
    def parse(cls, text: str) -> Self:
        provider, _, model = text.strip().partition(":")
        name, _, suffix = model.rpartition("@")
        for effort in get_args(Effort):
            if name and suffix == effort:
                return cls(provider.lower(), name, effort)
        return cls(provider.lower(), model)

    def required_model(self) -> str:
        if not self.model:
            raise ProviderError(f"choose a model for {self.provider}, written as {self.provider}:model")
        return self.model


@dataclass(frozen=True)
class Provider:
    """One factory per role it can fill. Each finds its own key, address and defaults."""
    name: str
    planner: Callable[[Choice, Env], Planner] | None = None
    judge: Callable[[Choice, Env], Judge] | None = None
    transcriber: Callable[[Choice, Env], Transcriber] | None = None
    speaker: Callable[[Choice, Env], Speaker] | None = None
    vision: Callable[[Choice, Env], Planner] | None = None
    searcher: Callable[[Choice, Env], Searcher] | None = None
    embedder: Callable[[Choice, Env], Embedder] | None = None


REGISTRY: dict[str, Provider] = {}


def register(provider: Provider) -> None:
    REGISTRY[provider.name] = provider


def require(factory: Callable[[Choice, Env], T] | None, role: Role, choice: Choice, use: str = "") -> Callable[[Choice, Env], T]:
    """use: what it is counted as in evals, if several uses share a role."""
    if factory is None:
        able = ", ".join(sorted(p.name for p in REGISTRY.values() if getattr(p, role)))
        raise ProviderError(f"{choice.provider or 'an empty name'} cannot be used as {role}. Available: {able}")

    def build(choice: Choice, env: Env) -> T:
        with serving(use or role):
            return factory(choice, env)
    return build


def api_key(variable: str, env: Env, where: str = "") -> str:
    if key := env.get(variable, "").strip():
        return key
    raise ProviderError(f"{variable} is not set.{where and f' Create a key at {where} and export it.'}")
