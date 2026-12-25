# A1: ask for a good start time, get one that is ready in time

Branch `feat/start-suggestions` in this repo. Needs F4. Card FLEXD-1. Size M.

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
| `now` | extra cost of starting at once |
| `valid_until` | when to ask again |
| `reason` | set when `best` is missing: planner unreachable, or it cannot be ready in time |

No answer ever names a start after `latest_start`. When the program cannot be ready in time any more, the
answer says so and gives the end that "now" would reach.

**Confirm** (optional). The household reports the start it has chosen, or that the machine is running.
Only then does the run enter the plan, at a fixed place, so that battery, car and heat pump plan around
it. It leaves the plan when it ends or is cancelled. flexd never moves a confirmed run.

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
   costs of alternatives are found (a fixed window per candidate, or priced from one plan), measure the
   time, and write down why. Target: an answer within 10 s on the compose stack.
3. A program that does not fit is never sent: one that is a step too long makes the plan for the whole
   house infeasible.
4. Household defaults: `ready_by` per machine and time of day (loaded in the evening: 06:30; loaded in
   the morning: 15:00), so that a button press is enough.
5. Confirm, cancel, running, finished on REST, simple API and MQTT. A confirmed run is a sequence in a
   window of exactly its length. While it runs: full profile, `def_current_state` and completed steps.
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
  restart; a cancelled run is gone from the next payload.
- For the audit's example, `best` is the start that trying every start finds.
- The compose smoke test asks, confirms and finishes one program against EMHASS `v0.21.0`.
- Demands that do not use this send the same payload as before (test).
