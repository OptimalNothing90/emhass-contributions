# flexd as evcc's optimizer backend

**It works in simulation, and it is worth building.** evcc accepted flexd as its optimizer without a
change on evcc's side. The simulated charger followed EMHASS's plan through five 15-minute slots, two
charging and three stopped, within about 10 seconds of each slot change. When flexd was killed, evcc
kept the last plan for 30 minutes, then finished with its own planner and reached the target. It is
not ready for a real house: see [Conditions for real hardware](#conditions-for-real-hardware).

Date: 2026-12-25 (started 2026-12-22). evcc `nightly.20261222-6565718` (0.322.0-dev, contains evcc-io/evcc#37274), EMHASS
0.21.0, evcc-io/optimizer contract at `9f8c9d2`. Roadmap package E2. Everything ran in Docker with
simulated devices and synthetic data. "Read" marks what comes from evcc's source at `7d2e21a` and was
not run.

- Adapter: `prototypes/flexd/src/flexd/transports/evcc_optimizer.py`, off unless
  `evcc_optimizer.enabled` is set.
- Recorded requests: `prototypes/flexd/tests/fixtures/evcc/`.
- Simulation: `prototypes/flexd/tests/e2e/evcc/run.sh`. Log of the run:
  [`evcc-optimizer-backend/`](evcc-optimizer-backend/).

## What evcc sends

One request about every 5 minutes at level `full`. It holds one entry per connected car, then one per
house battery that has a capacity and a SoC.

| Situation | Car entry |
|---|---|
| unplugged | none. The house battery is sent alone; without one evcc does not call at all (read) |
| plugged in, no plan | `s_initial`, `s_max`, `c_min` 4140, `c_max` 11040. No goal |
| 80 % by 07:00 | the same plus `s_goal` 48000 Wh at the slot that ends at 07:00 |
| mode `now`, charging | `p_demand` at full power until the car is full, no goal |
| SoC unknown, no plan | `s_initial` is the energy charged in this session, `s_max` the whole battery. Nothing in the request says that the SoC is unknown |
| SoC unknown, 20 kWh by 07:00 | `s_goal` = `s_initial` + 20 kWh. The difference is right, the level is not |
| level `battery` instead of `full`, 80 % by 07:00 | no `s_goal`. evcc sends its own planner's schedule as `p_demand` |

evcc calls only when it has a price series of at least 8 slots and a home profile with a reading for
every quarter hour of the day. A fresh installation needs a day before the first call.

## Mapping

### Request

| evcc | flexd or EMHASS | Note |
|---|---|---|
| position in `batteries` | demand id `evcc-<index>` | **lost:** which car or loadpoint it is. The request has no name |
| `s_goal`, `s_initial`, `eta_c` (request or battery) | `energy_target_wh` = (goal - initial) / eta | next open goal only. **Lost** until then: later goals |
| slot of the goal | `deadline` | end of the slot. After the EMHASS horizon only the energy that the time behind the horizon cannot deliver is asked for |
| `c_max` | `nominal_power_w`, load is `modulating` | |
| `c_min` | `p_min_w`, sent as `minimum_power_of_deferrable_loads` | new in flexd, sent only with the flag |
| `p_demand` without goal | demand from the first to the last of these slots | in mode `now` evcc charges anyway, the plan only has to know. **Lost:** gaps between the slots, and `p_demand` next to a goal (always charge) |
| no goal, no `p_demand` | no demand, answer "no charge" | evcc then follows measured PV surplus by itself |
| `s_max` | cap of the reported SoC | |
| house battery entry | not used for planning | EMHASS has its own battery model |
| `charge_from_grid` or `discharge_to_grid` on a house battery | request refused | evcc could command this battery |
| `dt` | time axis | the request has no time stamp; the end of slot 0 is rounded to the quarter hour |
| `gt`, `ft`, `p_N`, `p_E` | not used for planning | EMHASS keeps its own forecasts and prices |
| `s_cap` | **lost** | late charging: evcc holds the rest back for the hour before departure |
| `uncertainty` | **lost** | evcc's risk margin (30 % less sun, 20 % more load by default) |
| `circuits`, `grid` | **lost** | EMHASS has its own grid limit. A sub-circuit for two chargers would need a group budget |
| `p_a` | **lost** | value of energy left in the car. EMHASS stops at the goal |
| `c_active` | **lost** | EMHASS does not know that the car is charging, so a switch costs nothing |
| `c_priority`, `strategy` | **lost** | tie-breaking only |

### Response

| evcc | from |
|---|---|
| `batteries[car].charging_power` | `P_deferrable{k}` over the slot, in Wh |
| `batteries[car].state_of_charge` | `s_initial` plus charged energy times `eta_c` |
| `batteries[house]` | `P_batt`, `SOC_opt` |
| `grid_import`, `grid_export` | `P_grid`; after the end of the EMHASS horizon `gt` - `ft` |
| `status` | `Optimal` when an adopted plan covers the request |
| `objective_value` | cost of the grid flow at evcc's prices, for display |

`grid_import` is not only for display. evcc reads a charge that needs no grid import as PV surplus and
hands the car to its own surplus loop, unless it sees the house battery discharge
(`surplusShare`, `core/loadpoint_optimizer.go`, read). If evcc has no house battery meter and EMHASS
feeds the car from the battery, the car would not charge. The adapter therefore adds a discharge that
evcc cannot see to the import.

## The four questions

**Answer from the adopted plan or solve per call?** From the adopted plan. The adapter solves only
when a car's task changed (goal, deadline, power limits, or missing energy that charging does not explain, which also catches another car in the same place) or when there is no usable plan, which includes
every failed last cycle.
evcc waits up to 90 s for that. A solve on every call would replan heat pump and hot water every
5 minutes in the middle of their steps. Consequence: flexd's solve on the grid boundary uses the car's
energy from the last call, up to 5 minutes old.

**House battery entries.** Echo EMHASS's plan. When both sides know the same number of batteries they
are matched by order, otherwise the total is split by capacity. When no car has a task and flexd has no
plan, the battery is reported as idle.

**`gt` or EMHASS's load forecast?** EMHASS's own. `gt` contains heating loadpoints and unmodelled
chargers. A heat pump that flexd plans as a load would count twice.

**What does evcc do on an error?** It logs the error and keeps the last
result. Measured with flexd killed at 13:01:

1. For 30 minutes after the last good answer evcc goes on with the last plan, also into new slots: it
   stayed stopped and started the next planned slot at 13:15 without flexd.
2. At 13:30 it logged `cached result expired`. From then on evcc's own planner runs the charging plan.
3. The car reached its 56 % at 13:43, 47 minutes before the departure time.

This is safe for the car: it reaches its goal as with evcc alone. It is not free: step 2 charged for
13 minutes in an expensive slot, because evcc's planner finishes a short rest instead of stopping. The
limit of 30 minutes is evcc's (`2*tariff.SlotDuration`).

## Simulated run

House battery 10 kWh, car 60 kWh from 40 to 56 %, 11.04 kWh AC, ready by 14:30, plus a 2 kWh boiler as a
second flexible load. EMHASS and evcc saw cheap slots at 12:15, 12:45, 13:15 and 13:45. evcc alone saw
14:00 to 14:30 as cheaper still, so its own planner would have waited for that.

| Slot (CET) | EMHASS plan | Charger |
|---|---|---|
| 12:00 | 0 W | 0 W |
| 12:15 | 11040 W | 11040 W from 12:15:07 |
| 12:30 | 0 W | off at 12:30:07 |
| 12:45 | 11040 W | 11040 W from 12:45:07 |
| 13:00 | 0 W | off at 13:00:07 |
| flexd killed at 13:01 | | |
| 13:15 | last plan: 11040 W | 11040 W from 13:15:07 |
| 13:30 | last plan: 0 W | evcc's planner: 11040 W until 13:43 |

While flexd was up, charger and plan agreed in 356 of 360 samples (one every 10 s). The other four are the
first sample after each switch. The log ends at 14:25, five minutes before the departure time, with the car
at its target. evcc reported the battery as `controllable: false`.

The run used the adapter before its last small corrections (refusing a plan after a failed cycle, one call
at a time, per-battery efficiency). A 15-minute run with the final adapter gave the
same picture: off in the first slot, 11040 W from the start of the next one, as planned.

### evcc charges through a gap of one slot

An earlier run gave evcc one flat price. There the charger did not stop at all in a single stop slot:
`plan: avoid re-start within 15m0s, continuing until 00:45`. evcc bridges a gap of one slot when its own tariff
is not higher in the gap than in the next charging slot (`optimizerPlanGap`). **evcc and EMHASS need the
same tariff**, or short stops in EMHASS's plan are ignored. With a flat tariff on both sides a stop that
EMHASS plans for another load is ignored too when it is one slot long.

## Conditions for real hardware

1. **Read-only house battery in evcc.** `GET /api/state`, every entry of `battery.devices` has
   `controllable: false`. The adapter refuses requests that allow grid charging or discharging, but a battery
   that evcc can only hold is not visible in the request.
2. **F4: flexd shares EMHASS.** Today flexd replaces the loads in EMHASS's configuration, and does not solve
   without a demand. A house with only a car and a battery has no plan while the car is away.
3. **F6: only the plan that was asked for.** The first plan step is served up to one step early, and the
   tie between request, solve and plan is only the time stamp.
4. **F5: authentication.** `POST /optimize/charge-schedule` is open, like the rest of flexd's API.
5. **Forced charging as fixed load.** `p_demand` has to go into EMHASS's load forecast slot by slot, and the
   goal only gets what is left. Today it is a hard amount of energy: gaps are lost, `p_demand` next to a goal is
   ignored, and two 11 kW cars in mode `now` behind a 12 kW limit have no solution. evcc then gets an
   error and still charges, while EMHASS plans without the cars.
6. **Same tariff in evcc and EMHASS**, see above.
7. A run with PV surplus and one with phase switching. Both are read here, not run.

## Limits of this spike

- One car, three phases, no PV, no phase switching. The surplus behaviour is read, not run.
- A demand evcc no longer mentions ages out after 15 minutes. With a house battery in evcc it is
  withdrawn on the next call.
- A plan that EMHASS rejects is answered with an error and the car's demand is withdrawn, so that the
  rest of the house keeps a plan.
- A rest below one 6 A step is rounded up to one step. E1 rounded to the nearest; here evcc reports
  the remaining energy on every call and stops at the goal.
- Cars are known by their place in the request. A swap is noticed by the missing energy, not by a name.
- evcc-io/optimizer changed its contract while this ran (#373, efficiency per battery). The adapter reads
  it; the recorded requests are older. Expect more of this: the contract has no version number.
