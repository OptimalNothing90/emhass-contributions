# A4: all needs planned together, a time for each

Branch `feat/joint-start-times` in this repo. Needs A1. Card FLEXD-1. Size M. With this package a household
with dishwasher, washer and dryer has something to use.

## Why

Two machines asked one after the other get the same cheap hour. Planned in one solve, they do not. The hard
part is what happens when not everything fits, when the solver runs out of time, and when somebody sets a
machine while a solve is running.

## Rules

1. **Only whole, joint plans.** A suggestion is published only from a schedule in which every need fits
   together. Times from two solutions are never mixed: if the washer keeps 08:00 from the old plan and the
   dryer moves to 08:00 in the new one, both plans were right and the mix is wrong.
2. **Nobody is dropped for being tight.** Leaving out the need with the least room can keep the house
   infeasible and hit the wrong one. Measured: with A fixed to slot 0 and B and C competing for the slots
   behind it, leaving out A does not help, leaving out C does.
3. **Calm.** Keep the previous schedule as a whole unless the new one saves the household more than a threshold
   (setting), or the old one is no longer possible.
4. **The registry is ahead of the solver.** A result counts only for the generation it was solved for.

## Start here

- `audits/2026-12-25-appliance-model.md`: sequences, running programs, groups, solve times, diagnosis.
- `prototypes/flexd/src/flexd/`: `aggregator.py`, `scheduler.py`, `plan_view.py`, and F6's driver.
- Upstream: `docs/passing_data.md`; `src/emhass/optimization.py` (`deferrable_load_max_cost`,
  `deferrable_load_groups`, `_needs_relaxed_retry`); `src/emhass/last_run.py` (`OK_OPTIM_STATUSES`).

## Steps

1. Payload. `open`: a sequence between now and `ready_by`. `set`: a window of exactly its length. `running`:
   the remainder by time overlap, from step 0. Ended needs are not in the payload; zero hours does not switch a
   sequence off. Startup penalty and `deferrable_load_max_cost` are zero for needs that must run.
2. Check whole programs, not watts. EMHASS's windows and `mutual_exclusion` look at power, so a phase with zero
   watts may lie in a quiet window or beside another machine. flexd checks the full interval itself, before and
   after the solve. It finds the chosen start by matching the whole profile, zeros included.
3. Power limits: named groups, a device can be in several, mapped to `deferrable_load_groups.max_power` with
   the final load numbers. State in the guide that this limits the average of a step and is no protection for a
   circuit.
4. When not everything fits: first refuse what is impossible alone. Then one diagnostic dry run with a positive
   `deferrable_load_max_cost` for open needs; it returns a set that fits. Solve again with that set as
   mandatory. Prefer more needs, then the earlier deadline, then cost. If the house is infeasible without any
   open need, say so and blame no machine. Never touch `set` and `running`.
5. Results. `Optimal` and `Optimal (Incumbent)` are used after the check in step 2. `Optimal (Relaxed)` and
   `Optimal_Inaccurate` are used only when every affected load passes a check; otherwise they count as no
   result. No result is not proof that nothing fits.
6. One time budget for the whole cycle, retries and diagnosis included. EMHASS's 45 s apply to each solver call,
   and flexd's request waits up to 300 s today. When the budget is spent, keep the last schedule after checking
   it against the clock and the registry.
7. Snapshot, solve, compare generation under one lock, publish. An outdated result is dropped, and one new
   solve is queued for all changes since. Announcing a need triggers a solve; until then `reason: planning`.
8. Calm: solve the previous schedule as fixed starts and compare household cost on the same forecasts.

## Done when

- `python -m pytest -q` passes in `prototypes/flexd`, with tests for:
  - eight needs at once: whole blocks, in time, limits kept; then one `set`, one `running`, one `cancelled`;
  - the A, B, C case above: A and one of the others get times, the third a reason;
  - an infeasible house without any open need;
  - a profile with a phase of zero watts at each end and in the middle, against a quiet window;
  - `set` arriving during a solve; a result that comes too late to be started;
  - every status EMHASS can return, and none;
  - over a day of re-solves with a noisy forecast each run happens once and the schedule does not swing.
- For the audit's single machine, `start_at` is the start that trying every start finds.
- The compose smoke test takes three devices through a day against EMHASS `v0.21.0`.
- Demands that do not use this send the same payload as before (test).
