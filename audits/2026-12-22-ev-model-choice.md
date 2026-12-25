# EV model choice: deferrable load or second battery

Plan the car as a **modulating deferrable load** when evcc (or any charger with a 6 A minimum)
executes the plan and the car only charges. Use the **second battery** for a bidirectional charger,
or when the plan should take "whatever PV is left" without naming an amount of energy. What the load
model loses: EMHASS no longer sees the state of charge, it cannot plan discharging, and it cannot
express an open-ended surplus tier. The caller must turn the SOC into energy, cut that energy to what
the window can hold and round a small rest. Skipping this makes the plan for the whole house fail
(scenarios d and h).

Date: 2026-12-22. EMHASS 0.21.0 from PyPI. Roadmap package E1. Data:
[`ev-model/results.md`](ev-model/results.md), written by [`ev-model/run.py`](ev-model/run.py).

## Setup

- 48 steps of 30 minutes. House battery 10 kWh, 5 kW, efficiency 0.95. Car 60 kWh, 4140 to 11040 W
  AC (6 to 16 A on three phases), efficiency 0.9. Export 0.08 EUR/kWh, grid limit 17 kW. All data is
  synthetic.
- Each payload passes EMHASS's own parameter handling and `naive_mpc_optim` as a dry run. Only the
  call to Home Assistant's `/api/config` is replaced. The HTTP route itself was not exercised.
- "House battery to car" is house battery discharge above the house load that PV leaves over. That is
  the rule package U5 wants.
- Costs cover the whole horizon for the house and the car. They were solved with the default gap of
  1 % and with gap 0. The two differ in one row, by 0.03 EUR.

## Results

| Scenario | Battery (`soc_final`) | Load |
|---|---|---|
| a: 40 to 80 % by 07:00, flat night | 8.45 EUR, target met | same |
| b: with a cheap block | 5.22 EUR, target met | same |
| c: PV surplus below 4140 W | 1.31 EUR, **8 of 8 steps below 6 A** | 1.34 EUR, 4 steps, none below 6 A, 3.1 kWh from the house battery |
| d: target out of reach | 73.1 %, no message | raw energy: **infeasible**; cut to the window: 73.1 % |
| e: absence between two windows | target met, 0 Wh while away | same |
| f1: house battery full, car leaves in the expensive evening | 6.2 kWh house battery to car, 5 of 6 steps below 6 A | 6.2 kWh, none below 6 A |
| f2: same, car leaves 07:00 | 0.1 kWh | 0 kWh |
| f3: same, one price all day | 3.0 kWh | 3.7 kWh |
| g: car away | 0 Wh, feasible | same, with 0 operating hours |
| h: 1 kWh missing | one step at 2000 W | raw energy: **infeasible**; rounded: 0 kWh, stops at 78.5 % |

Solve time does not separate the models. On an idle machine all solves of these scenarios took 0.05
to 0.21 s. The times in `results.md` were taken while other work loaded the machine.

### How often a plan asks for less than 6 A

- Night charging (scenario b, 40 start SOCs from 40 to 79 %): 15 of 40 battery plans contain such a
  step. It is the rest that does not fill a step. The cost difference to the load model is at most
  0.15 EUR. The raw load is infeasible in 3 of 40 runs, where less than one 6 A step is missing.
- PV surplus (c): every step.

### Closed loop

The plan is renewed every step, and a charger that knows only 0 or 4140 to 11040 W executes it. The
house battery follows its planned setpoint.

- a, b and d: both models reach the same SOC. The battery model costs 0.05 EUR more in
  a and 0.14 to 0.21 EUR more in b.
- c: the battery model costs 0.88 or 0.94 EUR when the charger rounds requests up, against 0.31 EUR for
  the load. When the charger ignores requests below 6 A, the car misses its target (52 instead of 55 %)
  and the cost is 2.55 EUR. A house battery that balances the meter by itself would shrink this gap.

## Workarounds

| Workaround | Result |
|---|---|
| `soc_final` as soft target | Works. It delivers what fits and never fails, but logs nothing on a miss: compare the last `SOC_opt_1` with the target. `soc_target` makes d infeasible for the whole house |
| No house battery discharge in the car's steps | Not reliable. In f1 and f3 the car moves to other steps and still takes 6.2 and 3.4 kWh. It holds only when the car is pinned to the steps of the first plan, which costs 0.92 EUR in f1 |
| House battery discharge capped at the house load, all steps | **Works in one solve and for both models.** 0 kWh into the car in f1, f2 and f3, and the battery still delivers its 8.6 kWh to the house |
| Group budget with the house battery as member | No effect on the flow into the car. Only weights from -1 to 0 are allowed for discharge, so discharge can loosen a budget and never tighten it |
| `battery_soc_final_reward_factor` 0.6, `soc_final` = current SOC (battery model) | Gives the open surplus tier in this scenario: 13.5 kWh from PV. It is not a rule "PV only": with a high last price, charging from a cheap grid pays too. All 10 steps are below 6 A. The factor applies to every battery |

The cap is one runtime key. `load` and `pv` are the forecasts sent in the same payload:

```python
"battery_discharge_availability": [
    [min(1, max(0, load[t] - pv[t]) / (discharge_power_max * discharge_efficiency)) for t in range(H)],
    0,  # the car, battery model only
]
```

The cap has a price where the house battery would have helped: 0.56 EUR in f1 and 0.65 EUR in c, where
it no longer bridges the gap between PV surplus and 6 A. In f2 and f3 it is free. It rests on the
load forecast and does not know other planned loads: a heat pump that EMHASS schedules in the same
run is cut off from the battery as well. It shapes the plan only. An inverter in self-consumption
mode still feeds the car unless it follows the planned setpoint.

## What the caller does for the load model

```python
step = 4140 * 0.5                                  # Wh, one step at 6 A
need = (target - soc) * capacity / efficiency      # Wh AC
need = min(need, connected_steps * 11040 * 0.5)    # d: never more than the window holds
if need < step:                                    # h: never less than one 6 A step
    need = step if need >= step / 2 else 0
operating_hours = need / 11040
```

The cut-off part is the shortfall to report (R15, R16). The window limit ignores the house load and
the grid limit, so a tight grid limit needs a smaller number.

## For the follow-up packages

- **U6 (minimum charge power): the numbers support the request**, with PV surplus as the case. For
  night charging the cost is small. State openly that the load model is a working alternative for
  charge-only cars. The need remains for the surplus tier and for bidirectional cars.
- **U5 (house battery not into the car): the numbers support documentation first.** The cap reaches
  0 Wh with an existing key. A new key would add two things: other planned loads stay served, and the
  caller does no arithmetic. Any such rule must be opt-in, because f1 and c get more expensive.
- **U4:** show the load payload with the arithmetic above and the battery payload for bidirectional
  cars. The cap belongs in the recipe.
- **D1:** R10 stays open for batteries. R16 is met by `soc_final`, without a message.
- **E2:** map evcc's request to the load model for charge-only cars.

## Correction to the gap audit

`2026-12-22-ev-gap-v0210.md` says to send `battery_charge_power_max: 9900` for 11 kW AC. That is wrong.
With 9900 the plan never exceeds 9900 W AC: the variable itself is bounded by the plain value
(`optimization.py:5510`), which is tighter than the limit at line 7019. Send the AC power.

## Not covered

- Single-phase charging (1380 W minimum) and phase switching. The gap below the minimum is smaller there.
- Discharging the car. Energy used while away (R5).
- Real prices, PV or load, and forecast errors.
