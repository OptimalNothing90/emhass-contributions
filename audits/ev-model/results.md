EMHASS 0.21.0, written by `run.py`

## Scenarios

| Scenario | Model | Status | Car kWh (AC) | Car SOC after | Steps 0<P<4140 W / charging | House battery to car kWh | House battery out kWh | House SOC end | Cost EUR | Cost, gap 0 | Solve s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| a | battery, `soc_final` | Optimal | 26.7 | 80.0% | 0 / 5 | 0.0 | 8.6 | 50% | 8.45 | 8.45 | 0.26 |
| a | battery, `soc_target` | Optimal | 26.7 | 80.0% | 0 / 5 | 0.0 | 8.6 | 50% | 8.45 | 8.45 | 0.34 |
| a | load, raw | Optimal | 26.7 | 80.0% | 0 / 5 | 0.0 | 8.6 | 50% | 8.45 | 8.45 | 0.29 |
| b | battery, `soc_final` | Optimal | 26.7 | 80.0% | 0 / 5 | 0.0 | 8.6 | 50% | 5.22 | 5.22 | 0.19 |
| b | battery, `soc_target` | Optimal | 26.7 | 80.0% | 0 / 5 | 0.0 | 8.6 | 50% | 5.22 | 5.22 | 0.19 |
| b | load, raw | Optimal | 26.7 | 80.0% | 0 / 5 | 0.0 | 8.6 | 50% | 5.22 | 5.22 | 0.32 |
| c | battery, `soc_final` | Optimal | 10.0 | 55.0% | 8 / 8 | 0.0 | 5.1 | 50% | 1.31 | 1.31 | 0.50 |
| c | battery, `soc_target` | Optimal | 10.0 | 55.0% | 8 / 8 | 0.0 | 5.1 | 50% | 1.31 | 1.31 | 0.29 |
| c | load, raw | Optimal | 10.0 | 55.0% | 0 / 4 | 3.1 | 8.2 | 50% | 1.34 | 1.34 | 0.61 |
| d | battery, `soc_final` | Optimal | 22.1 | 73.1% | 0 / 4 | 0.0 | 0.0 | 50% | 10.42 | 10.42 | 0.17 |
| d | battery, `soc_target` | Infeasible | - | - | - | - | - | - | - | - | 0.29 |
| d | load, raw | Infeasible | - | - | - | - | - | - | - | - | 0.28 |
| d | load, fitted | Optimal | 22.1 | 73.1% | 0 / 4 | 0.0 | 0.0 | 50% | 10.42 | 10.42 | 0.14 |
| e | battery, `soc_final` | Optimal | 26.7 | 80.0% | 0 / 5 | 2.6 | 8.6 | 50% | 7.48 | 7.48 | 0.22 |
| e | battery, `soc_target` | Optimal | 26.7 | 80.0% | 0 / 5 | 2.6 | 8.4 | 50% | 7.51 | 7.48 | 0.19 |
| e | load, raw | Optimal | 26.7 | 80.0% | 0 / 5 | 2.6 | 8.6 | 50% | 7.48 | 7.48 | 0.20 |
| f1 | battery, `soc_final` | Optimal | 13.3 | 60.0% | 5 / 6 | 6.2 | 8.6 | 10% | 6.94 | 6.94 | 0.17 |
| f1 | battery, `soc_target` | Optimal | 13.3 | 60.0% | 5 / 6 | 6.2 | 8.6 | 10% | 6.94 | 6.94 | 0.18 |
| f1 | load, raw | Optimal | 13.3 | 60.0% | 0 / 4 | 6.2 | 8.6 | 10% | 6.94 | 6.94 | 0.14 |
| f2 | battery, `soc_final` | Optimal | 13.3 | 60.0% | 1 / 4 | 0.1 | 8.5 | 10% | 5.50 | 5.50 | 0.18 |
| f2 | battery, `soc_target` | Optimal | 13.3 | 60.0% | 1 / 4 | 0.1 | 8.5 | 10% | 5.50 | 5.50 | 0.37 |
| f2 | load, raw | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 5.50 | 5.50 | 0.20 |
| f3 | battery, `soc_final` | Optimal | 13.3 | 60.0% | 2 / 4 | 3.0 | 8.6 | 10% | 5.50 | 5.50 | 0.20 |
| f3 | battery, `soc_target` | Optimal | 13.3 | 60.0% | 2 / 4 | 3.0 | 8.6 | 10% | 5.50 | 5.50 | 0.17 |
| f3 | load, raw | Optimal | 13.3 | 60.0% | 0 / 3 | 3.7 | 8.6 | 10% | 5.50 | 5.50 | 0.25 |
| g | battery, `soc_final` | Optimal | 0.0 | 40.0% | 0 / 0 | 0.0 | 8.6 | 50% | 3.11 | 3.11 | 0.38 |
| g | battery, `soc_target` | Optimal | 0.0 | 40.0% | 0 / 0 | 0.0 | 8.6 | 50% | 3.11 | 3.11 | 0.20 |
| g | load, raw | Optimal | 0.0 | 40.0% | 0 / 0 | 0.0 | 8.6 | 50% | 3.11 | 3.11 | 0.15 |
| h | battery, `soc_final` | Optimal | 1.0 | 80.0% | 1 / 1 | 0.0 | 8.6 | 50% | 3.31 | 3.31 | 0.26 |
| h | battery, `soc_target` | Optimal | 1.0 | 80.0% | 1 / 1 | 0.0 | 8.6 | 50% | 3.31 | 3.31 | 0.21 |
| h | load, raw | Infeasible | - | - | - | - | - | - | - | - | 0.50 |
| h | load, fitted | Optimal | 0.0 | 78.5% | 0 / 0 | 0.0 | 8.6 | 50% | 3.11 | 3.11 | 0.16 |

