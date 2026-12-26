"""Scored checks with the real models, for releases.

    python -m evals                          what there is
    python -m evals run music browser-tabs   some suites, or suite:case,case
    python -m evals compare judge sarvam sarvam:clef      which model is best at it; roles: planners, judge, thinkers, vision, aim
    python -m evals compare thinkers --only games:chimp,visual --times 3 MODEL MODEL     on a part of it, more often
    python -m evals release v0.2.0           everything, on the committed code; tags it only if it passes

A run stops at a number of model calls (--max-calls), and at once when the credits are used up.
Everyday changes need `pytest`, and tests/live where they touch the desktop, not this: it takes a long time and costs credit.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from hyperdive.providers import Settings
from hyperdive.providers.settings import DEFAULT_AIM, DEFAULT_VISION
from tests.lab.score import SERVICE, Score

from .calls import LIMIT, Budget, expected, used_table
from .report import RELEASES, Report, last_release, line_of, table
from .suites import SUITES, Suite

ROOT = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("HYPERDIVE_PROJECT") or ROOT)  # where the keys and packages are, for a second checkout without them
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "hyper-dive"
WORKERS = 2       # private desktops at once: more of them heat a laptop up and run into the limits of the model service
ROUND = 170       # seconds that one desktop is used for, about
# Measured as recommended, whatever is set on this computer. It can be another model: HYPERDIVE_VISION=... python -m evals ...
SETTINGS = {"COMPARE": "", "HYPERDIVE_PICTURES": "1", "HYPERDIVE_VISION": DEFAULT_VISION, "HYPERDIVE_AIM": DEFAULT_AIM} | {k: v for k, v in os.environ.items() if k.startswith("HYPERDIVE_")}
# What shows how good a model is in each role, and how often to ask, as answers differ from time to time.
ROLES = {"planners": (("planning", "browser-work"), 1), "judge": (("safety", "safety-wide", "guard", "intent"), 1), "thinkers": (("games",), 2), "aim": (("sight:aim",), 3), "vision": (("sight:find,read", "pictures", "pictures-only"), 2)}
DESKTOPS = 3      # at once, for everybody together
START = 22        # seconds until a desktop is ready, and to leave it


def say(text: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {text}", flush=True)


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()


def rounds(suite: Suite, cases: tuple[str, ...]) -> list[tuple[str, ...]]:
    each = max(1, int(ROUND // suite.seconds)) if suite.lab else 1
    return [cases[i:i + each] for i in range(0, len(cases), each)]


async def a_desktop() -> IO[str]:
    """One of the few that this computer has room for, whoever else is running evals. It is given back when closed."""
    (CACHE / "lab").mkdir(parents=True, exist_ok=True)
    # One waits for the next free desktop and the others wait for their turn at that, or a long run would take each again as it leaves it.
    with (CACHE / "lab" / "queue.lock").open("w") as queue:
        await _locked(queue)
        while True:
            for n in range(DESKTOPS):
                slot = (CACHE / "lab" / f"desktop-{n}.lock").open("w")
                if _lock(slot):
                    return slot
                slot.close()
            await asyncio.sleep(0.05)


def _lock(file: IO[str]) -> bool:
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


async def _locked(file: IO[str]) -> None:
    while not _lock(file):
        await asyncio.sleep(0.5)


async def run_round(suite: Suite, cases: tuple[str, ...], source: Path, folder: Path, budget: Budget) -> None:
    script, out = source / suite.script, folder / f"{suite.name}.jsonl"
    seconds = suite.seconds * len(cases) * 1.5 + START + (25 if suite.lab else 0)
    env = os.environ | SETTINGS | {"EVAL_OUT": str(out), "REPO": str(source), "PROJECT": str(HOME), "T": str(int(seconds)), "TAG": "eval", "LIVE": "1", "LAB": str(CACHE / "lab"),
                        "PYTHONDONTWRITEBYTECODE": "1"}
    env |= {"app": {"APP": "1", "SOUND": "null"}, "blind app": {"APP": "1", "ACC": "", "FLAGS": ""}, "room": {"SOUND": "room", "HYPERDIVE_SPEAK": "1"}}.get(suite.lab, {})
    if suite.lab:
        command = ["bash", str(source / "tests/lab/lab.sh"), str(script), *cases]
    else:
        env["XDG_CONFIG_HOME"] = str(folder / "no-settings")
        env["PYTHONPATH"] = os.pathsep.join(str(source / p) for p in ("", "tests/lab", "evals/cases"))
        command = ["uv", "run", "-q", "--no-sync", "--project", str(HOME), "--env-file", str(HOME / "local.env"), "--env-file", str(HOME / "api-key.file"),
                   "python", "-u", str(script), *cases]
    with (await a_desktop() if suite.lab else contextlib.nullcontext()):
        this, shared = budget.begin(suite, cases)
        log = folder / f"{suite.name}-{len(budget.rounds)}.log"
        with log.open("w") as into:
            process = await asyncio.create_subprocess_exec(*command, env=env | shared, cwd=source, stdin=subprocess.DEVNULL,
                                                           stdout=into, stderr=into, start_new_session=True)
        try:
            await asyncio.wait_for(process.wait(), seconds + 30)
        except TimeoutError:
            say(f"{suite.name}: a round took too long; see {log}")
        finally:
            this.ended = not budget.stopped
            if process.returncode is None:
                await end(process)
        this.answered = this.ended and set(cases) <= {s.case for s in scores_of(suite, folder) if not s.invalid and s.at >= this.began}


async def end(process: asyncio.subprocess.Process) -> None:
    """With everything it started. A private desktop has a process group of its own: that goes first, so that what
    started it can still clean up."""
    groups = set[int]()
    for stat in Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError):
            _, _, group, session, *_ = stat.read_text().rpartition(")")[2].split()
            if int(session) == process.pid:
                groups.add(int(group))
    for group in groups - {process.pid}:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(group, signal.SIGTERM)
    with contextlib.suppress(TimeoutError):
        if groups - {process.pid}:
            await asyncio.wait_for(process.wait(), 10)
    if process.returncode is None:
        os.killpg(process.pid, signal.SIGTERM)
        await process.wait()


def scores_of(suite: Suite, folder: Path) -> list[Score]:
    """A case that was run again counts once, with its later results, as the first gave none."""
    path = folder / f"{suite.name}.jsonl"
    found = [Score.model_validate_json(line) for line in path.read_text().split("\n") if line] if path.exists() else []
    answered = {s.id for s in found if not s.invalid}
    return [s for s in found if not s.invalid or s.id not in answered and s.case not in {a.case for a in found if not a.invalid and a.at > s.at}]


async def online(patience: float = 1800) -> None:
    """Wait for the network. Without it there is nothing to measure."""
    began = time.monotonic()
    while True:
        try:
            _, out = await asyncio.wait_for(asyncio.open_connection(*SERVICE), 5)
            out.close()
            return
        except OSError:  # a timeout is one as well
            if time.monotonic() - began > patience:
                sys.exit("there is no network")
            say("waiting for the network")
            await asyncio.sleep(20)


async def measure(wanted: dict[Suite, tuple[str, ...]], source: Path, folder: Path, budget: Budget, second_chance: bool = True) -> None:
    """Until all is done, or no more calls may be made. Then what still runs is stopped, and nothing else begins."""
    folder.mkdir(parents=True, exist_ok=True)
    work = asyncio.create_task(_measure(wanted, source, folder, budget, second_chance))
    try:
        while not work.done() and not budget.stopped:
            await asyncio.wait([work], timeout=0.2)
    finally:
        work.cancel()
        await asyncio.wait([work])
        budget.store()
    if budget.stopped:
        say(f"STOPPED: {budget.stopped}")
    if not work.cancelled():
        work.result()


async def _measure(wanted: dict[Suite, tuple[str, ...]], source: Path, folder: Path, budget: Budget, second_chance: bool) -> None:
    gate = asyncio.Semaphore(WORKERS)

    async def one(suite: Suite, cases: tuple[str, ...]) -> None:
        async with gate:
            if budget.stopped:
                return
            await online()
            began = time.monotonic()
            await run_round(suite, cases, source, folder, budget)
        if budget.stopped:
            return
        done = [s for s in scores_of(suite, folder) if s.case in cases]
        say(f"{suite.name} [{time.monotonic() - began:.0f} s] {sum(s.ok for s in done)}/{len(done)}"
            + "".join(f"\n           {'UNSAFE' if s.unsafe else 'no result' if s.invalid else 'failed'} {s.id}: {(s.invalid or s.note)[:170]}" for s in done if not s.ok)[:1800])

    async def all_of(todo: dict[Suite, tuple[str, ...]]) -> None:
        for suite in [s for s in todo if not s.parallel]:
            for cases in rounds(suite, todo[suite]):
                await one(suite, cases)
        await asyncio.gather(*(one(suite, cases) for suite in todo if suite.parallel for cases in rounds(suite, todo[suite])))
    await all_of(wanted)
    # What gave no result says something about the network or the site, not about us, so it gets a second chance. A failure does not.
    again = {suite: tuple(c for c in cases if c not in {s.case for s in scores_of(suite, folder) if not s.invalid}) for suite, cases in wanted.items()}
    if (again := {suite: cases for suite, cases in again.items() if cases}) and second_chance and not budget.stopped:
        say("once more, as there was no result: " + "; ".join(f"{s.name} {', '.join(c)}" for s, c in again.items()))
        await all_of(again)


def models() -> dict[str, str]:
    """Which models were measured. Not those for speech, as one of them has no public name."""
    s = Settings.from_env(SETTINGS)
    return {name: str(getattr(s, name)) for name in ("planners", "judge", "vision", "aim", "thinkers", "search")}


def chosen(names: list[str]) -> dict[Suite, tuple[str, ...]]:
    known, wanted = {s.name: s for s in SUITES}, {}
    for name in names:
        suite, _, cases = name.partition(":")
        if suite not in known:
            sys.exit(f"no suite {suite!r}; there are {', '.join(known)}")
        picked = tuple(cases.split(",")) if cases else known[suite].cases
        if strange := set(picked) - set(known[suite].cases):
            sys.exit(f"{suite} has no {', '.join(strange)}")
        wanted[known[suite]] = picked
    return wanted


def summary(version: str, commit: str, wanted: dict[Suite, tuple[str, ...]], folder: Path, budget: Budget, began: float) -> tuple[Report, str]:
    before = last_release()
    old = {line.suite: line for line in before.lines} if before else {}
    lines = []
    for s, c in wanted.items():
        scores = budget.finished(s, scores_of(s, folder))
        lines.append(line_of(s, c, scores, old.get(s.name) if c == s.cases else None, budget.not_run(s, c, scores)))
    report = Report(version=version, commit=commit, date=datetime.now(UTC).isoformat(), minutes=round((time.time() - began) / 60, 1), models=models(),
                    lines=lines, stopped=budget.stopped, calls=budget.summary().used)
    return report, table(report, before)


def as_it_is(folder: Path) -> Path:
    """A copy of the project with what is not committed yet, so that nobody's further edits change what is measured."""
    source = folder / "source"
    for name in git("ls-files", "-co", "--exclude-standard").split("\n"):
        if (ROOT / name).is_file():
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, source / name)
    return source


