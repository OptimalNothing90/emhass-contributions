# RFC 0001: Shared-plan coordination via an external registry sidecar (stateless EMHASS)

**Status:** Draft (Issue-filed)
**Discussion:** https://github.com/davidusb-geek/emhass/discussions/931
**Upstream context:** #824 (EV use-cases follow-up to #789); #1157 / #1158 (federated backend, dry run; both shipped); #610 / #1150 (multi-battery phases 1 to 3); #1493 (built-in scheduler, open)
**Verification basis:** `audits/2026-05-31-emhass-evcc-coordination-synthesis.md` (facts F1–F16, build menu N1–N7); `audits/2026-12-22-ev-gap-v0210.md`; `prototypes/flexd/`, tested against EMHASS `v0.21.0`
**Companion document:** `docs/ev-requirements.md` (EV charging requirements from the evcc side)
**Author:** OptimalNothing90
**Date:** 2026-06-02 · **Revised:** 2026-06-16, 2026-10-17, 2026-11-04, 2026-12-25

## Changelog

- **2026-12-25.** Brought up to EMHASS `v0.21.0`. The dry run (0.18.7, as a URL of its own) and
  the federated backend with its participant API (0.19.0) have shipped, so the what-if question
  is unblocked. "One caller per EMHASS instance" is now a rule with its own section, including
  the built-in scheduler upstream plans in #1493. New section on household appliances: the
  sidecar advises, the household starts the machine. The EV mapping follows the measured choice of
  model. New: evcc's optimizer interface as a source of EV demands, with the verdict of the spike, and the limitations
  that work on the prototype showed.
- **2026-11-04.** New section "Executor concerns moved from ev-requirements.md": phase
  switching, current steps, interruptibility and wakes, override detection, and the transport
  and reason vocabulary left `docs/ev-requirements.md`, which is now the modelling contract
  (emhass-contributions#1). Bullets only, carried over, with two corrections (3.9 kW phase-gap
  example, the evcc wake-up timer).
