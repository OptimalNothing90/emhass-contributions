# F4: flexd shares EMHASS with loads it does not manage

Branch `fix/flexd-static-loads` in this repo. E2's spike changes the same files; whoever merges
later rebases. Card FLEXD-1. Size M.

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
   from the length of `def_load_config`, so a shorter list drops the appended demands again. Never add
   `operating_timesteps_of_each_deferrable_load`: its mere presence zeroes the hours of every load.
   Fail loudly when a list has another length, and before the request when the final number of loads exceeds
   what EMHASS takes (100 loads, 100,000 load and battery steps). Include load groups and `def_availability`.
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
- A test runs EMHASS's own `treat_runtimeparams` on the payload and checks the lists it hands to the solver.
- The compose smoke test has a phase with one thermal load in `def_load_config` and one demand. Both
  get a plan, and flexd publishes only the demand.

## Outcome

2026-12-25, branch `fix/flexd-static-loads`.

- `python -m pytest -q`: `516 passed, 1 warning`. `tests/test_fixed_loads.py` covers slot numbers with two
  fixed loads and two demands, wrong lengths, zero demands with and without the setting, and the unchanged
  payload when nothing is configured. Its first test shows the problem: with one thermal load and one
  demand EMHASS was told of one load, and the heater's model sat on the demand's slot.
- `bash tests/e2e/test_compose_smoke.sh` against `ghcr.io/davidusb-geek/emhass:v0.21.0`: `E2E OK`, with
  `PASS (thermal+demand) loads in the plan ['P_deferrable0', 'P_deferrable1']`,
  `the heater runs {'P_deferrable0': 19.6..., 'P_deferrable1': 2.0}` (kWh) and over MQTT only
  `flexd/plan/demands/e2e-dishwasher/on=0 flexd/plan/demands/e2e-dishwasher/setpoint=0`. Two more phases
  solve without a demand: the heater alone, and a battery with no load at all.
- Codex review with `gpt-6.2-sol`: ten findings. Fixed: a topology or per-load list saved in EMHASS reaching
  a demand, sensor name lists, dates in the YAML, gaps in the smoke test, two sentences in the docs.
  Series inside a list are checked in F6. Left as it is: more than 100 loads, which EMHASS refuses with
  its own reason.

Decisions:

- One number, `fixed_loads`, and EMHASS's own key names. The lists come through the two doors flexd already
  has: `extra_runtime_params` for what never changes and the provider document for what does. A second
  description of the same loads would have to be translated and could drift.
- While it is set, flexd describes every load in every request. EMHASS's saved per-load lists are numbered
  for its own loads and would otherwise land on a demand. flexd logs which lists it fills with defaults.
- Five lists are required, because leaving them out would silently replace the heat pump's settings.
- A saved `heat_topology` is switched off in flexd's requests; one in flexd's own inputs is refused.
- `solve_without_demands` is a statement of the user. flexd does not know whether EMHASS has a battery.

Not run: a real EMHASS configuration with `thermal_battery`, shared tanks or load groups.