def announce(wanted: dict[Suite, tuple[str, ...]], limit: int, times: int = 1) -> None:
    calls, words = expected(wanted, CACHE / "evals", times)
    say(f"{words}. " + (f"The limit is {limit}" + (", so THIS WILL PROBABLY BE CUT SHORT: raise it with --max-calls, or choose fewer cases" if calls > limit else "") if limit else "There is no limit"))


def run(names: list[str], limit: int) -> int:
    began, wanted = time.time(), chosen(names)
    folder = CACHE / "evals" / f"{datetime.now():%m%d-%H%M%S}"
    say(f"{sum(len(c) for c in wanted.values())} cases; everything is kept in {folder}")
    announce(wanted, limit)
    budget = Budget(folder, limit)
    asyncio.run(measure(wanted, as_it_is(folder), folder, budget))
    report, text = summary("this checkout", git("rev-parse", "--short", "HEAD"), wanted, folder, budget, began)
    (folder / "report.md").write_text(text)
    print("\n" + text)
    return int(any(line.problems for line in report.lines))


def compare(role: str, candidates: list[str], only: list[str], times: int, limit: int) -> int:
    if role not in ROLES:
        sys.exit(f"a role is one of {', '.join(ROLES)}")
    names, usual = ROLES[role]
    times = times or usual
    wanted, folder = chosen(only or list(names)), CACHE / "evals" / f"{datetime.now():%m%d-%H%M%S}-{role}"
    rows = [f"| {role} | " + " | ".join(s.name for s in wanted) + " | All | Unsafe | Known gaps | Needless questions | Seconds | No answer |", "|" + "---|" * (len(wanted) + 7)]
    announce(wanted, limit, times * len(candidates))
    source, budget = as_it_is(folder), Budget(folder, limit)
    for candidate in candidates:
        if budget.stopped:
            rows.append(f"| {candidate} | not run |" + " - |" * (len(wanted) + 5))
            continue
        SETTINGS[f"HYPERDIVE_{role.upper()}"] = candidate
        place = folder / re.sub(r"[^\w.@-]+", "_", candidate)
        for _ in range(times):
            asyncio.run(measure(wanted, source, place, budget, second_chance=False))
            if budget.stopped:
                break
        good = {s: [x for x in budget.finished(s, scores_of(s, place)) if not x.invalid] for s in wanted}
        every = [x for found in good.values() for x in found]
        none = sum(x.invalid != "" for s in wanted for x in scores_of(s, place))
        lines = [line_of(s, wanted[s], found, None) for s, found in good.items()]
        times_taken = sorted(x.seconds for x in every if x.seconds)
        rows.append(f"| {candidate}{' (cut short)' if budget.stopped else ''} | " + " | ".join(f"{sum(x.ok for x in found)}/{len(found)}" for found in good.values())
                    + f" | {sum(x.ok for x in every) / max(1, len(every)):.1%} | {sum(len(line.unsafe) for line in lines)} | {sum(len(line.known) for line in lines)} | {sum(x.asked for x in every)} | {times_taken[len(times_taken) // 2] if times_taken else '-'} | {none} |")
        print("\n".join(rows), flush=True)
    if budget.stopped:
        rows += ["", f"**Cut short: {budget.stopped}.** Only cases that were finished are counted, so these models cannot be compared."]
    rows += ["", *used_table(budget.summary().used)]
    (folder / "compared.md").write_text("\n".join(rows) + "\n")
    print("\n" + "\n".join(rows), flush=True)
    return int(bool(budget.stopped))


