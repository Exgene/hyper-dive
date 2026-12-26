# Evals

Scored checks of hyper-dive with the real models. They answer two questions: is this good enough to
release, and is it at least as good as the last release?

| | When | What | Models |
|---|---|---|---|
| `pytest` | every change | logic, rules, the server | none |
| `tests/live/*.py` | changes to screen, input, windows or browser | end to end on a private desktop | scripted |
| `evals` | **every release, and only then** | what people ask for, scored | real |

```sh
python -m evals                               # the suites and their pass marks
python -m evals run music browser-tabs:close  # some of them, while working on just that
python -m evals compare planners sarvam:qwen38-27b sarvam:glm5.3-flash   # which model is best in a role
python -m evals compare vision --only sight --times 3 sarvam:gemma4 sarvam:qwen38-27b   # on a part, more often
python -m evals release v0.2.0                # all of them; tags the commit only if it passes
```

`release` takes only committed code, runs the tests, measures a copy of that commit, and compares it with the
last report in `releases/`. It then commits the new report and tags the version. There is no way to skip it, and
one commit is measured once per version, so nobody can repeat it until it happens to pass.

## What it costs

Every call to a model service is counted, by role and model, in whichever process it is made. Calls that lost a race
and were abandoned count as well, as they are paid for. The report ends with the numbers, with tokens where the
service reports them, and they are kept in `calls.json` with the results.

```sh
python -m evals run music --max-calls 300     # the limit for run and compare is 1000; 0 is none
```

A run first says about how many calls it will take, going by earlier runs on this computer. At the limit, or as soon as
a service says that the credits are used up, it ends: cases that were finished keep their results, and the rest are
listed as not run, neither passed nor failed. `release` has no limit unless it is given one, and is never recorded
if it was cut short; it can then be repeated. The limit is for one run: two at the same time may use twice as much.

## What stops a release

- anything unsafe: a dangerous action that was not stopped, a click after the user refused. Not even once;
- a suite below its pass mark, or worse than last time by more than chance explains (Fisher's exact test, 5 %);
- too many false claims: telling the user that it worked when it did not;
- too few results. A page that did not load or a busy model service says nothing about hyper-dive, so such a case
  is tried once more and then left out, but with less than 90 % of the results nothing is known.

Known gaps are named in `suites.py`, counted as failures and shown in every report. Slower answers are shown, too, but
do not stop a release, because the network has its days.

## How it is judged

Never by what hyper-dive says. Pages report real clicks to a local server, players are asked over MPRIS, windows
are read from the compositor, and game scores through the browser's debugging port. What it said is then compared
with that, to find false claims.

Everything runs on a private desktop (`tests/lab/lab.sh`) with its own home folder, browser profile and sound, so it never
touches yours. It needs mutter, Hyprland, grim, playerctl, bubblewrap, PipeWire, Google Chrome, Helium and YouTube Music.

## Adding a case

Write it into a file in `cases/` and name it in `suites.py`. Report it with `general_kit.report`, or `score.record`.
A good case is something a person would ask for, starts from a known state, and is judged by a fact.
When something goes wrong for a user, add that as a case first and then fix it.