## Workarounds

| Scenario | Model | Status | Car kWh (AC) | Car SOC after | Steps 0<P<4140 W / charging | House battery to car kWh | House battery out kWh | House SOC end | Cost EUR | Cost, gap 0 | Solve s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| c | battery, surplus only (reward 0.6) | Optimal | 13.5 | 60.2% | 10 / 10 | 0.0 | 5.1 | 50% | 1.59 | 1.59 | 0.24 |
| f1 | load, no discharge in the steps of plan 1 | Optimal | 13.3 | 60.0% | 0 / 4 | 6.2 | 8.6 | 10% | 6.94 | 6.94 | 0.18 |
| f1 | load, same, car pinned to those steps | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 7.86 | 7.86 | 0.23 |
| f1 | load, discharge capped at house load | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 7.50 | 7.50 | 0.13 |
| f1 | battery, discharge capped at house load | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 7.50 | 7.50 | 0.19 |
| f1 | load, group with house battery, discharge weight 0 | Optimal | 13.3 | 60.0% | 0 / 4 | 6.2 | 8.6 | 10% | 6.94 | 6.94 | 0.15 |
| f1 | load, group with house battery, discharge weight -1 | Optimal | 13.3 | 60.0% | 0 / 4 | 6.2 | 8.6 | 10% | 6.94 | 6.94 | 0.15 |
| f2 | load, no discharge in the steps of plan 1 | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 5.50 | 5.50 | 0.15 |
| f2 | load, same, car pinned to those steps | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 5.50 | 5.50 | 0.15 |
| f2 | load, discharge capped at house load | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 5.50 | 5.50 | 0.17 |
| f2 | battery, discharge capped at house load | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 5.50 | 5.50 | 0.21 |
| f2 | load, group with house battery, discharge weight 0 | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 5.50 | 5.50 | 0.15 |
| f2 | load, group with house battery, discharge weight -1 | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 5.50 | 5.50 | 0.14 |
| f3 | load, no discharge in the steps of plan 1 | Optimal | 13.3 | 60.0% | 0 / 3 | 3.4 | 8.6 | 10% | 5.50 | 5.50 | 0.26 |
| f3 | load, same, car pinned to those steps | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 5.50 | 5.50 | 0.31 |
| f3 | load, discharge capped at house load | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 5.50 | 5.50 | 0.18 |
| f3 | battery, discharge capped at house load | Optimal | 13.3 | 60.0% | 0 / 3 | 0.0 | 8.6 | 10% | 5.50 | 5.50 | 0.16 |
| f3 | load, group with house battery, discharge weight 0 | Optimal | 13.3 | 60.0% | 0 / 3 | 3.5 | 8.6 | 10% | 5.50 | 5.50 | 0.41 |
| f3 | load, group with house battery, discharge weight -1 | Optimal | 13.3 | 60.0% | 0 / 3 | 3.7 | 8.6 | 10% | 5.50 | 5.50 | 0.32 |
| c | load, discharge capped at house load | Optimal | 10.0 | 55.0% | 0 / 4 | 0.0 | 5.1 | 50% | 1.99 | 1.99 | 1.47 |