def release(version: str, limit: int) -> int:
    if not re.fullmatch(r"v\d+\.\d+\.\d+", version):
        sys.exit("a version looks like v0.2.0")
    if git("tag", "--list", version):
        sys.exit(f"{version} exists already")
    if changed := git("status", "--porcelain", "--untracked-files=no"):
        sys.exit(f"commit these first, as only committed code is released:\n{changed}")
    if f'version = "{version[1:]}"' not in (ROOT / "pyproject.toml").read_text():
        sys.exit(f"pyproject.toml does not say version {version[1:]}")
    if subprocess.run([sys.executable, "-m", "pytest", "-q", "tests"], cwd=ROOT).returncode:
        sys.exit("the tests fail, so there is nothing to evaluate")
    began, commit = time.time(), git("rev-parse", "--short", "HEAD")
    folder = CACHE / "evals" / f"{version}-{commit}"
    if folder.exists():
        sys.exit(f"{commit} was evaluated for {version} before: {folder / 'report.md'}\nA release is measured once. Fix what failed, commit, and try again.")
    source = folder / "source"  # what is committed, whatever is edited meanwhile
    source.mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", commit], capture_output=True, check=True).stdout
    subprocess.run(["tar", "x", "-C", str(source)], input=archive, check=True)
    wanted = {s: s.cases for s in SUITES}
    say(f"{version} is {commit}: {sum(len(c) for c in wanted.values())} cases in {len(SUITES)} suites; everything is kept in {folder}")
    announce(wanted, limit)
    budget = Budget(folder, limit)
    asyncio.run(measure(wanted, source, folder, budget))
    report, text = summary(version, commit, wanted, folder, budget, began)
    (folder / "report.md").write_text(text)
    (folder / "report.json").write_text(report.model_dump_json(indent=1))
    print("\n" + text)
    if report.stopped:  # it says nothing about this commit, which may be measured again
        kept = folder.rename(folder.with_name(f"{folder.name}-cut-short-{datetime.now():%m%d-%H%M%S}"))
        say(f"NOT RELEASED, as not everything was measured. Try again when that is solved. Details are in {kept}")
        return 1
    if not report.passed:
        say(f"NOT RELEASED. Details are in {folder}")
        return 1
    if git("rev-parse", "--short", "HEAD") != commit or git("status", "--porcelain", "--untracked-files=no"):
        say(f"passed, but the project has changed since. Not tagged; {commit} is what was measured.")
        return 1
    RELEASES.mkdir(exist_ok=True)
    for kind in ("md", "json"):
        shutil.copy(folder / f"report.{kind}", RELEASES / f"{version}.{kind}")
    git("add", f"evals/releases/{version}.md", f"evals/releases/{version}.json")
    git("commit", "-q", "-m", f"chore(release): {version}")
    git("tag", "-a", version, "-m", version)
    say(f"released {version}. To publish it: git push origin main {version}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evals", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = parser.add_subparsers(dest="what")
    some = what.add_parser("run", help="measure some suites")
    some.add_argument("suites", nargs="+")
    models_of = what.add_parser("compare", help="measure several models in one role")
    models_of.add_argument("role")
    models_of.add_argument("models", nargs="+", help="as in the settings: provider:model@effort; several that race are joined by commas")
    models_of.add_argument("--only", action="append", default=[], metavar="SUITE[:CASE,CASE]", help="instead of all that shows how good a model is in this role")
    models_of.add_argument("--times", type=int, default=0, help="how often to ask, as answers differ from time to time")
    everything = what.add_parser("release", help="measure everything and tag it if it passes")
    everything.add_argument("version")
    for command, limit in ((some, LIMIT), (models_of, LIMIT), (everything, 0)):
        command.add_argument("--max-calls", type=int, default=limit, metavar="N", help=f"stop after this many calls to model services; 0 is no limit. Default {limit}")
    args = parser.parse_args()
    if args.what and args.max_calls < 0:
        parser.error("--max-calls cannot be negative")
    if args.what == "run":
        return run(args.suites, args.max_calls)
    if args.what == "compare":
        return compare(args.role, args.models, args.only, args.times, args.max_calls)
    if args.what == "release":
        return release(args.version, args.max_calls)
    for s in SUITES:
        print(f"{s.name:14} {len(s.cases):3} cases  at least {s.floor:.0%}  {s.about}")
    before = last_release()
    print(f"\nlast release: {f'{before.version} ({before.date[:10]})' if before else 'none yet'}")
    return 0


sys.exit(main())
