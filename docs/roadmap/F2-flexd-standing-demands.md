# F2: standing demands reach their full hours

Branch `fix/flexd-standing-seed` in this repo. Needs F1. Card FLEXD-1. Size M. Gate `post` (reply in
issue #1).

## Why

The first weekly shadow report (issue #1, LesIT1, 2026-11-12) shows a 10 h pool window closing at
9.67 h every day. The demand enters the registry only when its window opens, the first plan that
contains it is adopted `cycle_offset_s` later, and accrual starts at adoption. With a window
exactly as long as the daily hours nothing can make up the difference.

A second defect found while reading the code: after a start between a grid boundary and its offset,
flexd waits for the following boundary. Step 30 min, offset 1200 s, start 05:05: the next cycle
runs at 05:50 instead of 05:20.

## Start here

- The report: `gh issue view 1 -R OptimalNothing90/emhass-contributions --comments`, last comment.
- `prototypes/flexd/src/flexd/standing.py`, `StandingManager.materialize` (guard
  `win_start <= now < win_end`, and the comment that names pre-window seeding as future work).
- `prototypes/flexd/src/flexd/scheduler.py:277`, `next_cycle_delay`; `aggregator.py:60`,
  `grid_anchor` (`last` rounds up).
- `aggregator.py:9-11`: fields that have no EMHASS mapping yet, among them `interruptible`.

## Steps

1. Reproduce both as failing tests with the numbers above.
2. Seed a standing demand one cycle before its window opens, with `window_start` set, so the plan
   that is live at the opening already contains the first slot. The ledger still accrues only
   inside the window.
3. Warn at config load when window length minus `cycle_offset_s` cannot hold `daily_hours` and the
   offset is above the tolerance.
4. Anchor `next_cycle_delay` on the last boundary and step forward only when that target has
   passed.
5. For standing demands, map `interruptible: false` to `set_deferrable_load_single_constant` (programs
   with a profile are A1 and use a sequence). Check what a partly
   delivered demand does then: re-requesting only the remainder must not move the block to the next
   day.
6. Draft the reply to LesIT1: what changed, which commit, and what to compare next week.

## Done when

- The reproduction tests pass: 10.0 h delivered in a 10 h window at offset 1200 s; next cycle at
  05:20 for a 05:05 start.
- Tests cover a window that opens at local midnight and one that spans it, and the DST change days.
- `python -m pytest -q` passes in `prototypes/flexd`; the compose smoke test passes.
- A test covers `interruptible: false` with half the demand delivered. Code merges to `main` before the
  gate; only the reply waits.
- `.tmp/F2-post.md` exists and has been shown to the owner.

## Outcome

2026-12-25, branch `fix/flexd-standing-seed`. The code is on `main`; the reply in issue #1 waits for the owner.

- `python -m pytest -q`: `676 passed`. `tests/test_standing_window.py` runs scheduler, ledger and plan view minute by
  minute. With LesIT1's numbers (850 W, 10 h, 07:00-17:00, offset 1200 s) the pump is told to run for 600
  minutes and the ledger ends at 10.0 h, for `ts_round` first, nearest and last. A start at 05:05 leads to 05:20.
  Windows that open at midnight, span it, or fall on either clock change are covered.
- `bash tests/e2e/test_compose_smoke.sh` against `v0.21.0`: `E2E OK`. For the half-delivered block:
  `block of two steps: waiting at 6 7, running at 0 1`. Those are EMHASS's own answers to the same demand,
  once without and once with a reported power.
- Codex review with `gpt-6.2-sol`: eight findings; it confirmed the pool case. Fixed: credit after a demand was
  withdrawn, a block that got up to a slot too much when the plan begins later than now, a block forced to
  restart after an outage, windows in the hour the spring change skips, the next window blocked by one that is
  satisfied but still open, offsets longer than a step, the warning for windows off the grid, weak tests. Not
  fixed: when a correction shortens a demand and every solve after it fails, the device runs on by the old plan
  until that plan's time is over.

Decisions:

- The demand is registered one step and one minute ahead, the minute being the time a solve may take.
- A window belongs to the day it opens on. That is the key in the ledger, so windows past midnight are allowed.
- What the plan in force still delivers before the new one begins is subtracted from the request.
- "Running" is what the plan had on within the last minute, and not the hours in the ledger. After an outage EMHASS
  may choose a new place for the rest, inside the window of that day.
- The warning about a tight window stays although seeding solves the normal case: if the cycle before the
  opening fails, the time is lost.

Not run: a real pump, and LesIT1's own configuration.

Gate `post`: the reply is in `.tmp/F2-post.md` of the owner's checkout. Recommendation: post it as it is.
