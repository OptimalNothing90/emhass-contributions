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
