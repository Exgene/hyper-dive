import ast
import asyncio
import json
import re
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import ModuleType

import httpx
import pytest

from hyperdive.providers import (Choice, Provider, RacingPlanner, Settings, load_planner, load_providers,
                                 register, speakable)
from hyperdive.providers.openai import ChatJudge, Endpoint, OpenAIPlanner, OpenAISpeaker
from hyperdive.providers.registry import REGISTRY
from hyperdive.providers.sarvam import PUBLIC_VOICE_MODEL, SarvamJudge, SarvamSpeaker, chat, script_of
from hyperdive.providers.text import MAX_CHARS
from hyperdive.types import ChatMessage, ProviderError

ASK = [ChatMessage("user", "open a tab")]
ENV = {"SARVAM_API_KEY": "k"}


async def read(stream) -> str:
    return "".join([x async for x in stream])


def sse(*events) -> str:
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"


def delta(text):
    return {"choices": [{"delta": {"content": text}}]}


def replies(status=200, **kw):
    return httpx.MockTransport(lambda _: httpx.Response(status, **kw))


def sarvam_planner(model, transport):
    return OpenAIPlanner(chat("k", model), transport)


# --- planner ---

async def test_sarvam_planner_request_and_stream():
    seen: list[httpx.Request] = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, text=": ping\n\n" + sse(
            {"choices": [{"delta": {"role": "assistant", "content": None}}]},
            delta("cli"), delta("ck 1"), {"choices": [], "usage": {"total_tokens": 3}}))
    p = sarvam_planner("qwen38-27b", httpx.MockTransport(handler))
    assert await read(p.stream(ASK)) == "click 1"
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://api.sarvam.ai/v2/chat/completions"
    assert seen[0].headers["api-subscription-key"] == "k"
    assert body["reasoning_effort"] == "none" and body["max_tokens"] == 300 and body["stream"]
    assert body["messages"] == [{"role": "user", "content": "open a tab"}]
    await p.aclose()


async def test_openai_flavour_of_the_request():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, text=sse(delta("done")))
    p = OpenAIPlanner(Endpoint("openai", "https://x.test/v1", "m", {"authorization": "Bearer k"}, "low", True),
                      httpx.MockTransport(handler))
    assert await read(p.stream(ASK)) == "done"
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://x.test/v1/chat/completions"
    assert body["max_completion_tokens"] == 300 and body["reasoning_effort"] == "low"
    assert "max_tokens" not in body and "temperature" not in body
    await p.aclose()


@pytest.mark.parametrize("transport,message", [
    (replies(402, json={"error": {"message": "no credit"}}), r"out of credits \(402\) no credit"),
    (replies(403, text="nope"), "key rejected"),
    (replies(500, json={"error": "boom"}), "request failed.*boom"),
    (replies(text=sse({"error": {"message": "overloaded"}})), "overloaded"),
    (replies(text="data: {broken\n\n"), "could not be read")])
async def test_planner_errors_are_readable(transport, message):
    p = sarvam_planner("gemma4", transport)
    with pytest.raises(ProviderError, match=message):
        await read(p.stream(ASK))
    await p.aclose()


@pytest.mark.parametrize("error,message", [
    (httpx.ReadTimeout("x"), "in time"), (httpx.ConnectError("no route"), "cannot reach.*no route")])
async def test_network_failures_are_provider_errors(error, message):
    def handler(_):
        raise error
    p = sarvam_planner("gemma4", httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match=message):
        await read(p.stream(ASK))
    await p.warm()  # must stay quiet
    await p.aclose()


async def test_abandoned_stream_refills_the_pool_and_finished_one_does_not():
    warmed = []

    def handler(req):
        if req.method == "GET":
            warmed.append(req.url.path)
            return httpx.Response(200)
        return httpx.Response(200, text=sse(delta("click 1\n"), delta("done")))
    p = sarvam_planner("gemma4", httpx.MockTransport(handler))
    await read(p.stream(ASK))
    await asyncio.sleep(0.01)
    assert not warmed
    stream = p.stream(ASK)
    await anext(stream)
    await stream.aclose()
    await asyncio.sleep(0.01)
    assert warmed == ["/v2/models"] * 2
    await p.aclose()


