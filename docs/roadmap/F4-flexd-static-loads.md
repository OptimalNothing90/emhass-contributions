# F4: flexd shares EMHASS with loads it does not manage

Branch `fix/flexd-static-loads` in this repo. Needs E2 merged (same files). Card FLEXD-1. Size M.

## Why

flexd tells EMHASS that the house has exactly as many deferrable loads as flexd has demands, and
numbers them by demand id. A heat pump or hot water tank that sits in EMHASS's own configuration
drops out of the plan or receives the wrong values. When nobody has registered a demand, flexd does
not solve at all, so the house battery gets no fresh plan either. Until this works, flexd can only
own an EMHASS instance that does nothing else, and E2's promise (the car planned together with heat
pump, hot water and battery) does not hold.

## Start here

- `prototypes/flexd/src/flexd/aggregator.py`: `build_runtimeparams` (`ordered`, `slot`, and the final
  `payload.update` with `number_of_deferrable_loads`); `FLEXD_CANONICAL_KEYS`.
- `prototypes/flexd/src/flexd/scheduler.py`: `if not demands: result = "skipped"`.
- `runtime_params.py`: the provider that supplies prices and forecasts per solve.
- Upstream: `src/emhass/utils.py`, `treat_runtimeparams` (`def_load_config` sets the number of loads
  from its own length; padding of per-load lists; a later step derives the final count).

## Steps

1. Reproduce in a test: a provider document that describes a thermal load plus one registered demand.
   Show what reaches EMHASS today.
2. Let the user describe the loads EMHASS already has, as fixed first slots: every per-load list,
   including `def_load_config`. They come from `flexd.yaml` or, per solve, from the provider document
   (temperatures and windows change). flexd appends its demands behind them. flexd never publishes
   setpoints for the fixed slots.
3. Send every per-load list at full length (fixed plus flexible), with explicit defaults, and
   `def_load_config` with an empty object for each load that is not thermal: EMHASS takes the number of loads
   from the length of `def_load_config`, so a shorter list drops the appended demands again. Fail loudly when
   a list has another length. Include load groups and `def_availability`.
   Refuse `heat_topology` for now: EMHASS appends or replaces loads itself in that mode.
4. `verify_plan_structure` checks slots 0 to N-1. Check the slots that flexd's demands really have, and the
   plan's start also when there are no demands.
5. Add a setting that solves with zero demands when fixed loads or a battery exist. Default: today's
   behaviour.
6. Describe in the README which case a user is in: flexd owns the instance, or shares it. Name the
   rule "one caller per EMHASS instance", and that EMHASS's own scheduler (upstream issue 1493), once
   it exists, would be a second caller.

## Done when

- `python -m pytest -q` passes in `prototypes/flexd`, with tests for: slot numbering with two fixed
  loads and two demands; list length mismatch; zero demands with and without the setting; unchanged
  payload when nothing is configured.
- The compose smoke test has a phase with one thermal load in `def_load_config` and one demand. Both
  get a plan, and flexd publishes only the demand.
