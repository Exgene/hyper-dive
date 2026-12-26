"""An eval run counts its model calls and ends cleanly at the limit or without credits. The runs are real, with their
own processes; only the model service is a fake one on this computer."""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from evals.calls import Calls

ROOT = Path(__file__).resolve().parent.parent
SUITES = ("intent:same,player", "planning")


class Service(ThreadingHTTPServer):
    """Speaks the OpenAI protocol. One of its models never gets to an answer."""
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Answer)
        self.lock, self.asked, self.credits = threading.Lock(), 0, 10_000

    def start(self, credits: int = 10_000) -> None:
        self.asked, self.credits = 0, credits


class Answer(BaseHTTPRequestHandler):
    server: Service

    def log_message(self, *_: object) -> None: pass

    def send(self, status: int, kind: str, body: str) -> None:
        self.send_response(status)
        self.send_header("content-type", kind)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self) -> None:
        self.send(200, "application/json", "{}")

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        with self.server.lock:
            self.server.asked += 1
            broke = self.server.asked > self.server.credits
        usage = '"usage":{"prompt_tokens":100,"completion_tokens":7}'
        if broke:
            self.send(402, "application/json", '{"error":{"message":"pay first"}}')
        elif not body["stream"]:
            questions = len(re.findall(r"^\d+\. ", body["messages"][-1]["content"].split("QUESTIONS:")[-1], re.MULTILINE))
            self.send(200, "application/json", '{"choices":[{"message":{"content":"%s"}}],%s}' % ([0.5] * questions, usage))
        elif body["model"] == "slow":
            self.send(200, "text/event-stream", ": wait\n\n")
            threading.Event().wait(3)
        else:
            self.send(200, "text/event-stream", 'data: {"choices":[{"delta":{"content":"done all of it\\n"}}]}\n\ndata: {"choices":[],%s}\n\ndata: [DONE]\n\n' % usage)


@dataclass
class Evals:
    """A small project of its own to run them in, as a release would be committed and tagged there."""
    project: Path
    service: Service

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args], cwd=self.project, capture_output=True, text=True, check=True).stdout

    def run(self, *args: str) -> tuple[int, str]:
        host, port = self.service.server_address[:2]
        fake = {"FAKE_URL": f"http://{host}:{port}/v1", "JUDGE": "fake:judge", "PLANNERS": "fake:slow,fake:quick", "TRANSCRIBER": "sarvam", "SPEAKER": "sarvam", "VISION": "off", "SEARCH": "off",
                "THINKERS": "fake:quick", "EMBEDDER": "fake:quick", "PROJECT": str(self.project)}
        plain = {k: v for k, v in os.environ.items() if not k.startswith("HYPERDIVE_")}
        env = plain | {f"HYPERDIVE_{k}": v for k, v in fake.items()} | {
            "PATH": f"{self.project / 'bin'}:{os.environ['PATH']}", "XDG_CACHE_HOME": str(self.project.parent / "cache"), "PYTHONPATH": str(self.project),
            "SARVAM_API_KEY": "none", "EVAL_HOST": str(host), "EVAL_PORT": str(port)}
        done = subprocess.run([sys.executable, "-m", "evals", *args], cwd=self.project, env=env, capture_output=True, text=True, timeout=80)
        return done.returncode, done.stdout + done.stderr

    def calls(self) -> Calls:
        kept = max((self.project.parent / "cache/hyper-dive/evals").glob("*/calls.json"), key=lambda p: p.stat().st_mtime)
        return Calls.model_validate_json(kept.read_text())


@pytest.fixture
def evals(tmp_path: Path) -> Iterator[Evals]:
    project = tmp_path / "project"
    for part in ("hyperdive", "evals", "tests/lab"):
        shutil.copytree(ROOT / part, project / part, ignore=shutil.ignore_patterns("__pycache__", "releases"))
    shutil.copy(ROOT / "pyproject.toml", project)
    (project / "tests/test_nothing.py").write_text("def test_nothing(): pass\n")
    (project / "bin").mkdir()
    uv = project / "bin/uv"  # without packages of its own and without keys
    uv.write_text(f'#!/bin/sh\nwhile [ "$1" != python ]; do shift; done\nshift; exec {sys.executable} "$@"\n')
    uv.chmod(0o755)
    service = Service()
    threading.Thread(target=service.serve_forever, daemon=True).start()
    made = Evals(project, service)
    made.git("init", "-q")
    made.git("add", ".")
    made.git("commit", "-q", "-m", "all")
    yield made
    service.shutdown()
    service.server_close()


def test_a_run_counts_its_calls_and_ends_cleanly(evals: Evals) -> None:
    service = evals.service
    _, said = evals.run("run", *SUITES)
    whole = evals.calls()
    assert "not known yet" in said and not whole.stopped
    assert whole.calls == service.asked == sum(r.calls for r in whole.rounds)
    used = {(u.role, u.service): u for u in whole.used}
    judge, slow, quick = used["judge", "fake judge"], used["planner", "fake slow"], used["planner", "fake quick"]
    assert judge.read == 100 * judge.calls and not judge.abandoned
    assert slow.abandoned == slow.calls == quick.calls > 0 and quick.written == 7 * (quick.calls - quick.abandoned)

    halfway = whole.rounds[0].calls + whole.rounds[1].calls + 5  # both cases of intent are done, planning has begun
    for limit, credits in ((halfway, 10_000), (0, halfway)):
        service.start(credits)
        code, said = evals.run("run", *SUITES, "--max-calls", str(limit))
        cut = evals.calls()
        assert code and f"about {whole.calls} calls" in said and ("PROBABLY BE CUT SHORT" in said) == bool(limit)
        assert (f"the limit of {limit} calls was reached" if limit else "credits are used up") in cut.stopped and cut.stopped in said
        # Those already on their way when the credits ran out still arrive. The limit is exact.
        assert cut.calls == service.asked and (cut.calls == limit if limit else halfway < cut.calls <= halfway + 4)
        report = {line.split("|")[1].strip(): line for line in said.splitlines() if line.startswith("| ")}
        assert "not run" not in report["intent"] and "**planning** not run: all" in said and "1 of 1 cases not run" in report["planning"]
        assert "failed: all" not in said and "Gave no result" not in said

    service.start()
    version = re.search(r'^version = "(.*)"', (evals.project / "pyproject.toml").read_text(), re.MULTILINE)
    assert version
    code, said = evals.run("release", f"v{version[1]}", "--max-calls", "3")
    assert code and "NOT RELEASED" in said and service.asked == 3
    assert not evals.git("tag") and not (evals.project / "evals/releases").exists()
    assert [("cut-short" in p.name) for p in (evals.project.parent / "cache/hyper-dive/evals").glob("v*")] == [True]  # so it may be tried again
    service.start()
    code, said = evals.run("compare", "judge", "fake:one", "fake:two", "--only", "intent:player", "--max-calls", "3")
    assert code and "fake:one (cut short)" in said and "| fake:two | not run |" in said