- **2026-10-17.** (The dry run is described here as a runtime flag, as it was proposed then. It
  shipped as `POST /api/v1/dry-run/<action>`.) flexd is positioned as the demand-lifecycle layer in front of a stateless
  core, with explicit acceptance criteria (new section "What the sidecar is accountable for").
  The relation to the federated backend RFC (#1157) and to the `dry_run` runtime flag from
  draft PR #1158 is stated: `dry_run` is the core primitive the sidecar needs for context and
  what-if queries, the sidecar does not compete with a solver-side coordinator, and it shrinks
  to adapters and conformance tests if the core ever absorbs lifecycle. The "await the POST,
  then the GET belongs to my POST" assumption is replaced by request-bound results, with the
  current `generated_at` guard named as the interim. The sentence declaring N2 independent of
  multi-battery is reconciled with multi-battery phase 2; the EV requirements move to
  `docs/ev-requirements.md`. N1 is marked shipped (`GET /api/v1/plan`, upstream #995, in
  v0.18.x). Every reduction of a request now has to carry a machine-readable reason.
- **2026-06-16.** In-core registry replaced by an external sidecar after LesIT1's steer in
  #931. See the revision note below; the original text is kept in the appendix.
- **2026-06-02.** First version, in-core stateful registry. Filed as discussion #931.

## Revision note (2026-06-16): in-core registry → external sidecar

The first version of this RFC (preserved at the end of this document, collapsed) proposed
making EMHASS itself stateful, with a persistent registry living inside the core. In the
#931 discussion, LesIT1, who runs a multi-deferrable production setup, argued that the state
and its lifecycle belong outside EMHASS in a thin sidecar, leaving the core stateless and
recommend-only. That avoids the concurrency, atomic-write, and lifecycle-bug surface the
project has deliberately stayed away from, and it lines up with the #789 guard. This revision
adopts that. The registry moves out of EMHASS. The only thing EMHASS-core needs is a
machine-readable plan output, which is build item **N1** in the coordination synthesis.
Everything else (registration, persistence, lifecycle, recurrence) lives in the sidecar.

## Motivation

In a home with several flexible loads, they all compete for one scarce resource: PV surplus
and grid import/export headroom. Today each load is optimized on its own. evcc plans EV
charging by itself; a heat pump or hot-water tank runs on its own local surplus trigger;
EMHASS optimizes the home battery and its statically-configured deferrable loads. Nobody
allocates the scarce capacity across all of them. The result is first-come-first-serve
contention: a surplus appears, several loads jump on it independently, their combined draw
exceeds the surplus or a grid limit, loads trip or back off, and the system oscillates. It
happens even in summer, where surplus is finite at any given instant, and it gets worse in
the shoulder seasons.

EMHASS already solves the whole-house MILP that arbitrates this, and it already co-optimizes
competing deferrable loads inside a single call. Two things were missing in June 2026, and
neither is the solve itself:

1. **No persistent shared state across cycles.** EMHASS is stateless, one request at a time.
   There is no persistent notion of "the flexible loads currently in play". A multi-source
   setup (evcc, a heat pump, HA automations, later LLM agents) has no shared plan to
   contribute to. Each source rebuilds and resubmits the whole problem every MPC cycle.
2. **No machine-readable plan output.** `/action/*` returned a plain-text acknowledgement; the
   schedule was published to Home Assistant or written to `opt_res_latest.csv` (synthesis
   F11). Nothing handed a caller the structured plan back. This gap closed with
   `GET /api/v1/plan` (upstream #995, since 0.17.9).

There are two ways to add the shared state. The original version of this RFC put it inside
EMHASS. The problem, raised by LesIT1 in #931 and consistent with #789, is that an in-core
registry makes EMHASS stateful: concurrency, atomic writes, file corruption, and demand
lifecycle all become core concerns the project has chosen to avoid. The alternative keeps
EMHASS stateless and puts the state in a **sidecar**: a small separate service that owns the
registry and renders the active demands down into an ordinary stateless optim call. The
solver never knows the registry exists. This RFC takes the sidecar route. The sidecar exists
as a prototype under `prototypes/flexd/` in this repository ("flexd" is a working name).

## Architecture

```
  consumer events                      sidecar (external, our layer)            EMHASS (stateless core)
  (EV plugged in,        register /    ┌───────────────────────────┐
   washer started,  ───  refresh / ──▶ │  registry: active demands  │
   pool season)          withdraw      │  + lifecycle (expires_at)  │
                                       │  + recurrence rules        │
                                       └───────────┬───────────────┘
                                                   │ each MPC cycle:
                                                   │ aggregate → deferrable payload
                                                   ▼
                                       POST /action/naive-mpc-optim (runtimeparams)  ──▶  MILP solve
                                                   ▲                                       │
                                       GET /api/v1/plan  (structured plan, N1) ◀───────────┘
                                                   │
                                       sidecar holds the plan; consumer reads it and actuates
```

Placement against the #789 guard (synthesis F16): the registry and any actuation are glue,
outside EMHASS core. EMHASS stays the MILP optimizer and nothing more. The sidecar submits
demands through the **existing** `/action/*` runtime-params path, the same mechanism a
multi-deferrable operator already uses by hand today, so no new inbound API is added to
EMHASS. The one core addition was the plan output (N1) so the sidecar can read the result
back without scraping a CSV.

## What the sidecar is accountable for (2026-10-17)

The sidecar is the **demand-lifecycle layer** in front of a stateless core. It is not a second
optimizer and not a coordinator between solvers. Its job is everything that happens to a
demand between the moment a consumer raises it and the moment the consumer reads a setpoint
back: registration, ownership, expiry, persistence across restarts, mapping onto the core's
runtime parameters, attribution of the result back to the demand, and an honest account of
what the mapping had to change. The core keeps solving; the sidecar keeps the books.

The division of labour in one table:

| Concern | Sidecar | EMHASS core |
|---|---|---|
| Who wants what, by when, at which power | owns (registry) | receives per call as runtime params |
| Lifecycle: expiry, refresh, withdrawal, restart | owns | none (stateless by design) |
| Ownership: a source cannot overwrite another's demand | owns | none |
| Mapping a demand to `number_of_deferrable_loads` and friends | owns | validates the payload |
| Solving the whole-house problem | never | owns |
| Reading the plan back and attributing slots to demands | owns | serves `GET /api/v1/plan` |
| Telling the consumer what got reduced and why | owns | reports `optim_status` per run |
| Actuation | never | never |

### Acceptance criteria

These are the criteria a sidecar implementation has to meet before it is trusted with a real
household. They were sharpened by LesIT1's adversarial review of the prototype
(OptimalNothing90/emhass-contributions#1) and by the two fix batches that followed; the
criteria are stated here so the design, not the prototype, is what gets held to them.

1. **Withdrawn reads OFF within one poll on every transport.** When a consumer withdraws a
   demand, or the demand expires, the next read of that demand's setpoint on every transport
   the sidecar offers (REST, plain-value HTTP, retained MQTT) says OFF / 0 W, before the next
   solve, not after it. A consumer never has to wait a cycle to learn that its demand is gone.
2. **A restart loses no demand and no adopted plan.** After a process restart, every demand
   that was active and unexpired is active again with the same expiry, and the last adopted
   plan is served as it was, marked stale by age rather than forgotten. A structurally valid
   registry file with one corrupt entry keeps every valid entry and logs the bad one.
3. **Remaining energy never produces an infeasible semi-continuous solve.** A device that runs
   at nominal power or not at all is asked for whole timesteps (rounded up, capped at its
   window); a device that modulates is asked for fractional hours. In neither case does the
   sidecar hand the core an energy target that cannot be met inside the window at the
   declared power, and a demand whose window has closed is passed as inactive rather than
   pinned on with zero hours.
4. **Plan attribution survives a plan switch.** Elapsed energy for a standing or long-running
   demand is credited from the plan that was actually in force at each instant, including the
   seconds between a new plan's adoption and the cycle boundary. Switching plans mid-cycle
   neither double-counts nor drops energy.
5. **Every reduction carries a machine-readable reason.** When the mapping changes what a
   consumer asked for, the per-demand view says so with a stable, enumerable field, not a log
   line. The current vocabulary is `truncated` (energy does not fit the window at the declared
   power), `clamped` (deadline beyond the horizon), rounded to whole slots (`timesteps` versus
   the requested hours), and `unschedulable` (window closed or degenerate). This is the
   sidecar-side counterpart of the explainability request in upstream #1185: a consumer, human
   or agent, must be able to answer "why did I get less than I asked for" from the response
   alone.
6. **Ownership is enforced, not assumed.** A `source` can refresh or withdraw only the demands
   it registered. A register with an id another source already owns is rejected.
7. **Bad input is rejected at the door.** Non-finite numbers, absurd magnitudes, naive
   datetimes and malformed ids never reach the registry file, on any transport, because one
   bad entry would otherwise poison every solve until its expiry.

The companion document `docs/ev-requirements.md` applies the same discipline to one demand
type, the EV, and lists the acceptance scenarios an EV demand has to pass. Since 2026-11-04
that document is the modelling contract only; the executor concerns it used to carry are in
the next section.

## Executor concerns moved from ev-requirements.md (2026-11-04)

Moved out of `docs/ev-requirements.md` after LesIT1's review in
[emhass-contributions#1](https://github.com/OptimalNothing90/emhass-contributions/issues/1)
(optimiser needs a small slice; the rest is executor and lifecycle work). Stichpunkte, carried
over from the earlier text; the old R-numbers stay in `ev-requirements.md` as stubs so reports
that cite them still resolve. evcc facts were checked on master at `daacfa7` unless marked.

- **R11, phase switching is a step in power, not a continuum.**
  - A 1p/3p charger has a gap between the single-phase maximum and the three-phase minimum.
    The planner plans on a fixed phase count or knows about the gap.
  - evcc: `phasesConfigured` (0 = automatic, 1, 3; `POST /api/loadpoints/{id}/phases/{n}`;
    automatic needs a charger implementing `api.PhaseSwitcher`, value capped by the physically
    connected phases); `chargerPhases1p3p`; `phasesActive`.
  - Planner (`v0.21.0`): no notion of phases, the EV is one power range, as a load or as a battery.
  - Sidecar: fixed phase count per demand (`phases` 1 or 3, proposed), `phasesConfigured` set
    before the first slot, or `phases_auto` and accept that the executor may land in the gap.
    Reason `phase_gap` (proposed) with which phase count was realised.
  - Acceptance example, corrected (LesIT1, #1): 5 kW is not in the gap (three phases at about
    7.2 A give 5 kW). The gap runs from 3.68 kW (16 A, one phase) to 4.14 kW (6 A, three
    phases), so a plan asking for 3.9 kW on a 1p/3p charger is realised as 3.7 kW on one phase
    or 4.1 kW on three, and the result records which. A demand registered with `phases: 3`
    never causes a switch to one phase while it is active.
  - Re-deriving the power bounds when `phasesActive` changes (3 phases at 6 to 16 A: 4.1 to
    11.0 kW; one phase: 1.4 to 3.7 kW) belongs here; the planner side of p_min and p_max is
    R10 in `ev-requirements.md`.
- **R12, discrete current steps.**
  - Most chargers take whole amperes: `api.CurrentController.MaxCurrent(int64)`;
    `api.ChargerEx.MaxCurrentMillis(float64)` for milliampere precision; `chargeCurrents` and
    `offeredCurrent` report what was applied. The executor validates min ≤ max only, not a
    step size.
  - Sidecar: for a `modulating` EV demand round the setpoint down to the nearest integer
    current at the active phase count before publishing, expose `setpoint_w` as published
    versus `plan_w` as solved (both proposed).
  - Acceptance: a planned 5.0 kW slot on three phases becomes 7 A (4.8 kW), the result shows
    both, and the shortfall is added to the remaining energy for the next cycle.
- **R13, interruptibility, session behaviour, wakes.**
  - Corrected statement (LesIT1, #1; master `12ce81c`): evcc has a vehicle wake-up timer
    (`core/timer.go`, `wakeupTimeout` 30 s, `wakeupAttempts` 6). evcc#28652 (closed
    2026-07-02) is narrower than "the executor does not auto-wake": a vehicle-API-only charger
    whose status returns `ErrAsleep` never triggered the wakeup.
  - evcc: `enabled`, `charging`; `enableDelay` and `disableDelay` (seconds) debounce evcc's
    own PV logic, not the planner's slots.
  - Planner (`v0.21.0`), for loads: `set_deferrable_load_single_constant`, `def_minimum_on_time`,
    `def_minimum_off_time`, `set_deferrable_max_startups`, `set_deferrable_startup_penalty`;
    `def_current_state` and `def_current_on_timesteps` carry running state into the next solve.
    A battery has no equivalent.
  - Sidecar: `interruptible` (bool, default true; not yet mapped to a runtime parameter in the
    prototype, a documented gap). A demand with `interruptible: false` yields one contiguous
    block or is reported `unschedulable`; one that needs a wake-up gets at most the configured
    number of starts per horizon.
- **Override detection (was in R17).**
  - Detected as a divergence between the published setpoint and the executor's `mode`,
    `chargePower` or `charging`; reason `overridden` (proposed); the demand is marked, not
    fought.
  - Acceptance: person switches the loadpoint to `now` during a planned OFF slot; the next
    cycle sees `chargePower` above zero against a zero setpoint, marks `overridden`, passes
    the real power as `def_current_power`, and sends no `mode/off` on top until the demand is
    refreshed or withdrawn.
- **Transport and reason vocabulary (was in R6, R7, R14, R15, R16, R18).**
  - Reasons emitted today: `truncated`, `clamped` (deadline beyond the horizon),
    `unschedulable` (window closed or degenerate), whole-slot rounding (`timesteps` versus
    requested hours).
  - Proposed for the EV type: `soc_stale` (over the per-source maximum age of R6),
    `soc_unknown`, `exceeds_usable_capacity`, `phase_gap`, `shortfall_wh`, `overridden`.
  - Demand fields for feedback: `delivered_wh` (proposed), `current_power_w` (exists, set by
    registering or PUT; a refresh only extends the expiry).
  - Whether these align with the machine-readable reasons the core adopts under #1185 is the
    open question "Reason vocabulary" below.
  - Executor feedback transport: LesIT1 reads evcc's REST `/api/state` directly (one
    installation, evcc 0.315.2), not the Home Assistant integration; the cookbook's sensor
    names stay placeholders.

## One caller per EMHASS instance

**Rule: exactly one component starts the live optimizations of an EMHASS instance.** With flexd
that is flexd. A Home Assistant automation, a Node-RED flow or a second sidecar that posts to
`/action/dayahead-optim` or `/action/naive-mpc-optim` on the same instance is a second caller.

- Why: every live solve replaces the plan of the one before, and EMHASS stores one plan. The
  second caller does not know the registered demands, so its plan leaves them out. flexd in turn
  may adopt a plan it did not ask for (see "Binding a result to the request that produced it").
  EMHASS refuses a live run only while another one is still solving (429). One after the other,
  both are accepted.
- What is allowed next to it: reading (`GET /api/v1/plan`, `GET /api/v1/last-run`) and dry runs.
  Neither changes the live plan.
- A household that needs a second planner runs a second instance with its own data directory, and
  only one of the two may command a given device.
- **EMHASS's own scheduler would be a second caller.** Upstream discusses an optional built-in
  scheduler that starts the day-ahead and MPC runs itself
  ([davidusb-geek/emhass#1493](https://github.com/davidusb-geek/emhass/issues/1493), open, off by
  default in the proposal, supported by the maintainer). Once it exists, a household uses either
  that scheduler or flexd as the caller. If both should work together, the scheduler has to be
  able to fetch the demands from the sidecar, or the sidecar has to stop solving and only supply
  parameters. That choice is open and belongs in #1493 before the design settles.

## Relation to the federated backend and to the dry run

The federated backend (#1157) coordinates several **solvers** by prices at the meter: EMHASS's
own models or a remote solver, each answering "what would you do at these prices". It shipped in
0.19.0 as `optimization_backend: dantzig_wolfe` with a versioned participant API
(`/participant/v1/`). That is a coordination problem between optimizers. This RFC addresses a
different problem: one optimizer, many **consumers** that come and go. The two do not compete.

- The sidecar sits in front of whichever solving path the core offers. If a user turns on the
  coordinated backend, the sidecar's payload is still ordinary runtime parameters and its
  read-back is still `GET /api/v1/plan`. Nothing in this RFC assumes the default MILP.
- An EV planned as a second battery does not reach the coordinated backend: it falls back to the
  default solver with more than one battery, and also with `battery_availability`,
  `def_availability`, `soc_target`, `soc_floor` or a per-step grid limit
  (`docs/coordinated_backend.md`, "What falls back"). An EV planned as a load with a start and an
  end step, as the sidecar sends it, is not affected by these rules.
- The sidecar never takes part in price iteration. Its demands are inputs to the solve, not a
  participant with a private cost.
- The participant API has no demand lifecycle: participants are fixed entries in `site`, a
  committed plan has no lease, and a consumer would have to be an HTTP server that answers price
  queries. It does not replace the registry.
- If the core ever absorbs demand lifecycle itself (a registry endpoint, run-keyed demands,
  or a participant interface that carries expiry and ownership), the sidecar shrinks to what
  cannot live in the core: transport adapters for consumers that speak plain HTTP or MQTT, and
  the conformance tests behind the acceptance criteria above. That outcome would be fine. The
  acceptance criteria are written so that they survive the move.

**The dry run is the core primitive for questions.** In #931 on 2026-08-30, MMicieli
proposed that a sidecar distinguish three registration kinds: a *demand* (an energy
requirement to schedule), a *context* entry (temporary information that changes an input or a
constraint: an empty house for three weeks, a smoke event depressing PV, a battery SOC floor
by a given time), and a *query or scenario* (inspect or simulate without changing
production). LesIT1 replied that demand and context share one lifecycle and need no new
machinery, and that what-if is less free than it looks because a live solve replaces the live
plan. Non-persisting results were named as the prerequisite.

EMHASS has them since 0.18.7: `POST /api/v1/dry-run/<action>` takes the body of
`/action/<action>`, solves, returns the plan in the response and writes nothing
(`docs/dry_run.md`). The sidecar's roadmap becomes:

1. **Demands** (today): folded into the live solve, result read from `GET /api/v1/plan`.
2. **Context entries** (after the shadow run): same registry, same `expires_at` and
   ownership, folded into validated runtime parameters instead of a deferrable slot. For the
   SOC-floor case that is `soc_floor` (soft, a reserve to hold) or `soc_target` with
   `soc_target_timestep` (hard, infeasible when out of reach).
3. **Queries and what-if** (possible now, not built in flexd): the sidecar sends the live payload
   plus the hypothetical change to the dry-run URL and returns the plan to the asker. "What if
   the car had to be at 80 % by 17:00" and "when should the dishwasher start to be ready at
   06:30" are this kind of request. Roadmap packages A1 (start times) and F3 (what-if).

Both safety properties that MMicieli and LesIT1 asked for in #1157 hold. An EMHASS older than
0.18.7 answers 404 at the URL instead of running live, so no version check is needed. And
`dry_run` as a parameter of `/action/<action>` is refused with 400 by a version that knows it, so
a sidecar must use the URL, never the parameter. One dry run runs at a time; another gets a 429
with `Retry-After`.

## Household appliances: advice, not control (2026-12-25)

A dishwasher, a washing machine or a dryer runs a program. It needs one start time, not a setpoint
per step, and it is started by a person or by its own timer. For these machines the sidecar gives
advice and controls nothing. The full contract is roadmap package
[A1](../docs/roadmap/A1-start-suggestions.md); it is designed, not built.

- **Ask.** The household names the program and `ready_by`, the time at which the machine must be
  *finished*. That time is hard. Optional: not before a time, and quiet hours. A request without a
  known duration is refused. Nothing is stored and no plan changes; the answer comes from a dry run.
- **Answer.** The best start, a few alternatives with their extra cost, and `latest_start`, which
  the sidecar computes itself so that it is there when EMHASS is down. No answer names a start after
  `latest_start`. If the machine cannot be ready in time any more, the answer says so. All times are
  instants with an offset.
- **Confirm** (optional). Only a start that the household reports enters the plan, at a fixed place,
  and battery, car and heat pump are planned around it. The sidecar never moves a confirmed run. An
  answer reserves nothing: if the start no longer fits when it is confirmed, the reply is a conflict
  with new suggestions. A machine that is already running is always accepted.
- **No mains switching.** Nobody cuts the power of such a machine, neither to delay nor to stop it.

In EMHASS a program is a sequence load, a list of powers as its nominal power. One constant block of
average power gave a wrong start, and a window one step too short made the plan for the whole house
infeasible, so a program that does not fit must not be sent
(`audits/2026-12-25-appliance-model.md`).

## evcc as a source of EV demands (2026-12-25)

evcc describes each connected car whose capacity it knows to its optimizer: energy now, upper limit, goal with its time,
minimum and maximum power. Since 0.318.0 it can also carry out the answer. The server behind
`OPTIMIZER_URI` can be self-hosted. If the sidecar answers those calls from the EMHASS plan, the
car arrives with most of the vehicle side filled in, which glue has to rebuild today. What the
request covers and what it leaves out is listed in `docs/ev-requirements.md`, "What evcc's
optimizer request already carries". evcc 0.321.1 needs a sponsor token for this, also with a
self-hosted server; evcc master does not any more.
It would be one more transport of the sidecar; EMHASS core stays untouched (#789).

**Verdict of the spike (roadmap package [E2](../docs/roadmap/E2-evcc-optimizer-backend.md),
2026-12-25): build it.** evcc accepted the sidecar as its optimizer without a change. In a run with
simulated devices the charger followed EMHASS's plan through five 15-minute slots, two charging and
three stopped, within about 10 seconds of each switch. When the sidecar was killed, evcc kept the
last plan for 30 minutes, then finished with its own planner and reached the target. The adapter is
in the prototype and off by default (`evcc_optimizer.enabled`).

It is not ready for a real house. The audit lists the
[conditions](../audits/2026-12-22-evcc-optimizer-backend.md#conditions-for-real-hardware):

- evcc's house battery is read-only (`controllable: false`), so that only one side controls it;
- roadmap packages F4 (share EMHASS with other loads), F5 (authentication) and F6 (only the plan that
  was asked for);
- forced charging enters EMHASS as a fixed load and not as a demand;
- evcc and EMHASS use the same tariff, because evcc otherwise charges through a planned stop of one
  slot;
- a simulated run with PV surplus and one with phase switching. Neither has been run.

Until then the documented path stays: EMHASS plans, and glue translates the plan into evcc commands
(`docs/cookbook/ev_evcc_nodered_mqtt.md` upstream).

## EMHASS-core change: N1, structured plan output (shipped)

A read-only endpoint that returns the most recent optimization result as JSON.

- `GET /api/v1/plan`: the latest `opt_res` as JSON records, carrying `emhass_schema_version`
  and `generated_at`. Shipped upstream as #995; the sidecar prototype is tested against the
  pinned release `v0.21.0` and reads every plan schema `1.x`.
- Columns follow the existing plan-output schema (`docs/plan_output_schema.md`, #835); the
  version follows `EMHASS_SCHEMA_VERSION`.
- It mirrors `GET /api/v1/last-run` (#851), which already returns run metadata.
- Additive, read-only, non-breaking. The HA publish and CSV paths are untouched.

### Binding a result to the request that produced it

The June version of this RFC assumed that because `/action/*` is awaited and EMHASS is a
single writer, the plan returned by a following `GET /api/v1/plan` is the one the POST just
produced. That holds only when the sidecar is the sole caller of the instance. LesIT1's
production setup (an external MPC loop every 15 minutes) and MMicieli's run-correlation point
in #931 both show the assumption is not safe in general: a second caller, or a re-served
previous plan after an infeasible solve, breaks it silently.

The target is **request-bound results** for live solves: a solve that returns its own plan in its
own response, or a plan store keyed by a run id that the response names. The dry run returns its
plan in the response, which settles the non-persisting case. For live solves the gap remains at
`v0.21.0`: EMHASS gives every stored plan an internal `plan_id`, but `GET /api/v1/plan` removes it
from the answer. A sidecar can narrow the gap without a core change:
`GET /api/v1/last-run` names the action and shares its timestamp with the plan of the same run, so
reading it after the POST shows whether the plan is new and which action made it. The prototype
does not do that yet (roadmap F6). It uses an interim
guard: it adopts a plan only if `status` is `ok`, the schema version is known, and
`generated_at` is strictly newer than the last adopted plan's. The guard rejects a re-served
plan; it cannot tell two fresh plans from two callers apart, which is why "One caller per EMHASS
instance" is a rule and not a recommendation.

## The sidecar (external, not an EMHASS change)

Described here so the architecture is legible, but it is not part of the EMHASS ask. It owns:

- **Consumer API.** `register` / `refresh` / `withdraw` / `list` for demands. A required
  `expires_at` plus idempotent refresh means a consumer that dies just ages out, with no
  orphaned demand wedged in the plan. Refresh never shortens a demand and never revives an
  expired one. This API is internal to the sidecar; it never reaches EMHASS.
- **Persistence.** The registry as JSON (no pickle), single-writer with atomic temp-file +
  rename; the adopted plan and its demand-to-slot mapping persisted the same way.
- **Aggregation.** Each cycle, fold the active demands into a standard deferrable-load
  runtime-params payload for EMHASS, aligned to the core's own timestep grid, with the
  reduction reasons from acceptance criterion 5 recorded per demand.
- **Recurrence.** A recurrence rule per registration for standing/seasonal loads (a pool pump
  whose hours shift monthly), rather than materialized instances.

A registered demand reuses the runtime-schema-family vocabulary (`param_definitions.json`,
`runtime_params.json` / #915) rather than inventing a new shape: essentially a persisted
runtime deferrable-load demand plus `priority`, `source`, and a lifecycle.

## Threat model (split by layer)

Per the #808 maintainer comment, the concern is code injection. Splitting the design splits
the surface:

- **EMHASS-core side: near-zero new surface.** The only addition is `GET /api/v1/plan`. It is
  read-only, takes no input, persists nothing, and returns the same data EMHASS already
  publishes to HA. The dry run writes nothing either. Since 0.18.10 EMHASS asks for an API token
  on its API, so the sidecar holds one secret (`FLEXD_EMHASS_TOKEN`).
- **Sidecar side: owns the persistence risk, out of core.** JSON-only (no pickle, no
  deserialization of code), validated on load with hand-rolled checks, writes confined to the
  sidecar's own data directory, ids never used to build filesystem paths, single-writer atomic
  write, non-finite and out-of-range numbers rejected before persistence. A bad demand
  persists only until its `expires_at`. None of this touches EMHASS.
- **Network boundary.** The prototype's API has no authentication, on REST, on the plain-value
  routes and on MQTT with the bundled broker. Anyone who can reach it can register and withdraw
  demands. The compose file binds to the local machine by default; opening it to the home network is
  safe only after roadmap package [F5](../docs/roadmap/F5-flexd-exposure.md).

The pivot's headline security effect: the new EMHASS attack surface drops from "stateful
persistence with a widened blast radius" to one read-only GET.

## Backward compatibility

- `GET /api/v1/plan` is additive. With no caller, nothing changes.
- `/action/*`, configuration, and the HA publish path are unchanged.
- No new runtime dependency (stdlib JSON on the sidecar side; nothing new in core).
- Default config still works unchanged.

## Roadmap and sequencing (coordination synthesis N1–N7)

This RFC delivered **N1**. The rest is sequenced, not bundled:

- **EMHASS-core siblings** (separate RFCs/PRs, later): **N2** EV with a state of charge.
  The June text called N2 "independent of multi-battery"; that was true of the deferrable-
  load-plus-accumulator route (synthesis b-i) and is no longer the route of record. LesIT1's
  multi-battery programme (#610) shipped N stationary batteries (#1032, 0.18.0), and the parts an
  EV needs have followed: `battery_availability` and `soc_target` per battery in 0.18.8. What N2
  still lacks is in `docs/ev-requirements.md`: a minimum charge power for a battery (R10), energy
  used while away (R5), a soft target with a reported shortfall (R16) and a grid rule per tier
  (R21). For a car that only charges, the sidecar keeps mapping to a windowed deferrable load.
  That is now a measured choice and not a stopgap
  (`audits/2026-12-22-ev-model-choice.md`): a battery in EMHASS plans charging below 6 A, which a
  charger cannot carry out. The **load-priority MILP** (EMHASS has no inter-load ranking today)
  and **N5** soft-constraint / never-infeasible behaviour remain their own sibling items.
- **Core primitives this RFC consumes:** the dry run (shipped, 0.18.7), and a run id or
  request-bound plan for live solves (open, see "Binding a result").
- **Sidecar features** (not EMHASS RFCs): context entries as a second registration type,
  start-time suggestions and what-if queries over the dry run, template store,
  recurrence/seasonal enablement, per-source identity, persistence. The shadow run against
  LesIT1's setup gates the move from demands to context.

## Known limitations (interim, with a closure path)

- **EV is modeled as a deferrable load, lossy.** The sidecar maps an EV charge need to a
  deferrable with an energy target and a window. It cannot express an SOC curve, discharging, or
  "as much surplus as there is". For a charge-only car this is the recommended model. A
  bidirectional car needs the battery route, which the sidecar does not offer. EMHASS accepts
  several windows per load since 0.18.9 (`def_availability`); the sidecar still takes one window
  per demand. Energy used while away stays open in both models (synthesis F10).
- **One-off demands do not count what they received.** Only standing demands subtract delivered
  energy. A one-off demand asks for the full amount again on every cycle unless its consumer
  registers it again with the remaining energy (a refresh only extends the expiry): a 1.4 kWh dishwasher job was given 11.0 kWh in a rolling
  simulation (`audits/2026-12-25-appliance-model.md`). Machines with a program are not to be
  controlled by the sidecar; the plan for them is a suggested start time (roadmap A1).
- **Some fields are stored and not honoured.** The prototype passes `p_min_w` as
  `minimum_power_of_deferrable_loads` only when the evcc optimizer endpoint is on. Without it a
  `modulating` car can still get steps below 6 A.
  `interruptible` has no effect either (roadmap F6), nor has `priority` (no package yet).
- **The state after a rejected cycle is too friendly.** `/simple/status` keeps answering `ok` while
  the old plan is young, and MQTT repeats the old setpoints. This and the loose binding between
  request and plan have to be fixed before the sidecar drives real hardware (roadmap F6).
- **The sidecar must own the instance's deferrable loads.** It sets
  `number_of_deferrable_loads` to its own demands, so loads from EMHASS's configuration drop out,
  and it does not solve without a demand (roadmap F4).
- **No user-intent priority.** When not everything fits, conflicts fall to the existing cost
  objective rather than an explicit per-load priority, until the priority sibling lands.
- **One caller per instance.** Until results are request-bound, the rule above is an operating
  rule that nothing enforces.
- **What-if is possible but not built.** The dry run removed the obstacle; the sidecar does not
  offer queries yet (roadmap A1, F3).

## Open questions

- **Sidecar placement.** Standalone companion repo, a small community org, or something EMHASS
  references. This is the maintainer's call to steer; the only hard requirement is that it
  stays separate from and non-binding on EMHASS core.
- **Run identity on live solves.** Whether the persisting actions should return a run id (or
  the plan itself) in the response. The internal `plan_id` exists since the participant API and
  is not served. Core question; raised by MMicieli and LesIT1 in #931.
- **Who calls once EMHASS has a scheduler.** See "One caller per EMHASS instance" (#1493).
- **Reason vocabulary.** Whether the per-demand reduction reasons (`truncated`, `clamped`,
  `timesteps`, `unschedulable`) should align with whatever machine-readable reasons the core
  adopts under #1185, so a consumer reads one vocabulary end to end.
- **Recurrence model.** The exact shape of the recurrence rule and seasonal enablement
  (sidecar concern).
- **Per-source identity.** Ownership by `source` name is enforced; whether a token or
  namespace should back it on an unauthenticated LAN is open. Sidecar concern.
- **Outcome richness.** How far beyond the reduction reasons the per-demand result should go
  (deferred, reduced, rejected). Sidecar concern.
- **MQTT intake. Closed.** The prototype takes demands over MQTT as well. A sidecar transport
  feature, not an EMHASS change.

---

## Appendix: superseded original (in-core registry, S2)

<details>
<summary>Original RFC 0001 as posted 2026-06-02 — proposed an in-core stateful registry. Superseded 2026-06-16 by the sidecar design above, after #931 feedback. Kept for the discussion context LesIT1's comment responds to.</summary>

# RFC 0001: EMHASS as a stateful shared-plan service (persistent flexible-load registry)

**Status:** Issue-filed
**Discussion:** https://github.com/davidusb-geek/emhass/discussions/931
**Upstream context:** #824 (EV use-cases follow-up to #789)
**Author:** OptimalNothing90
**Date:** 2026-06-02

## Motivation

In a home with several flexible loads, they all compete for the same scarce resource: PV surplus and grid import/export headroom. The loads differ in nature. Some are ad-hoc (an EV charge session, a washing machine, a dishwasher), some are predictable and recurring (heat pump, hot water, heating), and some are seasonal (a pool pump). Today each one is optimized on its own:

- evcc plans EV charging by itself, using price and PV heuristics;
- the heat pump or hot-water tank runs greedily on its own local surplus trigger;
- EMHASS optimizes the home battery and its statically-configured deferrable loads.

Nobody allocates the scarce capacity across all of them. The result is first-come-first-serve contention: a surplus appears, several loads jump on it independently, their combined draw exceeds the available surplus or a grid limit, loads trip or back off, and the system oscillates. It happens even in summer, where surplus is still finite at any given instant, and it gets worse in the shoulder seasons.

EMHASS already solves the whole-house MILP that could arbitrate this, but it does so statelessly, one request at a time. Each caller has to resend the entire problem on every call, and there is no persistent notion of "the flexible loads currently in play" or "the current plan". So a multi-source setup (evcc, a heat pump, HA automations, and eventually LLM agents) can't contribute demands to one shared plan. Each source would have to own and resubmit the whole problem, which is what produces the isolated, conflicting optimizations above.

There is an obvious alternative: keep EMHASS stateless and put a stateful aggregator in front of it, one that continuously collects every demand from every source and resubmits the full problem each cycle. The trouble is that the aggregator is the hard part. It has to know about, poll, and re-capture all the sources on every tick, which makes it a complex, tightly-coupled, central component. Holding the registry inside EMHASS inverts that. Each consumer becomes a simple trigger-based integration: it fires a register or withdraw when its own event happens (the EV is plugged in, the washing machine is started), and otherwise does nothing. EMHASS already holds the optimization, so it is the natural place to aggregate. The integration burden drops from "build a stateful all-source aggregator" to "POST one demand when your event fires". That is the main reason the state belongs in EMHASS rather than in every integrator.

The stateless model also blocks the LLM-ready direction. For EMHASS to be a first-class planning interface for AI tooling, agents need to query the current plan and propose or withdraw demands against a persistent shared state, instead of reconstructing the whole optimization problem on every interaction.

## Proposed change

Add an optional, persistent flexible-load registry to EMHASS, turning it into a stateful shared-plan service while keeping it recommend-only.

The core primitive is generic: any consumer registers a demand through one uniform API, whether that demand is an EV charge need, a thermal target, or a generic deferrable load. The contention example above spans several consumers, but the mechanism itself is consumer-agnostic. The consumer-specific work stays out of scope here: how a given consumer (evcc for an EV, or a heat pump for a thermal target) builds and submits its demand, and how the returned plan then gets actuated. Each consumer is its own follow-on piece, a public usage example plus that consumer's own (often private) glue. Note that a demand (what the consumer needs) and actuation (how the plan is carried out) are separate concerns; actuation, including any device-signalling protocol, stays on the consumer side.

1. Registry (the persistent state). A set of registered flexible demands. Each entry carries its constraints (energy or SoC target, deadline window, min/max power, charge-only flag), a `priority`, a `source` id, and a lifecycle status (active or expired).
2. One shared plan, full re-solve. On each optimization tick (MPC), EMHASS solves the entire registry together with the battery, base load, and forecasts into a single plan. Because every solve considers all active demands at once, arrival order no longer decides the outcome (no first-come-first-serve admission), and the combined draw can't exceed the limits, since the joint power balance forbids it. Resolving conflicts by user intent, meaning which load yields when not everything fits, needs an explicit load `priority` that EMHASS doesn't have yet. Until the sibling priority RFC lands, conflicts fall to the existing cost objective rather than to user priority. So this RFC on its own delivers overshoot-prevention and one shared plan; priority-based arbitration is left to the sibling.
3. Inbound admission API. Callers submit, update, or withdraw a registered demand. EMHASS re-solves and returns the new plan plus a per-demand outcome (for example: fully scheduled, deferred, reduced, or rejected as infeasible at this priority). This is the "submit; if feasible, adopt into the shared plan" behaviour, done as a full re-solve rather than a greedy incremental merge.
4. Recommend-only is preserved. EMHASS returns the plan; it never actuates. Callers (Node-RED, HA, or a glue layer) read the plan and drive the hardware. EMHASS never calls out to a device or another service; submissions are inbound only.
5. Opt-in containment. The registry is additive and optional. With an empty or unused registry, the optimization path is identical to today's stateless solve.

Notes on the demand space:

- The shared plan unifies static config with dynamic registrations. Predictable loads (hot water, heating) that EMHASS already models via `thermal_config` stay as configuration; ad-hoc loads (EV session, washing machine, dishwasher) arrive through the registry; seasonal ones (pool pump) are standing entries enabled per season. All of them feed the one solve. The registry is additive, not a replacement for existing config, and it doesn't have to "own" the static loads in order to arbitrate against them.
- Templates. A registered demand can be fully specified inline, or it can reference a template stored in EMHASS: a reusable named load profile (`dishwasher-eco`, `pool-pump-summer`) built on EMHASS's existing fixed-profile deferrable-load definitions, so recurring loads don't have to resend their shape every time.
- Most "started" loads are shiftable within a window, not fixed. A resident plugging in the EV or starting an appliance is a trigger to register a `shiftable` demand with a window, not an immovable load: EV → `[now, +3h]` (or by departure); washing machine → `[now, +2h]`; a dishwasher with a built-in night delay → `[02:00, 06:00]`. EMHASS schedules within the window. The genuinely immovable case (a dumb appliance with no delay, already running) is the rare `committed` mode, which is account-only: EMHASS can't move it but registers it so other loads yield. `hybrid` means run on surplus or cheap power, but guaranteed done by a deadline. Which mode applies is the EMHASS user's per-load preference.
- Every entry has a mandatory timeout and an update path. A registered load carries a required `expires_at`, so stale entries drop automatically and a consumer that registers but never withdraws can't leave a zombie demand. Standing or seasonal loads stay alive by refreshing via `PUT`, and the same `PUT` updates a changing demand (a new SoC, a moved deadline).

The registry is the concrete form of the long-parked "persistent flexible-load registry" idea (follow-up to #824) and the basis for the LLM-ready goal.

## API / contract

New, additive endpoints (sketch; exact paths still open). They all live under the existing `/api/v1` namespace, consistent with `/api/v1/last-run`. Transport here is REST; an MQTT intake is a possible follow-on (see Open questions).

- `POST /api/v1/registry/loads` — register a flexible load; returns its id and post-solve outcome.
- `PUT /api/v1/registry/loads/{id}` — update an existing load (new target/deadline/SoC), or refresh its timeout.
- `DELETE /api/v1/registry/loads/{id}` — withdraw a load.
- `GET /api/v1/registry/loads` — list active registered loads.
- `GET /api/v1/plan` (or an extension of `GET /api/v1/last-run`) — the current shared plan as structured JSON, i.e. the recommendation.

A registered load reuses the runtime-schema-family vocabulary rather than inventing a new one. It is essentially a persisted runtime deferrable-load demand plus `priority`, `source`, and a lifecycle:

```jsonc
{
  "id": "ev-loadpoint-0",          // server-validated; NOT used as a filesystem path
  "source": "evcc",
  "type": "ev | thermal | generic",
  "flexibility": "shiftable | committed | hybrid",  // user preference; committed = run-now, account-only
  "energy_target_wh": 24000,        // OR soc_target + capacity_wh
  "deadline": "2026-06-03T07:00:00+02:00",
  "window_start": "2026-06-02T20:00:00+02:00",
  "p_min_w": 1400,
  "p_max_w": 11000,
  "charge_only": true,
  "priority": 1,
  "expires_at": "2026-06-03T08:00:00+02:00"   // mandatory; stale entries auto-drop, refreshable via PUT
}
```

The same object shape serves every consumer. An EV (shown above), a heat-pump thermal target, and a generic load (washing machine, dishwasher, pool pump) differ only in their field values, not in structure. A demand can also carry `"template": "<name>"` in place of the inline fields, referencing a profile stored in EMHASS.

- Demand fields align with `param_definitions.json` and `runtime_params.json` (the runtime-schema-family; `runtime_params.json` shipped as #915).
- Plan output reuses the plan-output schema (`docs/plan_output_schema.md`, #835) and is versioned by `EMHASS_SCHEMA_VERSION`.
- Load `priority` depends on a load-priority MILP capability that EMHASS doesn't have today (there is no inter-load ranking). That is proposed as a sibling RFC, not folded in here.

## Threat model

Per the #808 maintainer comment, the focus is code injection. The new surface here is persistence:

- No pickle, no arbitrary deserialization. The registry is persisted as JSON and validated on load by hand-rolled checks (no schema-validator dependency, consistent with the openapi generator). A malformed or unexpected file is rejected, not executed.
- No path traversal. Writes are confined to the existing `data_path`, the same directory already used for `opt_res_latest.csv`. Load `id`s are server-generated or validated and are never used to build filesystem paths.
- No shell-out, no DB, no `eval`. Registry mutations are pure data, validated against the demand schema.
- Corruption-safe writes. A single writer (the serving process), with an atomic write via temp-file and rename.
- The API takes JSON validated against a fixed shape, the same injection-risk class as the existing `/action/*` runtime-params intake. Persistence does widen the blast radius, though: a bad demand persists across every solve until its `expires_at`, where a stateless POST only affects one solve. The mandatory timeout bounds that, and invalid entries are rejected at the API and never persisted.

## Backward compatibility

- Fully opt-in. With no registered loads, the solve is functionally identical to today's; the registry contributes nothing to the optimization. The existing `/action/*`, configuration, and HA publish paths are unchanged.
- Stateless callers keep working. A caller that ignores the registry and POSTs the full problem (as today) is unaffected. The registry is an additional way to drive EMHASS, not a replacement.
- No new hard dependency (stdlib JSON persistence; nothing new at runtime).
- Default config still works unchanged.

## Open questions

- Recurrence and seasonal enablement. Every entry now carries a mandatory `expires_at` (decided above). What is still open is the recurrence model for standing loads: the auto-refresh cadence, and calendar or seasonal enablement (a pool pump active only in summer, say), via explicit re-`PUT` or a declared schedule.
- MQTT intake. Should demands also be submittable over MQTT (devices or HA publishing to a topic) alongside REST/v1? The primitive is transport-agnostic, so the recommendation is a separate follow-on RFC for an MQTT transport adapter rather than expanding this one.
- Template store. How stored load templates (the reusable profiles referenced by `template`) are defined, versioned, and managed. Possibly a follow-on RFC rather than part of this one.
- Priority semantics. Strict ordering versus weighted soft-penalty, and confirming this lands as a sibling RFC (load-priority MILP) rather than here.
- Persistence location and concurrency under multi-process or HA-addon deployments (the single-writer assumption, the lock strategy).
- Identity and authorization. EMHASS's API is usually local and unauthenticated. With multiple sources registering, should a `source` own its entries, so one source can't overwrite or withdraw another's, by accident or otherwise? Probably simple per-source namespacing or a token; TBD.
- Outcome richness. How detailed the per-demand admission result should be for v1: a minimal feasibility flag, or the fuller deferred/reduced/rejected detail.
- Consumer adapters are separate artifacts. Each consumer (evcc/EV first, as the cleanest case with precise demand, actuation, and feedback; then heat-pump/thermal; then generic loads) is specified outside this RFC, as a public usage example plus that consumer's own (often private) glue. This RFC stays consumer-agnostic: it neither mandates nor depends on the evcc/evopt contract, nor on any device actuation protocol.
- Minimal first slice. The smallest reviewable PR that lands the registry opt-in without the priority feature (a single-demand registry, full re-solve, JSON persistence), to validate the direction before the larger surface.

</details>
