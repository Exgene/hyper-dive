"""Which AI services to use. Every role is chosen on its own, from the environment.

Each value is provider:model, or provider:model@effort to set reasoning effort
(none, minimal, low, medium, high, max). The model may be left out where a default exists.

HYPERDIVE_PLANNERS     models that choose actions, separated by commas. Several race and the
                       first valid answer wins. Default sarvam:qwen38-27b,sarvam:gemma4
HYPERDIVE_JUDGE        safety checks. Default sarvam (Prism). Any chat model works too.
HYPERDIVE_TRANSCRIBER  speech to text. Default sarvam
HYPERDIVE_SPEAKER      spoken replies. Default sarvam
HYPERDIVE_SPEAK        0 turns spoken replies off
HYPERDIVE_TTS_MODEL    voice model used when HYPERDIVE_SPEAKER names none
HYPERDIVE_VISION       planner used when an app does not list its controls, or clicking them does not help. It gets
                       a picture of that window, never of a terminal or password manager, so the model must accept
                       images. Used only with `pictures = true` in the settings file. Default sarvam:qwen38-27b. off: no picture ever leaves this computer
HYPERDIVE_AIM          asked before each click in a picture whether the right control is there. Default sarvam:gemma4,
                       or the model in HYPERDIVE_VISION if that is from another provider
HYPERDIVE_THINKERS     work out long tasks and write programs for them. All are asked, the first counts most.
                       Default sarvam:glm5.3-flash@low,sarvam:deepseekv4.1-flash-1214
HYPERDIVE_SEARCH       web search for long tasks, in order of preference, or off.
                       Default firecrawl,tavily. Both work without a key, a limited number of times a day
HYPERDIVE_EMBEDDER     finds facts about you by their meaning, if remember_me is on, or off.
                       Default sarvam, if there is a key for it

Providers and their keys (a key is only needed if a role uses that provider):
  sarvam      SARVAM_API_KEY      every role
  openai      OPENAI_API_KEY      planner, judge, speaker, vision, embedder
  groq        GROQ_API_KEY        same
  openrouter  OPENROUTER_API_KEY  same
  ollama      no key              same
  firecrawl   FIRECRAWL_API_KEY   search (the key is optional)
  tavily      TAVILY_API_KEY      search (the key is optional)

Any other OpenAI-compatible service NAME needs only settings; the first two also override
the services above, except sarvam:
  HYPERDIVE_<NAME>_URL      base address, for example http://localhost:8000/v1
  HYPERDIVE_<NAME>_KEY_ENV  name of the variable that holds its key, if it needs one
  HYPERDIVE_<NAME>_VOICE    voice for spoken replies. Default alloy

Example: HYPERDIVE_PLANNERS=groq:some-model,ollama:qwen3:8b HYPERDIVE_JUDGE=ollama:qwen3:8b
"""
from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..types import ProviderError
from .registry import Choice, Env

# Fastest pair measured: Qwen usually wins, Gemma covers its occasional long stalls.
DEFAULT_PLANNERS = "sarvam:qwen38-27b,sarvam:gemma4"

# Qwen found 61 of 72 controls in pictures, DeepSeek 57, Gemma 47. But whether a place shows the named control
# Gemma knew 132 of 132 times, Qwen 114 of 124 (evals/cases/sight.py), and it takes a third of the time.
DEFAULT_VISION, DEFAULT_AIM = "sarvam:qwen38-27b", "sarvam:gemma4"

DEFAULT_THINKERS = "sarvam:glm5.3-flash@low,sarvam:deepseekv4.1-flash-1214"


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)
    planners: tuple[Choice, ...] = Field(min_length=1)
    judge: Choice
    transcriber: Choice
    speaker: Choice
    vision: Choice | None = None
    aim: Choice | None = None
    thinkers: tuple[Choice, ...] = Field(min_length=1)
    search: tuple[Choice, ...] = ()
    embedder: Choice | None = None
    speak: bool = True

    @classmethod
    def from_env(cls, env: Env) -> Self:
        def value(name: str, default: str = "") -> str:
            return env.get(f"HYPERDIVE_{name}", "").strip() or default  # empty counts as unset
        vision, search = value("VISION", DEFAULT_VISION), value("SEARCH", "firecrawl,tavily")
        aim = value("AIM", DEFAULT_AIM if vision.startswith("sarvam:") else vision)
        embedder = value("EMBEDDER", "sarvam" if env.get("SARVAM_API_KEY", "").strip() else "off")  # nothing else needs it
        sees = vision.lower() != "off"
        try:
            return cls.model_validate({
                "planners": tuple(Choice.parse(s) for s in value("PLANNERS", DEFAULT_PLANNERS).split(",")
                                  if s.strip()),
                "judge": Choice.parse(value("JUDGE", "sarvam")),
                "transcriber": Choice.parse(value("TRANSCRIBER", "sarvam")),
                "speaker": Choice.parse(value("SPEAKER", "sarvam")),
                "vision": Choice.parse(vision) if sees else None,
                "aim": Choice.parse(aim) if sees else None,
                "thinkers": tuple(Choice.parse(s) for s in value("THINKERS", DEFAULT_THINKERS).split(",") if s.strip()),
                "search": tuple(Choice.parse(s) for s in search.split(",") if s.strip() and search.lower() != "off"),
                "embedder": Choice.parse(embedder) if embedder.lower() != "off" else None,
                "speak": value("SPEAK", "1")})
        except ValidationError as e:
            problems = "; ".join(f"HYPERDIVE_{str(p['loc'][0]).upper()}: {p['msg']}" for p in e.errors())
            raise ProviderError(f"bad settings: {problems}") from None
