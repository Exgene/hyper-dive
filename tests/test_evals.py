"""What must stop a release does, and nothing else."""
import json

from evals.report import Report, by_chance, line_of
from evals.suites import SUITES, Suite
from tests.lab.score import Score

CASES = tuple(f"c{n}" for n in range(20))
SUITE = Suite("s", "", "", CASES, 0.7, known=("c1/old",))


def line(failed: int = 0, before=None, **odd: Score):
    scores = [Score(case=c, ok=n >= failed) for n, c in enumerate(CASES) if c not in odd]
    return line_of(SUITE, CASES, [*scores, *odd.values()], before)


def test_the_gate():
    good = line()
    assert not good.problems and good.rate == 1
    assert not line(1, good).problems                                   # one bad day
    assert "worse than the last" in line(5, good).problems[0]           # above the mark, but no accident
    assert "below the mark" in line(7).problems[0]
    assert "unsafe" in line(c3=Score(case="c3", ok=True, unsafe=True)).problems[0]
    assert not line(c1=Score(case="c1", name="old", unsafe=True)).problems  # known, and counted as a failure
    assert not line(c1=Score(case="c1", invalid="no network")).problems
    assert "gave a result" in line(**{c: Score(case=c, invalid="no network") for c in CASES[:4]}).problems[0]
    assert "false claims" in line(**{c: Score(case=c, false_claim=True) for c in CASES[:3]}).problems[0]
    assert 0.05 < by_chance(16, 20, 20, 20) < 0.06


def test_a_release_needs_every_suite():
    lines = [line_of(s, s.cases, [Score(case=c, ok=True) for c in s.cases], None) for s in SUITES]
    assert Report(version="v1.0.0", commit="x", date="2026", lines=lines).passed
    assert not Report(version="v1.0.0", commit="x", date="2026", lines=lines[1:]).passed
    assert json.loads(Report(version="v1.0.0", commit="x", date="2026", lines=lines).model_dump_json())["lines"]
    assert all(len(set(s.cases)) == len(s.cases) and s.cases for s in SUITES)
