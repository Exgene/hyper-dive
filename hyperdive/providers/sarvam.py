"""Sarvam: planner models, Prism decisions and Bulbul speech."""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import BaseModel

from ..types import Judge, ProviderError, Transcriber
from .http import JSON, Connections
from .openai import ChatJudge, Endpoint, OpenAIEmbedder, OpenAIPlanner
from .registry import Choice, Effort, Env, Provider, api_key, register
from .text import RATE, speakable

BASE = "https://api.sarvam.ai"
KEY = "SARVAM_API_KEY"
JUDGE_MODEL = "sarvam-prism"
DECISION_MODELS = (JUDGE_MODEL, "clef")  # these return probabilities; others only chat
PUBLIC_VOICE_MODEL = "bulbul:v4-flash"
# These think first unless told not to, which would cost seconds.
THINKERS = ("qwen", "deepseek")


def auth(key: str) -> dict[str, str]:
    return {"api-subscription-key": key}


def chat(key: str, model: str, effort: Effort | None = None) -> Endpoint:
    if effort is None and (model.startswith(THINKERS) or model == "sarvam-105b"):
        effort = "none"
    if effort is None and model.startswith("glm"):
        effort = "low"  # it cannot be told not to think, and unasked it thinks until no room is left for the answer
    # Same id every time, so the long system prompt can stay cached (gemma4 only).
    headers = auth(key) | {"x-session-affinity": str(uuid.uuid4())}
    return Endpoint("Sarvam", f"{BASE}/v2", model, headers, effort)


class YesNoQuestion(BaseModel):
    type: Literal["noul"] = "noul"
    instructions: str


class JudgeRequest(BaseModel):
    model: str
    state: str
    questions: dict[str, YesNoQuestion]


class YesNoAnswer(BaseModel):
    noul: float


class JudgeReply(BaseModel):
    answers: dict[str, YesNoAnswer]


class SarvamJudge:
    BUSY = (0.15, 0.3, 0.6)  # seconds until it is asked again

    def __init__(self, key: str, model: str = JUDGE_MODEL,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.model = model
        self.net = Connections(f"Sarvam {model}", f"{BASE}/v2/", auth(key), size=3,
                               read_timeout=4, transport=transport)

    async def judge(self, state: str, questions: list[str]) -> list[float]:
        """Up to about 40 questions take the same time as one."""
        if not questions:
            return []
        names = [f"q{i}" for i in range(len(questions))]
        request = JudgeRequest(model=self.model, state=state, questions={
            n: YesNoQuestion(instructions=q) for n, q in zip(names, questions, strict=True)})
        with self.net.request():
            # Too many at once are refused within 0.1 s. Whoever asks has a time limit of their own.
            for wait in (*self.BUSY, None):
                r = await self.net.http.post("systemone", content=request.model_dump_json(), headers=JSON)
                if wait is None or r.status_code not in (429, 503):
                    break
                await asyncio.sleep(wait)
            await self.net.check(r)
            answers = JudgeReply.model_validate_json(r.content).answers
        if not answers.keys() >= set(names):
            raise ProviderError(f"{self.net.name} skipped a question")
        return [answers[n].noul for n in names]

    async def warm(self) -> None:
        await self.net.warm()

    async def aclose(self) -> None:
        await self.net.aclose()


@dataclass(frozen=True)
class Script:
    first: int
    last: int
    language: str
    voice: str


LATIN = Script(0x0000, 0x024F, "en-IN", "aparna_en_companion")
SCRIPTS = (
    Script(0x0900, 0x097F, "hi-IN", "simran_hi_assistant"),
    Script(0x0980, 0x09FF, "bn-IN", "simran_hi_assistant"),
    Script(0x0A00, 0x0A7F, "pa-IN", "harpreet_pa_narration"),
    Script(0x0A80, 0x0AFF, "gu-IN", "simran_hi_assistant"),
    Script(0x0B00, 0x0B7F, "od-IN", "simran_hi_assistant"),
    Script(0x0B80, 0x0BFF, "ta-IN", "gokul_ta_narration"),
    Script(0x0C00, 0x0C7F, "te-IN", "kavitha_te_narration"),
    Script(0x0C80, 0x0CFF, "kn-IN", "suchitra_kn_narration"),
    Script(0x0D00, 0x0D7F, "ml-IN", "simran_hi_assistant"),
)


def script_of(text: str) -> Script:
    """The Indian script used most, or English when there is none."""
    counts = {s: sum(s.first <= ord(c) <= s.last for c in text) for s in SCRIPTS}
    best = max(SCRIPTS, key=lambda s: counts[s])
    return best if counts[best] else LATIN


class SpeechRequest(BaseModel):
    text: str
    language_code: str
    speaker: str
    model: str
    output_audio_codec: str = "linear16"
    speech_sample_rate: int = RATE


class SarvamSpeaker:
    def __init__(self, key: str, model: str = PUBLIC_VOICE_MODEL,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.model = model
        self.net = Connections("Sarvam voice", f"{BASE}/", auth(key), size=1, read_timeout=10,
                               warm_path="v2/models", transport=transport)

    async def stream(self, text: str) -> AsyncGenerator[bytes]:
        text, started = speakable(text), False
        if not text:
            return
        try:
            async for chunk in self._request(text, self.model):
                started = True
                yield chunk
        except ProviderError:
            # A limited-access model can be busy or withdrawn: use the public one instead.
            if started or self.model == PUBLIC_VOICE_MODEL:
                raise
            async for chunk in self._request(text, PUBLIC_VOICE_MODEL):
                yield chunk

    async def _request(self, text: str, model: str) -> AsyncGenerator[bytes]:
        script = script_of(text)
        request = SpeechRequest(text=text, language_code=script.language, speaker=script.voice, model=model)
        with self.net.request():
            async with self.net.http.stream(
                    "POST", "text-to-speech/stream", content=request.model_dump_json(), headers=JSON) as r:
                await self.net.check(r)
                async for chunk in r.aiter_bytes():
                    yield chunk

    async def warm(self) -> None:
        await self.net.warm()

    async def aclose(self) -> None:
        await self.net.aclose()


def _key(env: Env) -> str:
    return api_key(KEY, env, "https://indus.sarvam.ai/key-management")


def _planner(choice: Choice, env: Env) -> OpenAIPlanner:
    return OpenAIPlanner(chat(_key(env), choice.required_model(), choice.effort))


def _judge(choice: Choice, env: Env) -> Judge:
    model = choice.model or JUDGE_MODEL
    if model in DECISION_MODELS:
        return SarvamJudge(_key(env), model)
    return ChatJudge(chat(_key(env), model, choice.effort))


def _transcriber(choice: Choice, env: Env) -> Transcriber:
    from .sarvam_stt import MODEL, SarvamTranscriber
    return SarvamTranscriber(_key(env), choice.model or MODEL)


def _speaker(choice: Choice, env: Env) -> SarvamSpeaker:
    model = choice.model or env.get("HYPERDIVE_TTS_MODEL", "").strip() or PUBLIC_VOICE_MODEL
    return SarvamSpeaker(_key(env), model)


def _embedder(choice: Choice, env: Env) -> OpenAIEmbedder:
    return OpenAIEmbedder(chat(_key(env), choice.model or "embeddinggemma-2"))


register(Provider("sarvam", planner=_planner, judge=_judge, transcriber=_transcriber, speaker=_speaker,
                  vision=_planner, embedder=_embedder))
