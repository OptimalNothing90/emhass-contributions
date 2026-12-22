# flexd as evcc's optimizer backend

@@VERDICT@@

Date: 2026-12-22. evcc `nightly.20261222-6565718` (0.322.0-dev, contains evcc-io/evcc#37274), EMHASS
0.21.0, evcc-io/optimizer contract at `aaf3558`. Roadmap package E2. Everything ran in Docker with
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
| `s_goal`, `s_initial`, `eta_c` | `energy_target_wh` = (goal - initial) / eta | next open goal only. **Lost** until then: later goals |
| slot of the goal | `deadline` | end of the slot. After the EMHASS horizon only the energy that the time behind the horizon cannot deliver is asked for |
| `c_max` | `nominal_power_w`, load is `modulating` | |
| `c_min` | `p_min_w`, sent as `minimum_power_of_deferrable_loads` | new in flexd, sent only with the flag |
| `p_demand` without goal | demand from the first to the last of these slots | in mode `now` evcc charges anyway, the plan only has to know. Slots with gaps (a smart cost limit) may be moved |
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
when a car's task changed (goal, deadline, power limits, or missing energy that charging does not explain, which also catches another car in the same place) or when there is no usable plan.
evcc waits up to 90 s for that. A solve on every call would replan heat pump and hot water every
5 minutes in the middle of their steps. Consequence: flexd's solve on the grid boundary uses the car's
energy from the last call, up to 5 minutes old.

**House battery entries.** Echo EMHASS's plan. When both sides know the same number of batteries they
are matched by order, otherwise the total is split by capacity. When no car has a task and flexd has no
plan, the battery is reported as idle.

**`gt` or EMHASS's load forecast?** EMHASS's own. `gt` contains heating loadpoints and unmodelled
chargers. A heat pump that flexd plans as a load would count twice.

**What does evcc do on an error?** @@ERROR@@

## Simulated run

@@RUN@@

## Limits of this spike

- One car, three phases, no PV, no phase switching. The surplus behaviour is read, not run.
- flexd does not solve when it has no demand. A house with only an evcc car and a battery has no
  EMHASS plan while the car is away.
- A demand evcc no longer mentions ages out after 15 minutes. With a house battery in evcc it is
  withdrawn on the next call.
- A plan that EMHASS rejects is answered with an error and the car's demand is withdrawn, so that the
  rest of the house keeps a plan.
- A rest below one 6 A step is rounded up to one step. E1 rounded to the nearest; here evcc reports
  the remaining energy on every call and stops at the goal.
- Forced charging enters the plan as a hard amount. Two 11 kW cars in mode `now` behind a 12 kW grid
  limit have no solution: evcc gets an error and still charges, and EMHASS plans without the cars. A
  product version should add forced charging to the load forecast instead.
- `POST /optimize/charge-schedule` has no authentication, like the rest of flexd's API.
- The guard against a commandable battery sees only grid charging and grid discharging. A battery that
  evcc can only hold is not visible in the request. The check in evcc's `GET /api/state` stays
  mandatory.
