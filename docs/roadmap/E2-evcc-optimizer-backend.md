# E2: flexd answers evcc's optimizer calls (spike)

Branch `spike/evcc-optimizer-backend` in this repo. Needs F1 and E1. Card EPIC-EVCC. Size L, needs
judgment. Gate `owner` before real hardware.

## Why

evcc can send its charging problem to any server named in `OPTIMIZER_URI` and, at level `full`,
executes the answer: start and stop, current, phases, PV follow-up. If flexd is that server, evcc
delivers the car as a complete demand and EMHASS plans it together with heat pump, hot water and
house battery. The Node-RED or Home Assistant glue that every user writes today disappears. evcc's
own optimizer knows neither deferrable nor thermal loads, so there is a reason to use EMHASS here.

This is a spike: it ends in a decision with evidence. Production code comes after it.

## Start here

- `audits/2026-12-22-evcc-0321-delta.md`, sections 2 and 2a.
- Contract: `openapi.yaml` in `evcc-io/optimizer`, `POST /optimize/charge-schedule`.
- evcc: `core/site_optimizer_request.go` (`loadpointRequest`), `core/loadpoint_optimizer.go`
  (`optimizerCharging`), `core/site_optimizer.go` (timeout 90 s, accepted statuses).
- `rfcs/0001-shared-plan-registry.md`; the model chosen in E1.

## Steps

1. Record real requests: run evcc in Docker with simulated meters, charger and vehicle, and point
   `OPTIMIZER_URI` at a server that stores the body. Capture: car plugged in without a plan, with a
   plan by 07:00, SoC unknown, unplugged, mode `now`.
2. Write the mapping as a table: every request field to a flexd demand or an EMHASS key, and every
   response field back. Mark what is lost (`s_cap`, `uncertainty`, `circuits`, `p_a`).
3. Settle these points in writing:
   - evcc asks every 5 minutes and flexd plans on its own grid: answer from the adopted plan, or
     solve per call?
   - House battery entries: they come from evcc's view, and EMHASS has its own. Echo EMHASS's plan so
     that evcc's display is right.
   - `gt` already contains the house load, and EMHASS has a load forecast too: which one counts?
   - What does evcc do when flexd returns an error, and is that a safe state for the car?
4. Build the smallest adapter that answers the recorded requests, behind a flag that is off by
   default.
5. Run evcc (simulated) at level `full` against flexd and EMHASS in one compose file. Observe the
   simulated charger.
6. Write the verdict: build it, or fall back to Topology A or E3, with the reasons.

## Safety

Real hardware only after the owner's yes, and only when evcc's battery meter has no control
capability: in evcc's `GET /api/state` every battery device reports `controllable: false`. Two controllers on one
house battery is the failure this project has avoided from the start.

## Progress (2026-12-23, not finished)

- Done: recorded requests, adapter behind `evcc_optimizer.enabled`, contract tests, mapping
  (`audits/2026-12-22-evcc-optimizer-backend.md`, draft with `@@` gaps).
- Open: the simulated run. Two runs were cut short (a restart, then a shutdown of the machine). Seen
  so far: evcc accepts the answers and the charger started at 11040 W in the first planned slot. It
  did not stop in the next slot for at least 3 min 20 s. Likely cause, read in
  `optimizerPlanGap` and not confirmed: evcc charges through a gap of one slot when its own tariff
  is no higher there. evcc had a flat price in that run; `sim.py` now gives it prices in the gaps.
  The changed simulator has not run yet.
- Next: `SIM_OUT=<dir> tests/e2e/evcc/run.sh run` (2.5 h, Docker), then outcome, queue, board, merge.

## Done when

- Recorded requests are in `prototypes/flexd/tests/fixtures/evcc/`, without private data.
- Contract tests replay them and check the response against the published `openapi.yaml`.
- A log of the simulated run shows the charger following the EMHASS plan for at least four slots,
  one of them a stop, and the behaviour after flexd is killed.
- The verdict is in this file under `## Outcome`, and E3 is set to `parked` or `ready` accordingly.
