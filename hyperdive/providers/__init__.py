"""Swappable AI providers. Everything outside this package uses load_providers()."""
from __future__ import annotations

import os

from ..types import Planner, Providers
from . import sarvam as _sarvam  # noqa: F401  registers itself
from .search import InTurn
from .openai import find
from .race import Council, RacingPlanner
from .registry import Choice, Env, Provider, register, require
from .settings import Settings
from .text import RATE, speakable, speech

__all__ = ["RATE", "Choice", "Env", "Provider", "RacingPlanner", "Settings", "load_planner",
           "load_providers", "register", "speakable", "speech"]


def load_planner(choices: tuple[Choice, ...], env: Env) -> Planner:
    planners = [require(find(c.provider, env).planner, "planner", c)(c, env) for c in choices]
    return planners[0] if len(planners) == 1 else RacingPlanner(planners)


def load_providers(env: Env = os.environ) -> Providers:
    s = Settings.from_env(env)
    return Providers(
        planner=load_planner(s.planners, env),
        judge=require(find(s.judge.provider, env).judge, "judge", s.judge)(s.judge, env),
        transcriber=require(find(s.transcriber.provider, env).transcriber,
                            "transcriber", s.transcriber)(s.transcriber, env),
        speaker=require(find(s.speaker.provider, env).speaker,
                        "speaker", s.speaker)(s.speaker, env) if s.speak else None,
        vision=require(find(s.vision.provider, env).vision,
                       "vision", s.vision)(s.vision, env) if s.vision else None,
        aim=require(find(s.aim.provider, env).vision, "vision", s.aim, "aim")(s.aim, env) if s.aim else None,
        thinker=Council([require(find(c.provider, env).planner, "planner", c, "thinker")(c, env) for c in s.thinkers]),
        searcher=InTurn([require(find(c.provider, env).searcher, "searcher", c)(c, env) for c in s.search])
        if s.search else None,
        embedder=require(find(s.embedder.provider, env).embedder, "embedder", s.embedder)(s.embedder, env)
        if find(s.embedder.provider, env).embedder else None)
