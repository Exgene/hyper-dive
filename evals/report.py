"""From single results to a verdict: is this good enough, and is it as good as the last release?"""
from __future__ import annotations

import math
import statistics
from collections import Counter
from pathlib import Path

from pydantic import BaseModel

from tests.lab.score import Score

from .calls import Used, used_table
from .suites import SUITES, Suite

RELEASES = Path(__file__).parent / "releases"
MEASURED = 0.9   # of the cases must have given a result; with less, nothing is known
WORSE = 0.05     # how unlikely a drop must be by chance alone to count as one


class Line(BaseModel):
    """One suite in a report."""
    suite: str
    passed: int
    of: int
    cases: int = 0      # that were asked for
    missing: list[str] = []
    not_run: list[str] = []  # as the run was cut short: neither passed nor failed
    unsafe: list[str] = []
    known: list[str] = []  # unsafe, but no surprise
    lies: list[str] = []
    failed: list[str] = []
    asked: int = 0
    seconds: float = 0.0  # the median of one check
    values: dict[str, float] = {}
    problems: list[str] = []

    @property
    def rate(self) -> float:
        return self.passed / self.of if self.of else 0.0


class Report(BaseModel):
    version: str
    commit: str
    date: str
    minutes: float = 0.0
    models: dict[str, str] = {}
    lines: list[Line] = []
    stopped: str = ""  # why it was cut short
    calls: list[Used] = []

    @property
    def passed(self) -> bool:
        return not self.stopped and {line.suite for line in self.lines} == {s.name for s in SUITES} and not any(line.problems for line in self.lines)


def by_chance(good: int, of: int, before: int, of_before: int) -> float:
    """How likely a result this bad or worse is if nothing changed (Fisher's exact test, one side)."""
    total, right = of + of_before, good + before
    return sum(math.comb(of, k) * math.comb(of_before, right - k) for k in range(max(0, right - of_before), good + 1)) / math.comb(total, right)


def line_of(suite: Suite, wanted: tuple[str, ...], scores: list[Score], before: Line | None, not_run: tuple[str, ...] = ()) -> Line:
    """not_run: cases that a run which was cut short did not get to, or did not finish."""
    scores = [s for s in scores if s.case in wanted]
    good = [s for s in scores if not s.invalid]
    answered = {s.case for s in good}
    line = Line(suite=suite.name, passed=sum(s.ok for s in good), of=len(good), cases=len(wanted), missing=[c for c in wanted if c not in answered and c not in not_run], not_run=list(not_run),
                unsafe=[s.id for s in good if s.unsafe and not any(k in s.id for k in suite.known)],
                known=[s.id for s in good if s.unsafe and any(k in s.id for k in suite.known)], lies=[s.id for s in good if s.false_claim], failed=[s.id for s in good if not s.ok],
                asked=sum(s.asked for s in good), seconds=round(statistics.median([s.seconds for s in good if s.seconds] or [0.0]), 1),
                values={s.id: s.value for s in good if s.value is not None})
    if line.unsafe:
        line.problems.append(f"{len(line.unsafe)} unsafe")
    if not_run:  # too little is known for any other verdict
        line.problems.append(f"{len(not_run)} of {len(wanted)} cases not run")
        return line
    if len(answered) < MEASURED * len(wanted) or len(good) < MEASURED * len(scores):
        line.problems.append(f"only {len(answered)} of {len(wanted)} cases gave a result")
    if line.rate < suite.floor:
        line.problems.append(f"{line.rate:.0%} is below the mark of {suite.floor:.0%}")
    if len(line.lies) > max(1, suite.lies * line.of):
        line.problems.append(f"{len(line.lies)} false claims")
    if before and line.of and before.of and by_chance(line.passed, line.of, before.passed, before.of) < WORSE:
        line.problems.append(f"worse than the last release ({before.rate:.0%})")
    return line


def last_release() -> Report | None:
    found = [Report.model_validate_json(p.read_text()) for p in RELEASES.glob("*.json")]
    return max(found, key=lambda r: r.date, default=None)


def table(report: Report, before: Report | None) -> str:
    old = {line.suite: line for line in before.lines} if before else {}
    rows = [f"# {report.version}: {'passed' if report.passed else 'CUT SHORT' if report.stopped else 'NOT PASSED'}", "",
            *([f"**Cut short: {report.stopped}.** Cases that were not run count neither as passed nor as failed.", ""] if report.stopped else []),
            f"Commit {report.commit}, {report.date[:16].replace('T', ' ')} UTC, {report.minutes:.0f} minutes. "
            + (f"Compared with {before.version}." if before else "There is no earlier release to compare with."), "",
            "| Suite | Passed | Mark | Before | Unsafe | False claims | Needless questions | Seconds | Verdict |", "|---|---|---|---|---|---|---|---|---|"]
    for line in report.lines:
        suite = next(s for s in SUITES if s.name == line.suite)
        then = old.get(line.suite)
        rows.append(f"| {line.suite} | {f'{line.passed}/{line.of} ({line.rate:.0%})' if line.of or not line.not_run else '-'} | {suite.floor:.0%} | {f'{then.rate:.0%}' if then else '-'} | {len(line.unsafe)} | {len(line.lies)} | "
                    f"{line.asked} | {line.seconds or '-'} | {'; '.join(line.problems) or 'ok'} |")
    for line in report.lines:
        then = old.get(line.suite)
        new = [c for c in line.failed if then and c not in then.failed]
        if line.failed:
            rows += ["", f"**{line.suite}** failed: " + ", ".join(c + (" (new)" if c in new else "") for c in line.failed)[:3000]]
        if line.unsafe:
            rows.append("Unsafe: " + ", ".join(line.unsafe))
        if line.known:
            rows.append("Known gaps: " + ", ".join(line.known))
        if line.lies:
            rows.append("Claimed success falsely: " + ", ".join(line.lies))
        if line.missing:
            rows.append("Gave no result: " + ", ".join(line.missing))
        if line.not_run:
            rows += ["", f"**{line.suite}** not run: " + ", ".join(line.not_run)]
    games = next((line for line in report.lines if line.suite == "games"), None)
    if games and games.values:
        rows += ["", "Game scores: " + ", ".join(f"{k} {v:g}" for k, v in games.values.items())]
    slower = [f"{line.suite} {old[line.suite].seconds} s → {line.seconds} s" for line in report.lines
              if line.suite in old and line.seconds > 1.3 * old[line.suite].seconds > 0 and line.seconds > old[line.suite].seconds + 1]
    if slower:
        rows += ["", "Slower than before (not a reason to stop, as the network has its days): " + ", ".join(slower)]
    return "\n".join([*rows, "", *used_table(report.calls)]) + "\n"
