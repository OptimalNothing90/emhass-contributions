# EV charging requirements from the evcc side

**Purpose:** the modelling contract for an EV in the planner: what EMHASS has to be able to
express about a car that comes and goes, with the real evcc field each requirement maps to. It
was written as input to the multi-battery programme (upstream discussions #610 and #1150). Much
of it has shipped since; the mapping summary says what is covered at `v0.21.0` and what is open.
It is also the specification an EV demand has to satisfy in the registry sidecar of RFC 0001
(`rfcs/0001-shared-plan-registry.md`, prototype `prototypes/flexd/`).
**Scope:** planner-side modelling. Executor behaviour (phase switching, current steps, wake-ups,
override detection, transport and reason vocabulary) is not in this document any more; it moved
to RFC 0001, see the changelog and the stubs R11 to R13. Not a design for the core model.
**Verified against:** EMHASS release `v0.21.0` (`src/emhass/utils.py`,
`src/emhass/optimization.py`, `docs/passing_data.md`, `docs/config.md`); evcc release `0.321.1`
(2026-12-18): `api/chargemode.go`, `api/plans.go`, `server/http.go`,
`server/openapi.state.yaml`, `core/keys/loadpoint.go`, `core/loadpoint.go`,
`core/loadpoint_api.go`, `core/loadpoint_effective.go`, `core/loadpoint_optimizer.go`,
`core/site.go`, `core/site_optimizer_request.go`, `core/timer.go`, `util/grid/grid.go`. The
evcc statements were read, not run. EMHASS statements marked "measured" were run on 0.21.0 with
synthetic data; the scripts are in `audits/ev-model/`. Statements from one installation (LesIT1, evcc `0.315.2`) are marked as such.
Anything not verified is listed under "Open questions" at the end rather than stated as fact.
**Evidence:** `audits/2026-12-22-ev-gap-v0210.md` (EMHASS side),
`audits/2026-12-22-ev-model-choice.md` (both EV models measured),
`audits/2026-12-22-evcc-0321-delta.md` (evcc side).
**Author:** OptimalNothing90
**Date:** 2026-10-17 · **Revised:** 2026-12-25

## Changelog

- **2026-12-25.** Brought up to EMHASS `v0.21.0` and evcc `0.321.1`. No R-number changed.
  - **Shipped since the last revision:** availability, target and discharge budget per battery
    (0.18.8), availability per load (0.18.9), a discharge-only mask, a soft SOC reserve and power
    budgets with batteries and weights (0.19.0). What used to be "phase 2 (proposed)" is now the
    battery route.
  - **Mapping summary rebuilt** as two tables: the EMHASS payload per requirement and whether it
    was run, and what evcc and flexd do today as opposed to what is asked for.
  - **Still open in EMHASS:** minimum charge power for a battery (R10), energy used while away
    (R5), a reported shortfall (R16), a grid rule per tier or per battery (R21), and a rule that
    keeps the house battery out of the car (new note in R17).
  - **New:** "Which representation to use" (the measured choice) and "What evcc's optimizer
    request already carries".
  - **evcc:** a repeating plan has no time zone of its own since 0.321.0 (R19); `vehicleSoc` is
    cleared on disconnect since 0.319.1 (R6, R7, R14).
  - **Corrected:** `chargedEnergy`, `sessionEnergy` and `chargeRemainingEnergy` are published in
    Wh, not kWh (R8, R18, R20). evcc's own schema said kWh until it was fixed; the code published
    Wh on 0.315.2 as well.
  - **Closed:** Q5 (names shipped) and Q6 (answered by a run).
- **2026-11-05.** Q9 answered by one installation (LesIT1's comment of 2026-11-04 in #1): the
  grid rule of a tier reads the SOC the plan reaches, not the SOC at solve time; R21 item 3 now
  points to that answer. No number was changed or reused.
- **2026-11-04.** Revision after LesIT1's review in
  [OptimalNothing90/emhass-contributions#1](https://github.com/OptimalNothing90/emhass-contributions/issues/1)
  (comment of 2026-10-19) and the point-by-point reply of 2026-11-03. The document is now the
  modelling contract; executor concerns moved out. Numbering is stable: no R-number was reused,
  withdrawn ones stay as stubs so reports that cite them still resolve.
  - **New:** R21 (tiers: target, optional deadline, grid eligibility; "open-ended, no departure"
    as a first-class tier), R22 (shared site import cap).
  - **Folded into R21:** R3 (departure target) and R9 (target per departure).
  - **Moved to RFC 0001** (section "Executor concerns moved from ev-requirements.md"): R11 phase
    switching, R12 current steps, R13 interruptibility and wakes; override detection (was in
    R17); transport and reason vocabulary (was in R6, R7, R14, R15, R16, R18).
  - **Changed:** "Phase 1 as an interim" now says it cannot run next to a house battery that uses
    `soc_target`; R6 staleness per source, no single default; R7 `limitSoc` 0 is unset; R10
    minimum charge power is a modelling requirement; R17 evcc plans are inputs only, new
    `minSoc` line; R20 `vehicleSoc` is a float; R18 delivered energy feeds back because a
    circuit can trim below plan.
  - **Added:** column for evcc `0.315.2` next to `master` for the mode vocabulary, per-field
    version table, evidence that evcc's own optimizer knows `charge_from_grid` only as yes/no,
    LesIT1's answers to Q1, Q3, Q4, Q7, Q8 (marked as one installation, evcc 0.315.2).
  - **Closed or corrected:** Q2 closed (`vehicles.<name>.capacity`), Q5 attribution corrected,
    R11 example corrected to 3.9 kW, R13 reworded, Q9 added.
- **2026-10-17.** First version.

## How to read this document

Each requirement has a number, a statement, the fields it maps to on each side, and one
acceptance scenario. "Planner" is EMHASS. "Executor" is evcc. "Lifecycle layer" is the sidecar
of RFC 0001. The three roles are fixed by upstream #789: EMHASS recommends and never actuates;
no evcc or Home Assistant coupling code enters the core; the executor and the lifecycle layer
are glue outside it.

A car can be planned in EMHASS in two ways:

- **Load route: a deferrable load.** An amount of energy, a window, a nominal power and, for a
  modulating charger, a minimum power. EMHASS does not know the state of charge. The lifecycle
  layer uses this route, and so do the upstream recipes `docs/cookbook/ev_evcc_executor.md` and
  `docs/cookbook/ev_evcc_nodered_mqtt.md`.
- **Battery route: one more battery** in the `number_of_batteries` list, with an availability
  mask, its own SOC inputs and its own target. `docs/passing_data.md` ("Batteries that are not
  always connected: EV / V2G availability windows") describes it. It is available in
  `naive-mpc-optim` only.

Field names in backticks exist in the sources above. Names that do not exist yet carry the word
"proposed".

### Which representation to use

Measured on 0.21.0 with the same scenarios for both
([audit](../audits/2026-12-22-ev-model-choice.md)):

- **A car that only charges, behind a charger with a 6 A minimum: load route**, with
  `treat_deferrable_load_as_semi_cont` false and `minimum_power_of_deferrable_loads` at the 6 A
  power. Every planned step can be carried out.
- **A bidirectional charger, or a plan that should take whatever PV is left: battery route.**

What the load route cannot express: the state of charge, discharging, and "as much as is free"
without naming an amount (R21). Its energy is a hard requirement, so the caller has work to do:
turn the SOC gap into energy, cut that energy to what the window can hold, and round a rest
smaller than one step at minimum power. Without the cut, one car that arrives late makes the plan
for the whole house infeasible (R16).

What the battery route cannot express: a minimum charge power (R10). With a PV surplus below
4140 W every planned step was below 6 A, and in night charging 15 of 40 plans had one such step.

### evcc versions per field

Two evcc releases matter. `0.315.2` is what the one installation that reviewed this document
runs (LesIT1); `0.321.1` is what I read for this revision. A field not listed here is present on
`0.321.1` and not confirmed on `0.315.2`. "LesIT1" in the last column means one installation
checked it on the tag; I did not re-read the tag except where the row says so.

| Field or behaviour | 0.315.2 | 0.321.1 | Checked by |
|---|---|---|---|
| `vehicles.<name>.capacity` ("Usable battery capacity in kWh", `openapi.state.yaml`) | present | present | LesIT1 on 0.315.2; me on 0.321.1 |
| `vehicleSoc` type | number | number | LesIT1 on 0.315.2; me on 0.321.1 |
| `vehicleSoc` after disconnect | keeps the last session's value | set to 0 (since 0.319.1) | me on both |
| `vehicleSoc` of 0 | treated as unknown by the consumer | treated as unknown by evcc's own optimizer request | LesIT1's practice on 0.315.2; me on 0.321.1 |
| `limitSoc` | 0 means "no limit"; set to 0 on vehicle disconnect | same | LesIT1 on 0.315.2; me on 0.321.1 |
| `chargedEnergy`, `sessionEnergy`, `chargeRemainingEnergy` | published in Wh (the schema text says kWh) | Wh, schema corrected | me on both |
| SOC observation timestamp published | none | none (Q1) | LesIT1 on 0.315.2; me on 0.321.1 |
| `POST /api/vehicles/{name}/minsoc/{n}`, `effectiveMinSoc` (higher of vehicle and loadpoint value) | present | present | LesIT1 on 0.315.2; me on 0.321.1 |
| `effectivePlanTime`, `effectivePlanSoc`, `effectivePlanId`, `planEnergy`, `planTime` | not checked | present | me on 0.321.1 |
| `RepeatingPlan` | not checked | `weekdays`, `time`, `soc`, `active`; `tz` is gone since 0.321.0 | me on 0.321.1 |
| Vehicle wake-up timer (`wakeupTimeout` 30 s, `wakeupAttempts` 6 in `core/timer.go`) | not checked | present | me on 0.321.1 |
| `POST /api/loadpoints/{id}/mode/{now\|off}` | `now`, `off` present | present | LesIT1 uses `now` on 0.315.2; me on 0.321.1 |

### Mode vocabulary

The mode names differ between releases, so the requirements below do not depend on a mode
other than `now` and `off`, which both columns have.

| Mode | evcc 0.315.2 (LesIT1) | evcc 0.321.1 (me) |
|---|---|---|
| `off` | yes | yes |
| `now` | yes | yes |
| `minpv` | separate mode | accepted, normalised to `smart` with an always-charge flag |
| `pv` | separate mode | accepted, normalised to `smart` |
| `smart` | does not exist | exists |
| Automatic mode of evcc's optimizer (since 0.318.0) | does not exist | `off` (default), `battery` (home battery only) or `full` (home battery and loadpoints). Needs the experimental and optimizer settings and an authorised sponsor token. evcc master no longer asks for the token when the optimizer is self-hosted (evcc-io/evcc#37274, merged 2026-12-19, not in a release yet). |

If a statement here depends on the mode name, it says which column it is true for. A deployment
below 0.318 has no automatic mode. From 0.318 on, it must stay `off` for any loadpoint and any
home battery that the planner drives through mode or current commands (R17). The one exception is
a planner that answers evcc's optimizer calls itself, see the next section.

### What evcc's optimizer request already carries

At level `full`, evcc describes every connected car with a known capacity to its optimizer and
carries out the answer. The server is named in `OPTIMIZER_URI` and can be self-hosted; 0.321.1
still needs a sponsor token for it. A planner
behind that address gets a large part of this document already normalised. Read in 0.321.1
(`loadpointRequest` and `applyPlanGoal` in `core/site_optimizer_request.go`,
`core/loadpoint_optimizer.go`). flexd has answered these calls from an EMHASS plan in a simulated
run; the verdict is to build it, with conditions before real hardware (roadmap package
[E2](roadmap/E2-evcc-optimizer-backend.md)).

| Requirement | In the request or the execution | Limits |
|---|---|---|
| R1 charge-only | `d_max` 0 for a vehicle | |
| R3 departure and target | `s_goal` (Wh) at the slot of the plan's time. If the departure lies beyond the horizon, the goal is what full power could not deliver after the horizon | from the plan the person set in evcc, in mode `smart` only |
| R6 current SOC | `s_initial` (Wh) | no observation time. With an unknown SOC it is the energy charged in this session, and nothing marks that |
| R7 usable capacity | `s_max` (Wh) from capacity and `effectiveLimitSoc` | the vehicle's own API limit is not looked at |
| R9 target per departure | one `s_goal` entry per plan occurrence inside the horizon, repeating plans included | |
| R10 minimum and maximum power | `c_min`, `c_max` (W) from the effective currents and phases | |
| R11 phase switching | evcc picks the phases for the answered power; inside the 1p/3p gap it stays on one phase | |
| R12 current steps | evcc converts the answered power to a current | |
| R13 interruptibility | `c_active` says that the car is charging now; evcc bridges a gap of one slot in a running plan if its price is not higher | |

Not in the request: which vehicle it is, energy used while away (R5), the vehicle's `minSoc`
floor, and a grid rule per tier (R21). `charge_from_grid` is always true for a vehicle.

## A. Scope

### R1. Charge-only is the minimum scope; discharge (V2G) is optional and off by default

The planner must be able to plan an EV that can only take energy. Bidirectional capability is
an opt-in per vehicle, never assumed.

- Executor: evcc loadpoints charge only; no discharge API exists on a loadpoint in the sources
  read. Nothing to map.
- Planner, load route: a deferrable load is charge-only by construction.
- Planner, battery route: **not the default.** A battery entry discharges unless told otherwise
  (measured). `battery_discharge_availability` with an entry of 0 for the car, or a
  `battery_discharge_power_max` entry of 0, keeps it charge-only (both measured, with an export
  price above the import price). For a bidirectional car, `battery_discharge_energy_max` (Wh)
  caps the discharged energy per run.
- Lifecycle layer: `type: "ev"` demands are charge-only; a `charge_only` flag (proposed) must
  default to true.

Acceptance: a vehicle registered with no discharge capability never returns energy in any plan
slot, in any mode, including when export prices are higher than import prices. The sign
depends on the representation: a deferrable load's `P_deferrable{n}` is never negative; a
battery's `P_batt_{k}` is negative while charging and positive while discharging
(`src/emhass/optimization.py`, `p_sto_neg` is non-positive), so for an EV battery "never
discharges" means `P_batt_{k}` is never positive. A bidirectional vehicle discharges
only when its registration says so.

## B. Availability

R2, R4 and R15 describe one mechanism from the optimiser's side: a per-step availability mask
for the car (as LesIT1 puts it in #1: "R2, R4 and R15 collapse into it"). They stay
separate here because they have different executor sources and different acceptance scenarios.

### R2. Arrival (connection) opens the window

A demand starts when the vehicle is connected, not when the user remembers to register it.
The planner must not schedule charging before the connection instant.

- Executor: `connected` (bool, state key) flips true; `connectedDuration` (seconds) counts
  from it; `vehicleDetectionActive` says the executor is still identifying which vehicle.
- Planner, load route: `start_timesteps_of_each_deferrable_load` (slot index, 0 = now), or
  `def_availability` (0 to 1 per step and load).
- Planner, battery route: `battery_availability`, one entry per battery: null (always), a number
  or a list with a value from 0 to 1 per step. At 0 the battery neither charges nor discharges
  and its SOC is frozen. `number_of_batteries` stays the same when the car is away.
- Lifecycle layer: `window_start` (ISO datetime with offset; defaults to now when absent).

Acceptance: a demand registered with a `window_start` in the future gets zero power in every
slot before it; a demand registered at connection time gets its first eligible slot at the
current step, never earlier. If `vehicleDetectionActive` is true, the registration waits for
identification or uses the loadpoint default vehicle, and the choice is recorded.

### R3. Moved into R21 (tiers)

Withdrawn as a separate requirement. The departure instant and the target at departure are now
the optional deadline and the target of a tier (R21). The evcc plan endpoints it listed are not
used for writing any more (R17).

### R4. Several availability windows inside one horizon

A vehicle may leave in the morning and return in the afternoon inside a 48-slot horizon. The
planner must be able to plan the second window with the SOC the vehicle will have on return,
not the SOC it has now.

- Executor: repeating plans give the next departure per weekday; nothing in the loadpoint
  state announces a future return. The return time has to come from the consumer (calendar,
  habit, or the user).
- Planner, load route: `def_availability` takes any on/off pattern, so several windows share one
  energy target. Separate targets need a second deferrable load, and nothing links the two
  through a shared SOC.
- Planner, battery route: any pattern in `battery_availability`. The SOC carries over from one
  window to the next unchanged, because the trip in between is not modelled (R5).
- Lifecycle layer: one window per demand today. A consumer wanting two windows registers two
  demands; the second one's `energy_target_wh` is the consumer's estimate.

Acceptance: a vehicle connected 06:00 to 08:00 and again 17:00 to 23:00 gets a plan whose
energy in the second window is computed from the SOC expected at 17:00 (R5), and the first
window receives only what is needed for the morning trip plus any surplus the price signal
justifies. Under the load route, the per-demand result says the two windows are
unlinked.

### R5. Energy used while away

Between two windows the SOC drops by the trip. The planner needs that drop as an input; the
executor cannot supply it in advance.

- Executor: `vehicleSoc` (percent, float, state key) on reconnection is the ground truth;
  `vehicleRange` (km) and `vehicleOdometer` (km) are available for a consumer that wants to
  estimate from distance. A `vehicleSoc` of 0 is unknown, not empty (R6).
- Planner: **open.** Neither route has an input for it: at `v0.21.0` the SOC of an unavailable
  battery stays frozen. LesIT1 named "a runtime `soc_on_return`, or a driving-consumption delta"
  in #610 (proposed, not built) and notes in #1 that re-anchoring touches the terminal-SOC
  equality and needs its own design round. Workaround: a further battery entry for the second
  window with its own estimated `soc_init`, not linked to the first.
- Lifecycle layer: not expressible today; the consumer encodes its estimate in the second
  demand's `energy_target_wh`.

Acceptance: a vehicle leaving at 50 % and expected to use 15 % is planned to reach the
evening window at 35 %; when it actually returns at 30 %, the next cycle re-plans from 30 %
without manual intervention and the per-demand result shows the correction.

## C. State of the vehicle

### R6. Current SOC with an observation time and a staleness rule per source

Every plan needs the SOC it started from, when that SOC was observed, and what to do when it
is old. "Old" is a property of the source, so there is no single default age.

- Executor: `vehicleSoc` (percent, float, state key). The executor keeps a `socUpdated` instant
  internally (`core/loadpoint.go`), but no state key or API field publishes it in the sources
  read; on evcc 0.315.2 there is none either (Q1). SOC polling is configured per loadpoint:
  `charging` (default), `connected`, or `always`, with an interval. There is no route to force
  a SOC read. `vehicleSoc` may be a charger-estimated value when the vehicle has no API. A
  value of 0 is unknown, not a charge level. Since evcc 0.319.1 it is set to 0 on disconnect.
  Before that, the last session's value survived a replug, so a consumer on an older release must
  not trust the value until it changes after `connected` turns true.
- Why no single default, measured on one installation (LesIT1, evcc 0.315.2, cloud vehicle
  API, car at home): the worst gap between SOC updates was 26 minutes. A cloud API can also be
  billed per wake, so a forced read is not a free fix. Home Assistant's `last_reported` on the
  SOC entity stalls for long stretches during a steady charge (about an hour seen), so it is
  not a freshness signal either. A staleness limit of 30 minutes would have flagged healthy
  charges there.
- Consequence for the stamp: a consumer that stamps the SOC "at read time" learns when it
  fetched the value from the executor, not when the vehicle reported it. That detects a dead
  executor, not a stale cloud API. The observation time must come from the source that knows
  it, and where no source publishes one, the age limit for that source has to absorb the
  polling gap (so it is configured above the measured worst gap for that source).
- Planner, load route: SOC is not an input; the consumer converts to energy before calling.
- Planner, battery route: `soc_init` as a per-battery list (fraction 0 to 1, not percent; values
  above 1 are rejected). It carries no observation time.
- Lifecycle layer: not stored today; the consumer computes `energy_target_wh` from it.
  Requirement: an EV demand carries `soc_percent`, an observation time, and names its SOC
  source; the maximum age is configured per source (proposed field names). The flag raised on
  an over-age SOC is in RFC 0001.

Acceptance: two sources are configured with different maximum ages, and the same SOC age is
accepted on one and flagged on the other, from configuration alone. A source whose measured
update gap is 26 minutes and whose configured maximum age is above that does not flag a
healthy charge. A request that omits the observation time or the source is rejected, not
silently treated as fresh. No staleness handling forces a vehicle read unless the consumer
opted in for that source.

### R7. Usable capacity, not nameplate

The energy the planner may put into the vehicle is bounded by the usable capacity between the
current SOC and the applicable upper limit. The consumer takes the lowest of the user limit,
the vehicle's API limit and 100 %, where a limit of 0 is unset. The executor does not do this
for it (see `effectiveLimitSoc` below).

- Executor: `vehicles.<name>.capacity` (kWh, "Usable battery capacity in kWh", `Vehicle`
  schema in `openapi.state.yaml`; vehicle `Capacity()` internally); `limitSoc` (loadpoint,
  percent) and `vehicleLimitSoc` (vehicle API limit, percent); `effectiveLimitSoc` is the
  loadpoint `limitSoc` if above 0, else the per-vehicle limit setting if above 0, else 100.
  It does not look at `vehicleLimitSoc`: the source carries the comment "TODO take vehicle
  api limits into account", still in 0.321.1 (`core/loadpoint_effective.go`).
  `limitEnergy` (kWh) for vehicles without SOC.
  `limitSoc` is 0 for "no limit" and evcc sets it to 0 when the vehicle disconnects, so a 0
  has to be dropped from the minimum, not taken as the smallest limit. `vehicleSoc` is 0 as well
  after a disconnect (R6), so the gap between SOC and limit is only valid while connected.
- Planner, load route: none; the consumer clips the energy.
- Planner, battery route: `battery_nominal_energy_capacity` (Wh) and
  `battery_maximum_state_of_charge` (fraction), one entry per battery, both settable per call. A
  `soc_target` or `soc_final` above the maximum is lowered to it with a log warning.
- Lifecycle layer: `energy_target_wh` must already be clipped to
  `capacity_wh × (limit_soc − soc)`; a target above that is rejected or reduced with a
  machine-readable reason (name in RFC 0001).

Acceptance: a 77 kWh nameplate vehicle at 60 % with a user limit of 80 % yields a target of
at most 15.4 kWh before losses; a request for 20 kWh is reduced to 15.4 kWh and the result
says why. The same vehicle with `limitSoc` 0 and `vehicleLimitSoc` 90 is bounded by 90 %, not
by 0 %.

### R8. Charging losses are explicit

The energy the executor meters on the AC side is larger than the energy that ends up in the
pack. Targets expressed in SOC must be converted with a loss factor; targets expressed in
metered energy must not.

- Executor: `chargedEnergy` and `sessionEnergy` (Wh) are meter-side; `vehicleSoc` is
  pack-side.
- Planner, battery route: `battery_charge_efficiency` per battery. `battery_charge_power_max` is
  the AC power: 11000 for an 11 kW charger, not multiplied by the efficiency (measured).
- Planner, load route: no efficiency. The consumer divides by it before setting the energy.
  `overhead_power_of_deferrable_loads` (W) models a constant loss of a continuous load while it
  runs.
- Lifecycle layer: `energy_target_wh` is AC-side by definition (it becomes a deferrable
  load's energy). An EV demand carrying SOC fields states `charge_efficiency` (proposed,
  default documented) so the conversion is visible.

Acceptance: a 10 kWh SOC gap with 90 % efficiency is submitted as 11.1 kWh AC-side; the
executor's `chargedEnergy` reaching 11.1 kWh is accepted as "target met" even if the vehicle
reports 79 % rather than 80 %, and the discrepancy is logged with the efficiency used.

### R9. Moved into R21 (tiers)

Withdrawn as a separate requirement. A different target per departure (weekday commute versus
weekend trip) is a different tier target with its own optional deadline (R21). In EMHASS,
`soc_target` and `soc_target_timestep` take one entry per battery since 0.18.8, but only one
target step per battery and run.

## D. Power and current

### R10. Minimum and maximum charge power, with "off or at least p_min"

The planner must be able to say that in every slot the EV charges either zero or at least a
minimum power, and at most a maximum. The executor controls current; the bounds in watts are
derived from its current bounds, the active phase count and the site voltage.

- Executor: `minCurrent` and `maxCurrent` (A, loadpoint; defaults 6 A and 16 A in
  `core/loadpoint.go`), set via `POST /api/loadpoints/{id}/mincurrent/{A}` and
  `.../maxcurrent/{A}`, each validated against the other; `effectiveMinCurrent` and
  `effectiveMaxCurrent` fold in the vehicle's and the charger's own limits
  (`core/loadpoint_effective.go`); `phasesActive` (1, 2 or 3). There is no watt setpoint
  (coordination synthesis F14).
- Planner, load route: **covered.** `nominal_power_of_deferrable_loads` (W) and
  `minimum_power_of_deferrable_loads` (W) with `treat_deferrable_load_as_semi_cont` false give
  "zero, or between minimum and nominal".
- Planner, battery route: **open.** `battery_charge_power_max` (W) gives the maximum only.
  Batteries at `v0.21.0` have no minimum charge power, so the plan contains steps the charger
  cannot carry out: with a PV surplus below 4140 W, every step (measured). Needed is a charge
  variable that is zero or between p_min and p_max, the same idea as for the loads. This is a
  model requirement, not an executor detail. Roadmap package U6.
- Neither route knows the gap between the one-phase maximum and the three-phase minimum.
- Lifecycle layer: `nominal_power_w` and `p_min_w`; `modulating: true` for a charger that
  may run anywhere between the two. The prototype sends `p_min_w` to EMHASS only
  when its evcc optimizer endpoint is on.

Acceptance: with `effectiveMinCurrent` 5 A, `effectiveMaxCurrent` 16 A and `phasesActive` 3
at 230 V (`Voltage` in `util/grid/grid.go`, which also applies a factor of √3 instead of 3 for a
three-wire grid without neutral), the planner sees p_min about 3.45 kW (the floor on LesIT1's
charger) and p_max 11.0 kW. A plan slot between zero and p_min is never emitted; every slot is
either zero or at least p_min. Re-deriving the bounds when the executor changes the phase count
is an executor concern (RFC 0001).

### R11. Moved to RFC 0001 (phase switching)

Not a modelling requirement. See "Executor concerns moved from ev-requirements.md" in
`rfcs/0001-shared-plan-registry.md`. The corrected acceptance example (3.9 kW, not 5 kW, lies
in the gap) is kept there.

### R12. Moved to RFC 0001 (discrete current steps)

Not a modelling requirement. See the same section of RFC 0001.

### R13. Moved to RFC 0001 (interruptibility, session behaviour, wakes)

Not a modelling requirement. See the same section of RFC 0001, which also carries the
corrected statement about the vehicle wake-up timer.

## E. Degraded conditions

### R14. No telemetry

The vehicle has no API, or the API is down. The system must still charge the car sensibly and
must say that it is planning blind.

- Executor: `vehicleSoc` absent, 0 (unknown, and always so after a disconnect since 0.319.1) or
  stale per R6; `chargeRemainingEnergy` null; `limitEnergy` and `planEnergy` (kWh) are the
  executor's own SOC-free path; charger-estimated SOC may be present for some chargers.
- Planner: the load route is unaffected, it plans the energy it is given. The battery route needs
  a SOC, so a car without one is planned as a load.
- Lifecycle layer: an EV demand without SOC is registered with an explicit
  `energy_target_wh` and the result flags that the SOC is unknown (flag name in RFC 0001).
  The default when the consumer gives nothing is a documented fixed energy per session, never
  "full capacity".

Acceptance: with the vehicle API unreachable, the registration still succeeds with an energy
target, the plan is produced, the result flags the unknown SOC, and when `vehicleSoc`
reappears with a non-zero value the next cycle re-plans from it and clears the flag.

### R15. Late arrival

The vehicle arrives later than the window the consumer registered, so the remaining window is
shorter than the energy needs.

- Executor: `connected` turns true late; `planOverrun` (seconds) says by how much the
  executor's own plan would miss its target.
- Planner, load route: `start_timesteps_of_each_deferrable_load` or `def_availability` moves to
  the arrival slot. The energy is hard, so the caller has to cut it to what the window can hold
  (lifecycle layer) and the result says the request was truncated.
- Planner, battery route: the availability mask moves. With `soc_final` as the target the run
  stays feasible and the car gets what fits.
- Lifecycle layer: `window_start` updated by registering the demand again (PUT).

Acceptance: a demand for 22 kWh with a 07:00 departure, registered at 20:00 but connected at
03:00, is planned for the four remaining hours (44 kWh capacity at 11 kW is enough) and the
same demand connected at 05:30 is planned for 1.5 hours with the truncation flagged and the
shortfall stated in Wh.

### R16. Unreachable target never produces an infeasible solve

Whatever the inputs, the planner returns a usable plan for the rest of the house and a clear
statement of what the EV will miss. This is coordination synthesis N5 for the EV path and
acceptance criterion 3 of RFC 0001.

- Executor: `planOverrun` is the executor-side analogue.
- Planner, load route: the energy is a hard requirement. Too much of it for the window makes the
  whole house infeasible (measured), so the lifecycle layer shrinks the request first (R15).
- Planner, battery route: `soc_final` for the car is a **soft** target and works as a departure
  target, because the SOC is frozen after the last connected step. In a run with an unreachable
  80 % it delivered 73.1 %, what the window allowed (measured). Three limits: a miss logs nothing,
  so the caller compares the last `SOC_opt_{k}` with the target; ending above the target is
  penalised too; and a departure beyond the horizon needs a lower value from the caller, or the
  target is pulled to the horizon end.
- `soc_target` with `soc_target_timestep` is **hard** and makes the whole house infeasible when it
  cannot be met. `soc_floor` is soft but means "hold a reserve": a run that starts below the floor
  is not charged up to it (measured). Neither is a soft departure target.
- Open: a soft target at a chosen step per battery, with the shortfall in the result.
- Lifecycle layer: reductions carry a machine-readable reason and a shortfall in Wh; the
  vocabulary is in RFC 0001.

Acceptance: a target of 100 % by a departure 30 minutes away yields a plan where every other
load and the home battery are scheduled normally, the EV gets the one slot it can, and the
result states the shortfall in Wh with a machine-readable reason. `optim_status` for the run
is not `Infeasible`.

## F. Responsibilities

### R17. Split between planner, executor, lifecycle layer and the person

| Decision | Owner | Field or mechanism |
|---|---|---|
| Which slots the EV charges in, at what power | Planner | `P_deferrable{n}` (load route) or `P_batt_{k}` (battery route) per slot in `GET /api/v1/plan` |
| Translating a slot into charger behaviour | Executor | `POST /api/loadpoints/{id}/mode/{now\|off}` for on/off at the configured rate (cookbook step 3); `.../maxcurrent/{A}` for a modulating setpoint |
| A minimum SOC the vehicle must hold | Executor, on the planner's behalf | vehicle `minSoc`, `POST /api/vehicles/{name}/minsoc/{n}`; `effectiveMinSoc` is the higher of the vehicle and loadpoint value (0.315.2, LesIT1) |
| Holding the current inside charger and vehicle limits, talking to the car | Executor | `effectiveMinCurrent`, `effectiveMaxCurrent`, vehicle API |
| Registration, expiry, ownership, restart, attribution, reasons | Lifecycle layer | RFC 0001 acceptance criteria |
| Overriding the plan | The person, through the executor | any manual change of `mode`, `limitSoc`, `smartCostLimit`, `batteryBoost`, `priority`, or of evcc's own plan in the executor UI or API |

Rules that follow:

- The planner never calls the executor (#789). The lifecycle layer or the consumer's glue
  does.
- **evcc plans are inputs, never written.** `effectivePlanTime`, `effectivePlanSoc` and
  `effectivePlanId` (and `planEnergy` / `planTime` for vehicles without SOC) tell the consumer
  what the person asked evcc for; they may seed a tier (R21). The consumer does not write
  `plan/energy`, `plan/soc` or `plan/repeating`: evcc would schedule its own slots from them
  and compete with the planner. Where the executor must hold a floor, `minSoc` does that
  (line above), not a plan. (LesIT1 executes the floor with `pv` plus vehicle `minSoc` on
  0.315.2 and does not use evcc plans.)
- Executor features that plan on their own (`smartCostLimit`: fast charge below a price;
  `batteryBoost`: use the home battery to fast charge; the PV-surplus modes `pv` and `minpv`,
  see the mode table) are off for a loadpoint the planner drives, or the plan and the
  executor fight. The cookbook documents the `pv`/`minpv` variant as a deliberate trade-off
  that forfeits the deadline guarantee. From evcc 0.318 the optimizer's automatic mode
  acts on the home battery at level `battery` and also on loadpoints in `smart` (`pv` and
  `minpv` included) at level `full`; it must be `off` while the planner drives the home battery or a loadpoint
  through commands of its own.
- The executor must not control the home battery when the planner does (cookbook
  prerequisite): the battery is excluded from the executor's meters, or its meter there has no
  control capability. evcc skips such a battery (read in 0.321.1, `core/site_battery.go`).
- **The planner may empty the house battery into the car.** Nothing in EMHASS forbids it. In the
  measured evening scenario 6.2 kWh went from the house battery to the car, in both routes. What
  works today is one runtime key: `battery_discharge_availability` for the house battery, set per
  step to the share that covers the forecast house load. By construction that leaves nothing for
  the car in the plan, and in the measured runs the battery still supplied the house. The formula
  and its price are in the [audit](../audits/2026-12-22-ev-model-choice.md#workarounds). It rests
  on the load forecast and cuts off other planned loads as well. A rule for exactly this case is roadmap package U5.
- Detecting that the person overrode a planned slot is an executor and lifecycle concern, in
  RFC 0001.

Acceptance: with a loadpoint the planner drives, no plan endpoint of the executor is written by
the glue (a request log shows none); a floor SOC reaches the executor only through `minsoc`.

### R18. Feedback of charged energy

Remaining energy for the next cycle must come from what was actually delivered, not only from
what was planned. This matters more with the shared cap (R22): an evcc circuit or a phase
limit can trim the EV's current below the plan without anyone deciding to.

- Executor: `chargedEnergy` and `sessionEnergy` (Wh, session), `chargePower` (W, live),
  `chargeRemainingEnergy` (Wh, executor's estimate against its own plan), `vehicleSoc`.
- Planner, load route: `def_current_power` (W) pins slot 0 to the live power for a continuous
  load (cookbook step 5). The value has to be at least `minimum_power_of_deferrable_loads`: 3000 W
  against a minimum of 4140 W made the run infeasible (measured), so a consumer sends 0 for a car
  that is ramping or tapering below the minimum. A semi-continuous load is not pinned: a positive
  value forces it on at slot 0, at nominal power or at the average of its last partial step.
  Single-constant, sequence and thermal loads are excluded; use `def_current_state` for those.
  `def_current_state` and `def_current_on_timesteps` carry the on/off state and elapsed on time.
- Planner, battery route: the measured SOC goes into the next run as `soc_init`. There is no pin
  to the live charge power.
- Lifecycle layer: accrues from the adopted plan (plan-slot overlap scaled by power ratio), but
  only for standing demands. A one-off demand, such as a car, does not count what it received:
  the consumer has to register the demand again (PUT) with the remaining energy, or the full
  amount is asked for again (RFC 0001, known limitations). A plain refresh only extends the
  expiry. Requirement: a measured value takes precedence when present, and
  the demand accepts a measured delivered energy (proposed). `current_power_w` exists and is set
  by registering or PUT.

Acceptance: a plan expecting 5.5 kWh in a slot during which the executor delivered 4.8 kWh
(a circuit trimmed the current, or the car tapered) leaves 0.7 kWh more remaining at the next
cycle than the plan alone would say; a session reset (`connected` false then true) resets the
delivered counter and the lifecycle layer does not credit the old session's energy to the new
demand.

## G. Time and units

### R19. Time zone and daylight-saving rules

All three parties agree on instants, not wall-clock strings, and the consumer owns the
conversion from "07:00 tomorrow" to an instant.

- Executor: `planTime` and `effectivePlanTime` are RFC 3339 with offset. A repeating plan is a
  wall-clock time in the time zone of the evcc instance. Its own `tz` field is ignored and no
  longer returned since 0.321.0. The state key `timezone` holds the zone as an IANA name; in
  Docker without `TZ` it is Europe/Berlin (release notes). A consumer that turns `time` into an
  instant uses that zone, or reads `effectivePlanTime` instead.
- Planner: `time_zone` is a configuration parameter; the cookbook warns that
  `delta_forecast_daily` uses local calendar-day semantics and that the deadline arithmetic
  done in a Home Assistant template is separate from it. Slot indices are relative to the
  first step of the current run.
- Lifecycle layer: every datetime must be timezone-aware (naive datetimes are rejected),
  stored as UTC, and the step grid is aligned to the planner's own rounding of the first
  step; the deployment's UTC offset must be a multiple of the step (30 min steps fit every
  whole- and half-hour zone).

Acceptance: a repeating departure of 07:00 Monday to Friday is planned to the same local
07:00 on the Sunday-to-Monday night of a DST change (a 23- or 25-hour day), and the deadline
slot index the lifecycle layer computes equals the slot the planner labels with that local
07:00 in `GET /api/v1/plan`. A naive datetime in a registration is rejected with a 4xx.

### R20. Units

Conversions happen once, at the lifecycle layer, and are documented in the response.

| Quantity | evcc | EMHASS | Lifecycle layer |
|---|---|---|---|
| Energy | kWh (`planEnergy`, `limitEnergy`, `vehicles.<name>.capacity`); **Wh** (`chargedEnergy`, `sessionEnergy`, `chargeRemainingEnergy`) | Wh (`battery_nominal_energy_capacity`, `battery_discharge_energy_max`); hours × W for deferrables (`operating_hours_of_each_deferrable_load`) | Wh (`energy_target_wh`) |
| Power | W (`chargePower`) | W (`nominal_power_of_deferrable_loads`, `minimum_power_of_deferrable_loads`, `battery_charge_power_max`, `def_current_power`, `maximum_power_from_grid`); fraction of the maximum (`battery_availability`, `def_availability`) | W (`nominal_power_w`, `p_min_w`, `current_power_w`, setpoints) |
| Current | A, per phase (`minCurrent`, `maxCurrent`, `chargeCurrents`) | none | none (derived from W at the active phase count and the site `Voltage`) |
| State of charge | percent; `vehicleSoc` is a float (number in `openapi.state.yaml`), `limitSoc` and plan `soc` are integer percent; 0 means unknown (`vehicleSoc`) or unset (`limitSoc`) | fraction 0 to 1 (`soc_init`, `soc_final`, `soc_target`, `soc_floor`, `battery_minimum_state_of_charge`, `battery_maximum_state_of_charge`) | percent in proposed fields; converted to fraction when passed on |
| Time | RFC 3339 with offset; seconds for durations (`planOverrun`, `chargeDuration`) | slot indices relative to the run start; `optimization_time_step` in minutes | ISO datetimes with offset, UTC internally |
| Phases | 0/1/3 configured, 1/2/3 active | none | 1 or 3 (proposed) |

Acceptance: a registration of 11 kWh for an 11 kW charger produces
`operating_hours_of_each_deferrable_load` of 1.0 h (or 2 timesteps of 30 min for a
semi-continuous load); a `soc_init` of 0.6 is sent for a `vehicleSoc` of 60, and 0.604 for a
`vehicleSoc` of 60.4 (EMHASS refuses 60.4 itself, because it is not a fraction); the response
echoes the derived values so a reviewer can check the arithmetic without reading code.

## H. Added in the 2026-11-04 revision

### R21. Tiers: a target, an optional deadline and a grid rule each

A single per-departure target with one grid rule cannot say "the grid may fill the car up to
X %, solar fills it beyond". The planner must be able to take several tiers for one vehicle,
each with:

1. **a target**: an SOC (fraction) or an energy, soft (R16);
2. **an optional deadline**: an instant by which the target should be met, or none;
3. **a grid eligibility**: whether energy for this tier may come from the grid, and where the
   limit lies (Q9; on one installation the limit reads the SOC the plan reaches, not the SOC
   at solve time).

**"Open-ended, no departure" is a first-class tier**, not an absence of R3. Its target is an
upper bound ("up to this much if it is cheap or free"), not an amount that must be delivered.

Example from LesIT1's installation (one installation, EMHASS v0.18.6, evcc 0.315.2): the car
is planned as two deferrables. A **floor** (top up to a minimum SOC by early morning; the only
EV energy allowed to come from the night grid) and an **opportunistic solar top-up with no
deadline at all**. In tier terms: tier 1 = target at the floor SOC, deadline early morning,
grid allowed; tier 2 = target at the desired SOC, no deadline, grid not allowed.

- Executor: evcc has no tier concept and no per-tier grid rule. The floor maps to vehicle
  `minSoc` (`POST /api/vehicles/{name}/minsoc/{n}`, `effectiveMinSoc`); a ceiling to
  `limitSoc` (0 is unset, R7). `effectivePlanTime`, `effectivePlanSoc` and `effectivePlanId`
  are read as inputs that can seed a tier's target and deadline; they are not written (R17).
  Repeating plans (`RepeatingPlan{weekdays 0 to 6, time "HH:MM", soc, active}`) carry a
  different target per weekday, which is how a weekday commute and a weekend trip differ; this
  is read-only input here.
- Why a grid rule per tier has to be expressible: evcc's own optimizer (`evcc-io/optimizer`,
  schema `BatteryConfig` in `openapi.yaml`, field `charge_from_grid`) knows the grid rule only as
  a boolean per battery: "can be charged from the grid, subject to the optimization" or "cannot be
  charged while power is drawn from the grid". A boolean per device cannot express "grid below X %,
  solar above". Vehicles use the same schema, and evcc 0.321.1 always sends true for them.
- Planner, load route: tier 1 is a windowed deferrable load with an exact energy; tier 2 has no
  representation. A deferrable takes an exact energy and a window. The nearest thing to an
  optional load is `deferrable_load_max_cost`: the load runs in full or not at all, so it still
  cannot say "any amount up to X". A deadline past the horizon is clamped to the horizon end by
  the lifecycle layer, so an open-ended top-up registered as a demand means "all of this energy by
  the end of the horizon", the opposite of the intent. flexd cannot express tier 2 today (stated
  in #1, reply of 2026-11-03).
- Planner, battery route, **partly covered**:
  - floor with a deadline: `soc_target` with `soc_target_timestep` (hard), or `soc_final` (soft,
    last connected step);
  - ceiling: `battery_maximum_state_of_charge`;
  - surplus without a deadline: `soc_final` at the current SOC plus a
    `battery_soc_final_reward_factor` above 0. In the PV scenario it took 13.5 kWh of surplus and
    named no amount (measured). It is a price signal, not a "PV only" rule: with a high last
    price in the horizon, charging from a cheap grid pays as well. The factor applies to every battery in the house, and all ten
    charging steps were below 6 A (R10).
- **Open:** the grid rule. `set_nocharge_from_grid` is one switch for all batteries together, not
  per battery, per step or per tier. The EMHASS power balance does not attribute energy to
  sources, so how "grid allowed" is formulated is a design question for the core; this document
  only fixes that it must be expressible.
- Lifecycle layer: a demand without a deadline is representable (today it is not); an
  `open_ended` flag on `Demand` was considered and rejected because the aggregator could not
  honour it.

Acceptance: with the two-tier example, a plan for a night with a cheap price window contains
grid-sourced EV energy only up to the floor tier's target; the second tier's energy appears
only where the solar surplus covers it, whatever the price; the plan has no equality on the
tier-2 target, and a tier-2 target that cannot be met is a shortfall, not an infeasible solve.
A tier with no deadline never forces energy into the last slot of the horizon. Moving tier 1's
deadline earlier by two hours re-plans within one cycle without a re-registration.

### R22. One shared site import cap

The EV and the house battery draw on the same grid connection. A car and a battery grid
charging together can push the import past the main switch rating (seen on LesIT1's
installation, one installation).

- Planner: `maximum_power_from_grid` is a plant parameter (W) that accepts a scalar or
  a per-step list (`_prepare_power_limit_array`, `src/emhass/optimization.py`; a list of the
  wrong length draws a warning). It limits the grid import of the whole plan, so loads and
  batteries share it by construction, in both routes. A time-varying limit (a demand-charge
  window, a utility limit) works for the EV too.
- Planner, limits below the main meter: `deferrable_load_groups` gives named members a common
  `max_power` (W, a number or a per-step list at runtime), with `deferrable0` and `battery0` style
  names. At least one member has to be a deferrable load, and a battery member needs one
  AC-coupled inverter. The limit is hard. A charger circuit fits this.
- Second line: per-phase limits. EMHASS has none (upstream #622, "Support for three-phase
  maximum_power_from_grid", is closed; I did not trace why). A group approximates one phase: its
  `weights` count a three-phase load as a third of its power. evcc circuits limit current per
  phase or per group, below the plan if need be. A circuit can trim a charge
  below the planned power, so the delivered energy has to feed back into the next solve (R18).
- Lifecycle layer (proposed): reads the plan's grid import and flags a plan whose sum exceeds
  the cap; this is a check, not a second solver.

Acceptance: with `maximum_power_from_grid` of 11 kW for one step, a house battery grid-charging
at 5 kW and a 11 kW EV never appear together in that step above 11 kW of import (the sum of
`P_grid_pos` stays at or below the cap, whatever the individual limits). When an evcc circuit
trims the EV to 6 kW during the step, the missing energy appears in the next cycle's remaining
energy.

## Mapping summary

Who does what today. The first table is EMHASS, the second is evcc and the lifecycle layer.
R3, R9 (now R21) and R11 to R13 (now RFC 0001) are left out where they add nothing.

### What EMHASS `v0.21.0` can do, and the payload for it

In the examples the lists of the load route hold the car only, and the lists of the battery route
hold the house battery first and the car second. Masks are shortened. "Run" says whether the
payload was solved on 0.21.0 and the plan checked, in
[`audits/ev-model/run.py`](../audits/ev-model/run.py) or
[`audits/ev-model/claims.py`](../audits/ev-model/claims.py).

| Requirement | Load route | Battery route | Run | Open in EMHASS |
|---|---|---|---|---|
| R1 charge-only | nothing to send | `battery_discharge_availability: [null, 0]` or `battery_discharge_power_max: [5000, 0]` | yes | discharging is on by default for a battery |
| R2 arrival | `start_timesteps_of_each_deferrable_load: [s]` or `def_availability: [[0, 0, 1, ...]]` | `battery_availability: [null, [0, 0, 1, ...]]` | yes | |
| R3, R21 target by a departure | `operating_hours_of_each_deferrable_load: [Wh AC / nominal W]`, `end_timesteps_of_each_deferrable_load: [d]` (hard) | mask 0 from step d on, plus `soc_final: [0.5, 0.8]` (soft) or `soc_target: [null, 0.8]` (hard) | yes | soft target at a chosen step |
| R4 several windows | `def_availability: [[1, 1, 0, 0, 1, ...]]`, one energy for all windows | same pattern in `battery_availability` | yes | SOC of the second window (R5) |
| R5 energy while away | none | none, the SOC is frozen | no | trip energy or SOC on return |
| R6 current SOC | none, the caller converts it to energy | `soc_init: [0.5, 0.4]` | yes | not a core matter: age and source |
| R7 usable capacity | none, the caller cuts the energy | `battery_nominal_energy_capacity: [10000, 60000]`, `battery_maximum_state_of_charge: [1.0, 0.8]` | yes | |
| R8 losses | none, the caller divides by the efficiency; `overhead_power_of_deferrable_loads: [200]` for a constant loss | `battery_charge_efficiency: [0.95, 0.9]` | yes | proportional loss of a load |
| R9 target per departure | one load per departure | one target step per battery and run | load route | several targets per battery |
| R10 off or at least p_min | `nominal_power_of_deferrable_loads: [11040]`, `minimum_power_of_deferrable_loads: [4140]`, `treat_deferrable_load_as_semi_cont: [false]` | `battery_charge_power_max: [5000, 11040]`, maximum only | yes | **minimum charge power of a battery**; the 1p/3p gap |
| R14 no SOC | an assumed energy, as in R3 | not usable without a SOC | no | |
| R15 late arrival | window as in R2, and the caller cuts the hours to it | mask as in R2, `soc_final` stays feasible | yes | shortfall in the result |
| R16 never infeasible | only if the caller cuts the hours first | with `soc_final`; `soc_target` can be infeasible | yes | reported shortfall |
| R17 result | `P_deferrable{n}` | `P_batt_{k}`, `SOC_opt_{k}` | yes | house battery feeding the car (workaround in R17) |
| R18 feedback | `def_current_power: [W]`, 0 or at least the minimum power | measured `soc_init` | yes | pin to the live power of a battery |
| R19, R20 time and units | slot indices, W, hours | slot indices, W, Wh, fraction | yes | |
| R21 surplus without a deadline | none | `soc_final` at the current SOC, `battery_soc_final_reward_factor: 0.6` (all batteries) | yes | **grid rule per tier or battery**: `set_nocharge_from_grid` is one switch |
| R22 shared import cap | `maximum_power_from_grid: 17000`, or a list per step; `deferrable_load_groups: [{"names": ["deferrable0"], "max_power": 11000}]` for a circuit | the same grid limit; a group needs a deferrable load as a member | yes | per-phase limits |

### What evcc and the lifecycle layer do

The evcc columns were read on 0.321.1 (rows marked `0.315` also on that release by LesIT1).
"flexd today" is the prototype in `prototypes/flexd/` as it is on `main`, not what the
requirement asks for. The last column is what is missing there.

| Requirement | evcc supplies | evcc carries out | flexd today | Missing in flexd |
|---|---|---|---|---|
| R1 charge-only | no loadpoint discharge API | charges only | load route, so by construction | |
| R2 arrival | `connected`, `connectedDuration` | | `window_start` | |
| R3, R21 target by a departure | `effectivePlanTime`, `effectivePlanSoc` (read only) | holds `minSoc` as a floor and `limitSoc` as a ceiling by itself (0.315) | one `energy_target_wh` and one required `deadline` per demand | SOC target; a demand without a deadline |
| R4 several windows | repeating plans (departures only) | | one window per demand | several windows |
| R5 energy while away | `vehicleSoc` on return, `vehicleRange` | | none, the consumer estimates | |
| R6 SOC with age and source | `vehicleSoc` (0 after a disconnect), no timestamp (Q1) | polls the vehicle by its own rules | none, no SOC field | `soc_percent`, observation time, source, age limit per source (proposed) |
| R7 usable capacity | `vehicles.<name>.capacity`, `limitSoc`, `vehicleLimitSoc`, `effectiveLimitSoc`, `limitEnergy` (0.315) | stops at `effectiveLimitSoc` | none, takes the energy as given | cut to the usable capacity, with a reason |
| R8 losses | `chargedEnergy` (Wh, at the meter) | | the energy is AC by definition | `charge_efficiency` (proposed) |
| R10 power limits | `effectiveMinCurrent`, `effectiveMaxCurrent`, `phasesActive` | sets current and phases inside its limits | `nominal_power_w`, `modulating` | `p_min_w` reaches EMHASS only with the evcc optimizer endpoint on |
| R14 no SOC | `vehicleSoc` 0, `limitEnergy`, `planEnergy` | | works, energy only | flag for the unknown SOC |
| R15 late arrival | `connected`, `planOverrun` | | cuts the energy to the window, flag `truncated` | shortfall in Wh |
| R16 never infeasible | `planOverrun` | | same cut; `unschedulable` for a closed window | grid limits are not considered |
| R17 responsibilities | modes and limits set by the person | `mode/{now\|off}`, `maxcurrent`, sent by the consumer's glue | publishes a setpoint per demand, commands nothing | override detection |
| R18 feedback | `chargedEnergy`, `sessionEnergy` (Wh), `chargePower` | | `current_power_w` becomes `def_current_power` | delivered energy of a one-off demand |
| R19, R20 time and units | RFC 3339; repeating plans in the instance's `timezone`; kWh, Wh, W, A, percent | | datetimes with offset, UTC inside; Wh and W | |
| R21 grid rule | none per tier | | none | tiers, grid rule |
| R22 shared import cap | circuits, per-phase limits | trims the current below the plan | passes `maximum_power_from_grid` through when the user supplies it | check of the planned import |

## Open questions

Items I could not verify in the sources listed at the top. None is assumed true anywhere
above. Answers marked "answered by one installation" come from LesIT1's comments of 2026-10-19
and 2026-11-04 in #1, from a single installation on evcc 0.315.2; they say how that installation
behaves, not what evcc does in general, and I did not re-verify them.

- **Q1. SOC observation time.** evcc keeps `socUpdated` in `core/loadpoint.go` but I found no
  state key or REST field that publishes it, on 0.321.1 either. *Answered by one installation
  (evcc 0.315.2):* there is no SOC timestamp on 0.315.2. Whether the websocket or MQTT publication
  carries a timestamp per value, or whether the executor's Home Assistant integration adds
  one, is still not verified. R6 now says why a read-time stamp is not a freshness signal.
- **Q2. Vehicle capacity in the state API. Closed.** `vehicles.<name>.capacity` ("Usable
  battery capacity in kWh") is in the `Vehicle` schema of `openapi.state.yaml`, on 0.315.2
  (LesIT1) and on 0.321.1 (me). The `capacity` fields I had found earlier belong to
  battery schemas.
- **Q3. Semantics of `smart` mode.** `api.ChargeModeString` on 0.321.1 accepts `off`, `now`,
  `smart`, `minpv` and `pv`, and `SetMode` normalises `pv`/`minpv` to `smart` with an
  always-charge flag. I did not trace what `smart` does when a loadpoint plan and a
  smart-cost limit are both set, so R17 lists all PV-oriented modes as "off when the planner
  drives". *Answered by one installation (evcc 0.315.2):* there is no `smart`; the
  installation uses `pv` plus vehicle `minSoc` for the floor and `now` for manual charging.
  That answers what is in use on 0.315.2, not what `smart` does on 0.321.1.
- **Q4. Per-phase current limit versus total.** `maxCurrent` is documented per phase. Whether
  a 1p/3p charger's current limit applies before or after the executor's phase decision, and
  how `phasesActive` of 2 arises, is not verified beyond the key comment. *One installation:*
  cannot say, the charger is fixed three-phase. Still open; it belongs to the executor
  concerns now in RFC 0001.
- **Q5. Names of the EV fields. Closed.** The shipped names are `battery_availability`,
  `battery_discharge_availability`, `battery_discharge_energy_max`, and `soc_target` /
  `soc_target_timestep` with one entry per battery. `soc_on_return` was never built (R5). The
  **soft target with a penalty** was my proposal, not LesIT1's from #610; the shipped per-battery
  `soc_target` is hard, and the soft form is `soc_final` (R16).
- **Q6. `def_current_power` versus the window. Closed, measured on 0.21.0.** A positive value
  wins over the window: the load runs in step 0 at that power even when its window starts later,
  and even when its requested hours are 0. `def_availability` 0 in step 0 wins over the value;
  EMHASS drops the pin and logs a warning. It affects step 0 only. So a car that must stop needs
  `def_current_power` 0 or `def_availability` 0, not just a closed window.
- **Q7. Energy-plan execution in `now` mode.** Whether the executor honours `planEnergy` and
  `planTime` while the loadpoint is in `now` mode, or only in `smart`, is not traced. It
  matters less since R17 stopped writing plans, but it still decides what a plan the person
  sets in evcc does while the planner drives `now`/`off`. *One installation:* does not use
  evcc plans, so no answer. Still open.
- **Q8. Executor-side feedback transport.** The cookbook reads executor state through the
  Home Assistant integration's sensors with placeholder names. Which of `chargedEnergy`,
  `sessionEnergy` and `vehicleSoc` that integration exposes, and under which entity ids, is
  outside the sources read; R18 names the executor's own keys instead. *Answered by one
  installation:* it reads evcc's REST `/api/state` directly, not the Home Assistant
  integration. That fixes the transport for that installation only.
- **Q9. Grid eligibility: a rule on the SOC at solve time, or on the SOC the plan reaches?**
  R21 needs a definition of "grid allowed only below X %". Either the rule reads the SOC at
  solve time (grid energy is allowed while the car starts the night below X %), or it reads
  the SOC the plan reaches (the plan may take grid energy up to X % and solar beyond it
  within one night). They give different constraints. Asked of LesIT1 in #1 on 2026-11-03.
  *Answered by one installation (evcc 0.315.2, comment of 2026-11-04):* the second reading.
  Grid energy is allowed up to X % on the SOC the plan reaches. The floor tier's energy is
  measured per cycle from the gap between the vehicle SOC at solve time and X, so it shrinks
  towards zero while the car charges; the house battery is drawn on first and the grid covers
  only the remainder by the deadline. X goes to evcc as vehicle `minSoc`, so grid charging
  stops at the live SOC X. Everything above X is the solar tier, in `pv` mode, with no grid.
  That is one installation's definition; R21 item 3 points to it and the document does not
  claim it for evcc in general.