# --- race ---

class Fake:
    def __init__(self, *pieces: str, delay=0.0, gap=0.0, error: Exception | None = None):
        self.pieces, self.delay, self.gap, self.error = pieces, delay, gap, error
        self.closed = self.warmed = self.completed = False

    async def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str]:
        try:
            await asyncio.sleep(self.delay)
            for piece in self.pieces:
                yield piece
                await asyncio.sleep(self.gap)
            if self.error:
                raise self.error
            self.completed = True
        finally:
            self.closed = True

    async def warm(self): self.warmed = True
    async def aclose(self): pass


async def test_first_complete_command_wins_and_answers_are_never_mixed():
    # The first model starts sooner but finishes its first line later.
    a = Fake("cli", "ck 1\n", "type a\n", gap=0.05)
    b = Fake("click 2\n", "type b\n", "done b", delay=0.01, gap=0.06)
    race = RacingPlanner([a, b])
    assert await read(race.stream(ASK)) == "click 2\ntype b\ndone b"
    await race.aclose()
    assert a.closed and not a.completed


@pytest.mark.parametrize("bad", [
    Fake(error=ProviderError("down")), Fake("I will click now\n"), Fake(), Fake("```\n"),
    Fake(delay=60), Fake("click", delay=0, gap=60), Fake(error=KeyError("bug"))])
async def test_a_bad_racer_does_not_hurt(bad):
    start = time.monotonic()
    race = RacingPlanner([bad, Fake("click 3\n", "done", delay=0.02)])
    assert await read(race.stream(ASK)) == "click 3\ndone"
    assert time.monotonic() - start < 0.5
    await race.aclose()
    assert bad.closed


async def test_first_line_counts_even_when_the_same_piece_has_a_bad_second_line():
    race = RacingPlanner([Fake("click 1\nnonsense here\n"), Fake("click 2\n", delay=0.05)])
    assert await read(race.stream(ASK)) == "click 1\nnonsense here\n"
    await race.aclose()


async def test_tie_goes_to_the_first_planner_and_the_loser_is_closed():
    a, b = Fake("click 1\n"), Fake("click 2\n")
    race = RacingPlanner([a, b])
    assert await read(race.stream(ASK)) == "click 1\n"
    await race.aclose()
    assert b.closed and not b.completed


async def test_all_failing_raises_one_error():
    race = RacingPlanner([Fake(error=ProviderError("down")), Fake("nonsense\n")])
    with pytest.raises(ProviderError, match="every model failed: down; unknown command"):
        await read(race.stream(ASK))
    slow = RacingPlanner([Fake(delay=60), Fake(delay=60)], patience=0.02)
    with pytest.raises(ProviderError, match="no model answered"):
        await read(slow.stream(ASK))
    await slow.aclose()
    assert all(p.closed for p in slow.planners)


async def test_winner_failing_later_does_not_switch_models():
    race = RacingPlanner([Fake("click 1\n", error=ProviderError("cut")), Fake("click 2\n", delay=0.01)])
    got = []
    with pytest.raises(ProviderError, match="cut"):
        async for piece in race.stream(ASK):
            got.append(piece)
    assert got == ["click 1\n"]
    await race.aclose()


async def test_cancelling_the_reader_stops_every_model():
    planners = [Fake(delay=60), Fake("click", gap=60)]
    race = RacingPlanner(planners)
    task = asyncio.create_task(read(race.stream(ASK)))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await race.aclose()
    assert all(p.closed for p in planners)


async def test_race_warms_everyone():
    race = RacingPlanner([Fake(), Fake()])
    await race.warm()
    assert all(p.warmed for p in race.planners)


# --- judge ---

