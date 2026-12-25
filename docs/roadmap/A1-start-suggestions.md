# A1: ask for a good start time, get one that is ready in time

Branch `feat/start-suggestions` in this repo. Needs F4 and F6. Card FLEXD-1. Size M.

## Why

Dishwasher, washing machine and dryer can often wait, but they have a hard end: the dishes must be
ready to unload at breakfast. Owner's decision of 2026-12-25: **the household announces a need, flexd
answers with good start times, and the household does the starting.** flexd controls nothing here. A
person, the machine's own timer or a home automation takes the time and uses it.

Today flexd only offers a running on/off setpoint per step. For a machine with a program that is wrong
in kind, and in a rolling simulation it gave a 1.4 kWh job 11.0 kWh.

## The contract

**Ask.** Nothing is stored and no plan changes.

| Request | Meaning |
|---|---|
| program | a template name, or a power profile, or energy and duration |
| `ready_by` | when the machine must be **finished**. Hard. A time of day means its next occurrence |
| `not_before` | optional, e.g. after 21:30 |
| `quiet` | optional windows in which it must not run, e.g. the dryer at night |

| Answer | Meaning |
|---|---|
| `latest_start` | `ready_by` minus the program's length, earlier if a quiet window forces it. flexd computes it itself, so it is there even when EMHASS is down |
| `best` | start, end and extra cost of the best start |
| `alternatives` | up to three other starts at least an hour apart, with extra cost, so that a person can choose |
| `id` | names this answer; confirm refers to it |
| `estimate` | true when no power profile is known, so cost and power are approximate |
| `now` | extra cost of starting at once |
| `valid_until` | when to ask again |
| `reason` | set when `best` is missing: planner unreachable, or it cannot be ready in time |

No answer ever names a start after `latest_start`. When the program cannot be ready in time any more, the
answer says so and gives the end that "now" would reach.

All times in an answer are dated instants with their offset, never bare clock times.

**Confirm** (optional). The household reports the start it has chosen, or that the machine is running.
Only then does the run enter the plan, at a fixed place, so that battery, car and heat pump plan around
it. It leaves the plan when it ends or is cancelled. flexd never moves a confirmed run.

Rules that keep this honest:

- **Two machines, one cheap hour.** An answer reserves nothing. Confirm checks the start against what has
  been confirmed since and against the power limits. If it no longer fits, the reply is a conflict with
  new suggestions, and nothing is stored. Confirming the same answer twice changes nothing.
- **Reality wins.** A machine that is already running is always accepted, limit or not. The chosen and the
  actual start are stored separately. A run confirmed for 04:00 that starts at 04:20 ends 20 minutes later,
  and the reply says that `ready_by` is missed.
- **No start reported.** A confirmed run counts as started at its time, because the machine keeps the timer.
- **No duration, no answer.** Without a duration `latest_start` cannot be known, and the request is refused.

## Start here

- `audits/2026-12-25-appliance-model.md`: which EMHASS model fits, what a running program needs.
- `prototypes/flexd/src/flexd/`: `templates.py` and `config.py` (`deadline_rules` already turn the time
  of day into a finish time), `aggregator.py`, `emhass_driver.py`, `transports/`.
- Upstream: `docs/dry_run.md`, `docs/api/v1/dry-run.schema.json`; `docs/passing_data.md` for sequence
  loads (a list as nominal power).

## Steps

1. Dry-run call in the driver, with the API token and its own checks (`status`, `schema_version`). A 429
   is retried once after `Retry-After`.
2. Ask: add the program as a sequence to the active demands and solve as a dry run, window from
   `not_before` to `ready_by`. Convert the profile to the solver step without losing energy. Decide how
   costs of alternatives are found, measure the time, and write down why. `best`, `alternatives` and `now`
   need one basis: the same forecasts and demands, and the difference to the same plan without the program.
   Pricing starts from one existing plan is not enough, because the battery was planned for something else.
   EMHASS runs one dry run at a time per instance. Target: an answer within 10 s on the compose stack.
3. Filter candidates before solving: the whole program, quiet phases with zero watts included, lies inside
   `not_before`, `ready_by`, the quiet windows and the forecast horizon. A program that does not fit is never
   sent: inside the horizon it makes the plan for the whole house infeasible, and one longer than the horizon
   is cut off by EMHASS without a word.
4. Clock times become instants once, when the question arrives. On the spring change a time that does not
   exist is refused with a reason; in autumn the next future occurrence counts. `_next_occurrence` in
   `templates.py` gets both wrong today. A `not_before` after `ready_by` is an error, not ignored.
   Household defaults: `ready_by` per machine and time of day (loaded in the evening: 06:30; loaded in
   the morning: 15:00), so that a button press is enough.
5. Confirm, cancel, running, finished on REST, simple API and MQTT. A confirmed run is a sequence in a
   window of exactly its length. While it runs: only the remainder, cut by time overlap from the actual
   start, in a window that begins at step 0. Completed steps alone cannot express a start inside a step.
   Afterwards it leaves the payload; zero hours does not switch a sequence off. Survives a restart.
6. Plain-text answers for Loxone: `best`, `latest_start` and the minutes until then, one value per URL.
7. Rewrite the dishwasher examples in `docs/clients/` for ask and confirm and drop the warnings that
   point to this package. The on/off setpoint stays for pumps and the like; the guide says which kind of
   device uses which.

## Done when

- `python -m pytest -q` passes in `prototypes/flexd`, with tests for: loaded at 21:00 for breakfast at
  06:30, over midnight and on both clock-change days; no start after `latest_start`; EMHASS down gives
  `latest_start` and a reason; too late to be ready; a quiet window; ask leaves registry, ledger and plan
  files byte-identical; a confirmed run is delivered exactly once at its place across re-solves and a
  restart; a cancelled run is gone from the next payload; two
  answers for the same hour with room for one, both confirmed; confirm twice; a start 20 minutes late on a
  30 minute grid; a machine without a profile.
- For the audit's example, `best` is the start that trying every start finds.
- The compose smoke test asks, confirms and finishes one program against EMHASS `v0.21.0`.
- Demands that do not use this send the same payload as before (test).
