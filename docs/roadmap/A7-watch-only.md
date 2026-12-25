# A7: a machine nobody can control is recognised, and flexd knows how long it runs

Branch `feat/recognise-runs` in this repo. Needs A3 and M3. Card FLEXD-1. Size M. Part of flexd 0.3.0.

## Why

Many washing machines cannot be started from outside, and people simply press the button. A meter in the circuit is enough to
know: it runs since 22:31 and will be done at 00:01. A3 sees the start and the end and learns the course of power. What is
missing was tried in the demo on 2026-12-25: a machine with *eco* (3.5 h, the default) and a learned *short* program (90 min)
was started without a word. After 12 minutes flexd had the right start, but took the default program and expected the end at 02:01
instead of 00:01, although the readings followed the learned program exactly. The plan for the car and the battery is then
wrong by two hours, and so is the time a person reads.

## The behaviour

- **Compare while it runs.** The readings since the start are matched against the programs of the machine, learned ones and
  written ones with a profile. The best match gives the program, the time left and the rest of the power for the plan.
- **Say how sure it is.** Early on several programs look alike: "about until 00:01 (short), or 02:00 (eco)". For the plan the
  likely one counts, for `ready_by` promises and for a machine that waits behind it the longest that is still possible.
- **Correct itself.** Each reading can rule out programs. When none fits, say "unknown program", expect the usual length of this
  machine, and learn the run.
- **An announced program counts** until the readings clearly contradict it; then say so.
- **Watch only.** A device can be marked as one that is started by hand. It gets no "best start" and asks for nothing. The page and
  MCP show "runs since 22:31, about until 00:01, 12 of 90 min", and when it is done. Without any program written down it works
  from the first learned run on.
- The end is worth a message: an event over MQTT and in the Home Assistant and Node-RED files, "the washing is done".

## Steps

1. The case above as a failing test, from readings to `ready_at`.
2. Matching in `metering.py`, beside the comparison that A3 uses to group finished runs. One measure of likeness for both.
3. The remaining power goes into the plan as a fixed course from now (as forced charging in E4, not a second way).
   No new solve for every reading: only when the program or the end changes by more than a step.
4. `watch only` as a property of the device: file, API, MCP, page.
5. The page: a running machine shows a bar and the time left; the whole-house view of M3 lists it under "Now".
6. The first run of an unknown machine: say plainly that flexd is still learning.

## Done when

- Tests with curves of three programs: from which minute on the right one is found, and never a time in the past; a program that
  heats twice; a break of ten minutes; readings every 10 s, every minute and every 5 minutes; meter silent in the middle;
  restart during the run; wrong program announced.
- The share of right guesses after 5, 15 and 30 minutes is in `## Outcome`, also for similar programs.
- The car's plan makes room for the rest of the run (test with the planner).
- Browser test of the running card. The suite, the compose smoke test and `check_day.py` pass.
- "Keep it small" holds: `simplify`, lines added and removed, review with `gpt-6.3-astra`.

## Outcome

2026-12-26, branch `feat/recognise-runs`. Guide: [docs/devices.md](../../prototypes/flexd/docs/devices.md#which-program-runs-and-until-when).

- `python -m pytest -q`: `1510 passed, 1 skipped`, 39 of them in `tests/test_recognise.py`, three browser cases for the running card.
- `bash tests/e2e/test_compose_smoke.sh` against EMHASS `v0.21.0`: `E2E OK`. `check_day.py`: `DAY OK`.
- The message "it is done" in a real Home Assistant and a real Node-RED against stand-ins: `flexd-stand-ha OK`,
  `flexd-stand-node-red OK`.
- **The case of 2026-12-25:** after 12 minutes the learned 90-minute program is shown with its end, and the typical *eco* as what it can still
  be. The car's plan makes room for the rest of the run and no more.
- **Share of right guesses**, made-up curves, 100 runs of each program, heating 10 % longer or shorter, with the memory flexd has between
  two looks:

| | after 5 min | 15 min | 30 min | 60 min |
|---|---|---|---|---|
| washing machine, three programs | 67 % | 67 % | 100 % | 100 % |
| dishwasher, three programs | 67 % | 67 % | 95 % | 91 % |
| two similar dishwasher programs and a third | 33 % | 33 % | 50 % | 67 % |
| the end of these, to a quarter of an hour | 67 % | 67 % | 84 % | 100 % |
| dryer, three programs | 33 % | 33 % | 48 % | 61 % |

  The right one was never ruled out, also with heating 20 % longer or shorter. Programs begin alike, so the first quarter of an hour is
  a guess, and a dryer's programs differ only in when they end.
- `simplify` with four readers: 26 items, 25 taken, two of them in part.
- Review with `gpt-6.3-astra`, twice: 15 findings, then 8 on the fixes. 20 fixed, each with a test. The worst: a pause at the end
  of the likely program let the dryer start before the washing was done, and a meter that died reported "finished". Three are left for
  [B1](B1-family-defects.md), which follows at once: idle draw between 10 and 25 W counts as the beginning of a run when flexd
  has just started, and a finished run that is unlike the announced program, but was not contradicted while it ran, is still
  learned under its name. The fixes of the second pass were not reviewed again.
- Source: 449 lines added, 71 removed, of them 51 and 11 for the page.

Decisions:

- One measure of likeness, `metering.apart_wh`, for finished runs and for one that is under way: how far two courses are ever
  apart in the energy drawn until the same moment.
- The comparison only replaces the program of the running need. Plan, limits, chains and timeline follow by themselves; no second need.
- A new plan only when the likely program ends more than a quarter of an hour earlier or later.
- While a meter sees a run, the need stays running until the meter knows the end. Before, the clock ended it, and the
  meter brought it back.
- New for everybody with a meter: a run nobody announced gets the likely program instead of the usual one, and one that is
  unlike the only described program is learned as a new one.

**Not checked:** a real meter and a real machine. All curves are made up.
