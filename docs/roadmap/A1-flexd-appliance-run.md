# A1: flexd runs an appliance program exactly once

Branch `feat/flexd-appliance-run` in this repo. Needs F4. Card FLEXD-1. Size L.

## Why

Dishwasher, washing machine and dryer are the loads every home has, and they can often wait. flexd
accepts them today and then plans them wrongly: a 1.4 kWh job was given 11.0 kWh, a program can be split,
and a job that misses its deadline disappears without a word. The rule for this package: **one run, one
start, never interrupted, and never forgotten.**

## Start here

- `audits/2026-12-25-appliance-model.md`: measured behaviour of EMHASS and the list of gaps.
- `prototypes/flexd/src/flexd/`: `templates.py`, `models.py` (`Demand`), `config.py`
  (`TemplateDefinition`), `aggregator.py`, `scheduler.py`, `plan_view.py`, `transports/`.
- Upstream: `docs/passing_data.md` (sequence loads, a list as nominal power).

## Steps

1. Test first: the rolling run of the audit. A 1.4 kWh template, solved every step until the deadline,
   with a simulated machine that starts when flexd says so.
2. Profile: a template can carry `profile_w` with its step length. flexd converts it to the solver step
   without losing energy. Without a profile, energy and duration give one flat block.
3. States of a run: `armed`, `committed`, `running`, `finished`, `cancelled`, `missed`. Add calls for
   "has started" (with time) and "has finished" on REST, simple API and MQTT. They survive a restart.
4. Payload per state:
   - armed: sequence, window from now to the deadline;
   - committed: window fixed to the chosen start;
   - running: full profile with `def_current_state` and completed steps, end no earlier than the
     remainder needs;
   - finished, cancelled, missed: not in the payload. Zero hours does not switch a sequence off.
5. Keep the chosen start unless a new one saves more than a threshold (setting, default 0.02 in the
   user's currency). State in the outcome how the saving is computed when a battery is in the plan.
6. A job that does not fit any more: take it out of the solve so the house still gets a plan, report it,
   and publish "start now". At the latest possible start, publish "start now" even when EMHASS is down.
   A trigger after the finish time asks for a decision in the answer instead of moving to tomorrow.
7. Output: `start_at`, `finish_at`, `state` and `reason` next to today's setpoint. Once a run has
   started, flexd never sends an "off" for it.
8. Remove the warnings that point to this package from `docs/clients/` and rewrite the dishwasher
   examples for `start_at`.

## Keep

- Pool pumps, cars and standing demands behave as before. The new behaviour applies to demands that
  carry a profile or are marked as a program.

## Done when

- `python -m pytest -q` passes in `prototypes/flexd`, with tests that show: energy delivered equals the
  profile; one start; no off during the run; restart of flexd mid-run; EMHASS down from arming to the
  latest start; a job that does not fit beside one that does; the start does not wander under a noisy
  forecast; a cancelled run.
- The compose smoke test has a phase with one program from arming to `finished`.
- The demand without a profile sends the same payload as before (test).
