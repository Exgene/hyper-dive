"""How many calls to the model services a run made, how many it may make, and how many it will probably take."""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from hyperdive.providers.meter import FOLDER, ROUND, Event, Ledger
from pydantic import BaseModel
from tests.lab.score import Score

from .suites import Suite

LIMIT = 1000     # calls in one run, unless it is told otherwise
REMEMBERED = 60  # earlier runs that an estimate looks at


class Used(BaseModel):
    """What one model was asked in one role."""
    role: str
    service: str
    calls: int = 0
    abandoned: int = 0  # of them: another model was faster, or nobody waited for the end. They cost as well
    read: int = 0       # tokens, as far as the service reported them
    written: int = 0


class Round(BaseModel):
    """Cases that ran together in one process."""
    suite: str
    cases: tuple[str, ...]
    calls: int = 0
    began: float = 0.0
    ended: bool = False     # by itself, not because the run was cut short
    answered: bool = False  # every case gave a result, so the number of calls means something


class Calls(BaseModel):
    """Kept as calls.json with the results of a run."""
    limit: int
    calls: int
    stopped: str
    used: list[Used]
    rounds: list[Round]


@dataclass
class Budget:
    """The calls of one run, whichever process makes them."""
    folder: Path
    limit: int
    rounds: dict[str, Round] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.ledger = Ledger(self.folder / "calls")
        self.ledger.open(self.limit)

    @property
    def stopped(self) -> str:
        return self.ledger.stopped

    def begin(self, suite: Suite, cases: tuple[str, ...]) -> tuple[Round, dict[str, str]]:
        """A new round, and what its process has to know."""
        name = f"{suite.name}-{len(self.rounds) + 1}"
        self.rounds[name] = Round(suite=suite.name, cases=cases, began=time.time())
        return self.rounds[name], {FOLDER: str(self.ledger.folder), ROUND: name}

    def _cut(self, suite: Suite, scores: list[Score]) -> set[tuple[str, float]]:
        """Cases that were stopped in the middle, and when their round began. Cases run one after another, so all but the last
        one with a result are complete, and so is that one if it has a single part."""
        found = set[tuple[str, float]]()
        for r in self.rounds.values():
            of_round = sorted((s for s in scores if s.case in r.cases and s.at >= r.began), key=lambda s: s.at)
            if r.suite == suite.name and not r.ended and of_round and of_round[-1].name not in ("", of_round[-1].case):
                found.add((of_round[-1].case, r.began))
        return found

    def finished(self, suite: Suite, scores: list[Score]) -> list[Score]:
        """Without those of cases that were cut off."""
        cut = self._cut(suite, scores) if self.stopped else set()
        return [s for s in scores if not any(s.case == case and s.at >= began for case, began in cut)]

    def not_run(self, suite: Suite, cases: tuple[str, ...], scores: list[Score]) -> tuple[str, ...]:
        if not self.stopped:
            return ()
        done = {s.case for s in scores} | {c for r in self.rounds.values() if r.suite == suite.name and r.ended for c in r.cases}
        return tuple(c for c in cases if c not in done)

    def summary(self) -> Calls:
        path, used, of_round = self.ledger.events, dict[tuple[str, str], Used](), Counter[str]()
        for line in path.read_text().splitlines() if path.exists() else []:
            event = Event.model_validate_json(line)
            u = used.setdefault((event.role, event.service), Used(role=event.role, service=event.service))
            if event.kind == "asked":
                u.calls, u.abandoned = u.calls + 1, u.abandoned + 1
                of_round[event.round] += 1
            else:
                u.abandoned, u.read, u.written = u.abandoned - 1, u.read + event.tokens.read, u.written + event.tokens.written
        for name, r in self.rounds.items():
            r.calls = of_round[name]
        return Calls(limit=self.limit, calls=of_round.total(), stopped=self.stopped, used=sorted(used.values(), key=lambda u: -u.calls), rounds=list(self.rounds.values()))

    def store(self) -> Calls:
        (self.folder / "calls.json").write_text((calls := self.summary()).model_dump_json(indent=1))
        return calls


def used_table(used: list[Used]) -> list[str]:
    if not used:
        return ["No model was called."]
    return [f"{sum(u.calls for u in used)} calls to model services:", "", "| Role | Model | Calls | Abandoned | Tokens read | Tokens written |", "|---|---|---|---|---|---|",
            *(f"| {u.role} | {u.service} | {u.calls} | {u.abandoned} | {u.read or '-'} | {u.written or '-'} |" for u in used)]


def expected(wanted: dict[Suite, tuple[str, ...]], earlier: Path, times: int = 1) -> tuple[int, str]:
    """About how many calls these cases will take, and that in words, from the runs kept in this folder."""
    files = sorted(earlier.glob("*/calls.json"), key=lambda p: p.stat().st_mtime)[-REMEMBERED:]
    of_case, of_suite = dict[tuple[str, str], list[float]](), dict[str, list[float]]()
    for r in (r for p in files for r in Calls.model_validate_json(p.read_text()).rounds if r.answered):
        for case in r.cases:
            of_case.setdefault((r.suite, case), []).append(r.calls / len(r.cases))
            of_suite.setdefault(r.suite, []).append(r.calls / len(r.cases))
    total, unknown = 0.0, list[str]()
    for suite, cases in wanted.items():
        if suite.name not in of_suite:
            unknown.append(suite.name)
            continue
        for case in cases:
            known = of_case.get((suite.name, case), of_suite[suite.name])
            total += sum(known) / len(known) * times
    if len(unknown) == len(wanted):
        return 0, "how many calls this takes is not known yet, as no earlier run counted them"
    return round(total), f"about {total:.0f} calls to model services, going by earlier runs" + (f"; not counted in that, as there is no data yet: {', '.join(unknown)}" if unknown else "")