## Charge limit

- `battery_charge_power_max` 9900 at efficiency 0.9: highest planned AC power 9900 W
- `battery_charge_power_max` 11040 at efficiency 0.9: highest planned AC power 11040 W

## Sweep over the start SOC (0.40 to 0.79 in steps of 0.01, target 0.80)

| Scenario | Model | Runs | Runs with a step 0<P<4140 W | Infeasible | Largest cost gap to the other model EUR |
|---|---|---|---|---|---|
| b | battery | 40 | 15 | 0 | 0.148 |
| b | load, raw | 40 | 0 | 3 | 0.148 |

## Closed loop

| Scenario | Model | Charger starts from W | Car kWh | Car SOC at departure | Ticks asking 0<P<4140 W | Failed ticks | House SOC | Cost EUR |
|---|---|---|---|---|---|---|---|---|
| a | battery | 2070 | 26.7 | 80.0% | 0 | 0 | 96% | 8.26 |
| a | load | 4140 | 26.7 | 80.0% | 0 | 0 | 96% | 8.21 |
| b | battery | 1 | 26.7 | 80.0% | 1 | 0 | 96% | 5.19 |
| b | battery | 2070 | 26.7 | 80.0% | 1 | 0 | 96% | 5.12 |
| b | battery | 4140 | 26.7 | 80.0% | 1 | 0 | 96% | 5.12 |
| b | load | 4140 | 26.7 | 80.0% | 0 | 0 | 96% | 4.98 |
| c | battery | 1 | 10.3 | 55.5% | 5 | 0 | 14% | 0.88 |
| c | battery | 2070 | 10.3 | 55.5% | 6 | 0 | 14% | 0.94 |
| c | battery | 4140 | 8.0 | 52.0% | 15 | 0 | 14% | 2.55 |
| c | load | 4140 | 10.0 | 55.0% | 0 | 0 | 14% | 0.31 |
| d | battery | 2070 | 22.1 | 73.1% | 0 | 0 | 50% | 6.83 |
| d | load | 4140 | 22.1 | 73.1% | 0 | 0 | 50% | 6.83 |

## Warnings and errors EMHASS logged

- d, battery, `soc_target`: Battery 1: intermediate soc_target=0.8 may be unreachable by timestep 3: from soc_init=0.4 the maximum reachable SoC is ~0.731 given battery_charge_power_max, battery_charge_efficiency, battery_availability and battery_charge_power_derating; the optimization may be infeasible.
- d, battery, `soc_target`: Optimization failed with status: 'infeasible'. Retrying with the on/off constraints relaxed...
- d, battery, `soc_target`: Relaxed optimization also failed with status: infeasible
- d, battery, `soc_target`: Cost function cannot be evaluated or Infeasible/Unbounded
- d, load, raw: Deferrable load 0 : Available timeframe is shorter than the specified number of hours to operate. Optimization will fail.
- d, load, raw: Optimization failed with status: 'infeasible'. Retrying with the on/off constraints relaxed...
- d, load, raw: Relaxed optimization also failed with status: infeasible
- d, load, raw: Cost function cannot be evaluated or Infeasible/Unbounded
- g, battery, `soc_target`: Battery 1: soc_target=0.8 ignored, the battery is not available at any timestep of the horizon.
- h, load, raw: Optimization failed with status: 'infeasible'. Retrying with the on/off constraints relaxed...
- h, load, raw: Relaxed optimization also failed with status: infeasible
- h, load, raw: Cost function cannot be evaluated or Infeasible/Unbounded