async def test_judge_keeps_question_order():
    def handler(req):
        asked = json.loads(req.content)["questions"]
        assert asked["q1"] == {"type": "noul", "instructions": "b?"}
        return httpx.Response(200, json={"answers": {
            q: {"type": "noul", "noul": int(q[1:]) / 10} for q in reversed(asked)}})
    j = SarvamJudge("k", transport=httpx.MockTransport(handler))
    assert await j.judge("s", ["a?", "b?", "c?"]) == [0.0, 0.1, 0.2]
    assert await j.judge("s", []) == []
    await j.aclose()


@pytest.mark.parametrize("reply,message", [
    ({"answers": {}}, "skipped"), ({"answers": {"q0": {}}}, "could not be read")])
async def test_judge_bad_replies(reply, message):
    j = SarvamJudge("k", transport=replies(json=reply))
    with pytest.raises(ProviderError, match=message):
        await j.judge("s", ["a?"])
    await j.aclose()


def says(text):
    return replies(json={"choices": [{"message": {"content": text}}]})


@pytest.mark.parametrize("text", ["[0.1, 1]", "```json\n[0.1, 1]\n```"])
async def test_chat_judge(text):
    j = ChatJudge(Endpoint("x", "http://x/v1", "m"), says(text))
    assert await j.judge("s", ["a?", "b?"]) == [0.1, 1.0]
    await j.aclose()


@pytest.mark.parametrize("text", [
    None, "", "yes, no", "[0.1]", "[0.1, 0.2, 0.3]", "[0.1, 1.5]", "[-0.1, 0]", "[0.1, NaN]", '[0.1, "0.2"]',
    "[0.1, true]", "[0.1, null]", "[0.1, 0.", "Sure: [0.1, 0.2]", '{"a": 0.1}'])
async def test_chat_judge_refuses_anything_malformed(text):
    j = ChatJudge(Endpoint("x", "http://x/v1", "m"), says(text))
    with pytest.raises(ProviderError):
        await j.judge("s", ["a?", "b?"])
    await j.aclose()


# --- voice ---

@pytest.mark.parametrize("text,lang", [
    ("हो गया, Chrome खुल गया", "hi-IN"), ("ಆಯ್ತು", "kn-IN"), ("முடிந்தது", "ta-IN"),
    ("Done", "en-IN"), ("", "en-IN")])
def test_language_follows_script(text, lang):
    assert script_of(text).language == lang


def test_speakable():
    assert speakable("<shout>hi [LAUGH] **there**") == "hi there"
    out = speakable("यह एक वाक्य है। " * 60)
    assert len(out) <= MAX_CHARS and out.endswith("।")


async def test_speaker_falls_back_to_the_public_model_and_reports_errors():
    used = []

    def handler(req):
        body = json.loads(req.content)
        used.append(body["model"])
        assert body["speaker"] == "suchitra_kn_narration" and body["text"] == "ಆಯ್ತು"
        return httpx.Response(429) if used[-1] == "beta" else httpx.Response(200, content=b"ok")
    s = SarvamSpeaker("k", "beta", httpx.MockTransport(handler))
    assert b"".join([c async for c in s.stream("**ಆಯ್ತು**")]) == b"ok"
    assert used == ["beta", PUBLIC_VOICE_MODEL]
    assert [c async for c in s.stream("[LAUGH]")] == [] and len(used) == 2
    await s.aclose()
    s = SarvamSpeaker("k", transport=replies(422, text="not enabled"))
    with pytest.raises(ProviderError, match="422.*not enabled"):
        [c async for c in s.stream("Done")]
    await s.aclose()


async def test_openai_speaker():
    def handler(req):
        assert req.url.path == "/v1/audio/speech"
        assert json.loads(req.content) == {"model": "m", "voice": "v", "input": "hi", "response_format": "pcm"}
        return httpx.Response(200, content=b"ok")
    s = OpenAISpeaker(Endpoint("x", "http://x/v1", "m"), "v", httpx.MockTransport(handler))
    assert b"".join([c async for c in s.stream("*hi*")]) == b"ok"
    await s.aclose()


