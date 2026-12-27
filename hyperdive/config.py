"""How hyper-dive behaves. Read from ~/.config/hyper-dive/config.toml.

Every setting can also be an environment variable, HYPERDIVE_ plus its name in capitals, and
that wins over the file. The settings below are read again at every request, so edits work at
once. The file may also hold the provider settings of hyperdive/providers/settings.py, written
the same way (planners = "groq:some-model"); those need a restart.
"""
from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .types import ProviderError

NAMES = {"en": "English", "hi": "Hindi", "kn": "Kannada", "ta": "Tamil", "te": "Telugu", "ml": "Malayalam",
         "bn": "Bengali", "mr": "Marathi", "gu": "Gujarati", "pa": "Punjabi", "od": "Odia"}
HINTS = {"en": "Speak… or type", "hi": "बोलिए… या लिखिए", "kn": "ಮಾತನಾಡಿ… ಅಥವಾ ಬರೆಯಿರಿ"}


class Config(BaseModel):
    model_config = ConfigDict(frozen=True)
    language: str = Field("auto", pattern=r"^(auto|[a-z]{2}-IN)$", description="language you speak")
    reply_language: str = Field("", description="language of replies; empty means the one you speak")
    pause_ms: int = Field(1200, ge=300, le=10_000, description="silence that ends your turn")
    listen_seconds: float = Field(20, ge=2, le=300, description="wait this long for you to start speaking")
    interrupt: Literal["always", "speaking", "off"] = Field(
        "always", description="when your voice interrupts: while it works or speaks, only while it speaks, or never")
    follow_up_seconds: float = Field(12, ge=0, le=300, description="stay open for another request; 0 closes")
    result_seconds: float = Field(6, ge=1, le=60, description="how long a last message stays visible")
    approve: Literal["ask", "auto", "never"] = Field(
        "ask", description="ask before what is risky, or only before what deletes, pays or cannot be judged, or never: also deleting and paying are done at once")
    stop_on_mouse: int = Field(300, ge=0, description="mouse travel that stops the agent; 0 turns it off")

    keep_log: bool = Field(False, description="write down requests and actions for a week, on this computer, to find out what went wrong")
    long_tasks: bool = Field(True, description="look things up, plan and try again for what takes many minutes")
    remember_plans: bool = Field(True, description="keep plans and programs that worked, on this computer, for the next time")
    improve_skills: bool = Field(True, description="correct what it learned about a website from how requests there go")
    remember_me: bool = Field(False, description="learn lasting facts about you from what you ask, kept on this computer; needs Mem0")
    long_minutes: float = Field(20, ge=1, le=240, description="the most time a long task may take")

    pictures: bool = Field(False, description="send a picture of a window to the vision model when the app does not tell what is in it")
    vision_coordinates: Literal["thousand", "pixels"] = Field(
        "thousand", description="how the vision model counts positions")
    vision_fps: int = Field(30, ge=1, le=60, description="how often a window is watched while pictures are used")
    terminal: str = Field("", pattern=r"^[A-Za-z0-9._-]*$", description="terminal for running commands; empty: the one you use")

    @property
    def answers_in(self) -> str:
        return self.reply_language or NAMES.get(self.language[:2], "the language of GOAL")

    @property
    def hint(self) -> str:
        return HINTS.get(self.language[:2], "Speak… or type")

    @classmethod
    def load(cls, env: Mapping[str, str] = os.environ) -> Self:
        values = {k: v for k, v in _file(env).items() if k in cls.model_fields}
        values |= {k: v for k in cls.model_fields if (v := env.get(f"HYPERDIVE_{k.upper()}", "").strip())}
        try:
            return cls.model_validate(values)
        except ValidationError as e:
            problems = "; ".join(f"{p['loc'][0]}: {p['msg']}" for p in e.errors())
            raise ProviderError(f"bad settings: {problems}") from None


def without_keys(env: Mapping[str, str]) -> dict[str, str]:
    """The environment for other programs, which must never see a provider key."""
    named = {v for k, v in env.items() if k.startswith("HYPERDIVE_") and k.endswith("_KEY_ENV")}
    return {k: v for k, v in env.items() if k not in named and not k.endswith("_API_KEY")}


def config_path(env: Mapping[str, str] = os.environ) -> Path:
    return Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "hyper-dive" / "config.toml"


def _file(env: Mapping[str, str]) -> dict[str, str | int | float | bool]:
    try:
        return tomllib.loads(config_path(env).read_text())
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ProviderError(f"cannot read {config_path(env)}: {e}") from None


def export_provider_settings() -> None:
    """Make the other settings in the file visible to the code that reads the environment."""
    for name, value in _file(os.environ).items():
        if name not in Config.model_fields:
            text = str(int(value)) if isinstance(value, bool) else str(value)
            os.environ.setdefault(f"HYPERDIVE_{name.upper()}", text)