async def test_speaker_does_not_restart_after_audio_began():
    class Cut(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"abcd"
            raise httpx.ReadError("cut")
    s = SarvamSpeaker("k", "beta", httpx.MockTransport(lambda _: httpx.Response(200, stream=Cut())))
    got = []
    with pytest.raises(ProviderError, match="cut"):
        async for c in s.stream("Done"):
            got.append(c)
    assert got == [b"abcd"]
    await s.aclose()


# --- settings ---

@pytest.mark.parametrize("text,choice", [
    ("sarvam", Choice("sarvam")), ("sarvam:gemma4", Choice("sarvam", "gemma4")),
    (" Ollama:qwen3:8b@low", Choice("ollama", "qwen3:8b", "low")),
    ("x:@cf/meta/llama", Choice("x", "@cf/meta/llama"))])
def test_choice(text, choice):
    assert Choice.parse(text) == choice


def test_settings_defaults():
    s = Settings.from_env({"HYPERDIVE_JUDGE": " "})
    assert [p.model for p in s.planners] == ["qwen38-27b", "gemma4"]
    assert s.judge == s.transcriber == s.speaker == Choice("sarvam") and s.speak and s.vision is None


@pytest.fixture
def fake_modules(monkeypatch):
    """The transcriber is written elsewhere: only its signature matters here."""
    stt = ModuleType("hyperdive.providers.sarvam_stt")
    stt.MODEL = "default"
    stt.SarvamTranscriber = lambda api_key, model: (api_key, model)
    monkeypatch.setitem(sys.modules, stt.__name__, stt)


async def test_default_providers(fake_modules):
    ai = load_providers(ENV | {"HYPERDIVE_TTS_MODEL": "v"})
    assert isinstance(ai.planner, RacingPlanner) and isinstance(ai.judge, SarvamJudge)
    assert ai.transcriber == ("k", "default") and ai.vision is None
    assert isinstance(ai.speaker, SarvamSpeaker) and ai.speaker.model == "v"
    assert load_providers(ENV | {"HYPERDIVE_SPEAK": "0"}).speaker is None
    ai = load_providers(ENV | {"HYPERDIVE_JUDGE": "sarvam:gemma4", "HYPERDIVE_VISION": "sarvam:gemma4",
                               "HYPERDIVE_TRANSCRIBER": "sarvam:other"})
    assert ai.transcriber == ("k", "other")
    assert isinstance(ai.judge, ChatJudge)
    assert isinstance(ai.vision, OpenAIPlanner)
    assert str(ai.vision.net.http.base_url) == "https://api.sarvam.ai/v2/"
    with pytest.raises(ProviderError, match="https://indus.sarvam.ai/key-management"):
        load_providers({})


ROLES = ("PLANNERS", "JUDGE", "TRANSCRIBER", "SPEAKER", "VISION")


def test_third_party_provider_for_every_role_needs_no_sarvam_key(monkeypatch):
    def build(role):
        return lambda choice, env: (role, choice.model, env["ACME_KEY"])
    monkeypatch.setitem(REGISTRY, "acme", None)  # so the registration is undone afterwards
    register(Provider("acme", *(build(r) for r in ROLES)))
    ai = load_providers({f"HYPERDIVE_{r}": f"acme:{r.lower()}-1" for r in ROLES} | {"ACME_KEY": "a"})
    assert [ai.planner, ai.judge, ai.transcriber, ai.speaker, ai.vision] == [
        (r, f"{r.lower()}-1", "a") for r in ROLES]


@pytest.mark.parametrize("role", ROLES)
def test_each_role_is_chosen_on_its_own(role, monkeypatch, fake_modules):
    marker = object()
    monkeypatch.setitem(REGISTRY, "acme", Provider("acme", *[lambda choice, env: marker] * 5))
    ai = load_providers(ENV | {f"HYPERDIVE_{role}": "acme"})
    chosen = [r for r, p in zip(ROLES, (ai.planner, ai.judge, ai.transcriber, ai.speaker, ai.vision))
              if p is marker]
    assert chosen == [role]


async def test_compatible_services_come_from_settings_alone(fake_modules):
    def planner(text, **env):
        return load_planner(Settings.from_env({"HYPERDIVE_PLANNERS": text}).planners, env)
    p = planner("groq:m", GROQ_API_KEY="g")
    assert isinstance(p, OpenAIPlanner) and p.net.http.headers["authorization"] == "Bearer g"
    p = planner("ollama:m")
    assert isinstance(p, OpenAIPlanner) and "authorization" not in p.net.http.headers
    box = {"HYPERDIVE_MY_BOX_URL": "http://box/v1", "HYPERDIVE_MY_BOX_KEY_ENV": "BOX", "BOX": "b"}
    p = planner("my-box:m,ollama:n", **box)
    assert isinstance(p, RacingPlanner) and str(p.planners[0].net.http.base_url) == "http://box/v1/"
    ai = load_providers(ENV | box | {
        "HYPERDIVE_JUDGE": "my-box:j", "HYPERDIVE_SPEAKER": "my-box:s", "HYPERDIVE_MY_BOX_VOICE": "v",
        "HYPERDIVE_VISION": "my-box:see"})
    assert isinstance(ai.judge, ChatJudge) and isinstance(ai.speaker, OpenAISpeaker)
    assert ai.speaker.voice == "v" and ai.vision.endpoint.model == "see"


@pytest.mark.parametrize("env,message", [
    ({"HYPERDIVE_PLANNERS": "sarvam"}, "sarvam:model"), ({"HYPERDIVE_PLANNERS": ","}, "HYPERDIVE_PLANNERS"),
    ({"HYPERDIVE_SPEAK": "perhaps"}, "HYPERDIVE_SPEAK"), ({"HYPERDIVE_JUDGE": "nope:m"}, "HYPERDIVE_NOPE_URL"),
    ({"HYPERDIVE_JUDGE": "openai:m"}, "OPENAI_API_KEY is not set"),
    ({"HYPERDIVE_TRANSCRIBER": "ollama:m"}, "cannot be used as transcriber. Available: sarvam$")])
def test_bad_settings(env, message, fake_modules):
    with pytest.raises(ProviderError, match=message):
        load_providers(ENV | env)


def test_nothing_outside_the_package_names_a_model_or_address():
    pattern = re.compile(r"(https?|wss?)://|api\.sarvam|sarvam[-_]?(105b|prism|m\b)|bulbul|saaras|saarika|qwen"
                         r"|gemma|deepseek|glm\d|kimi|\bgpt-|llama|claude|gemini|whisper", re.IGNORECASE)
    root = Path(__file__).parent.parent / "hyperdive"
    found = []
    for path in root.glob("*.py"):
        if path.name in set():
            continue
        tree = ast.parse(path.read_text())
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
                and n.body and isinstance(n.body[0], ast.Expr)}
        found += [f"{path.name}:{n.lineno} {n.value[:60]!r}" for n in ast.walk(tree)
                  if isinstance(n, ast.Constant) and isinstance(n.value, str)
                  and id(n) not in docs and pattern.search(n.value)]
    assert not found


async def test_pictures_are_sent_in_the_common_format():
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"look"}}]}\n\ndata: [DONE]\n\n')
    p = OpenAIPlanner(Endpoint("x", "http://x/v1", "m"), httpx.MockTransport(handler))
    assert [t async for t in p.stream([ChatMessage("system", "s"), ChatMessage("user", "u", b"jpg")])] == ["look"]
    plain, rich = seen[0]["messages"]
    assert plain == {"role": "system", "content": "s"}
    assert rich["content"][0]["image_url"]["url"] == "data:image/jpeg;base64,anBn" and rich["content"][1]["text"] == "u"
    await p.aclose()
