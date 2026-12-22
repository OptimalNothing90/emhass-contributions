# E3: hand the plan to evcc as a planner tariff

Branch `spike/evcc-planner-tariff` in this repo. Runs only when E2 ends in "no". Size S. Gate `owner`
before real hardware.

## Why

evcc accepts a separate price series for planning. If EMHASS's charging slots appear there as cheap
hours, evcc charges in them by itself, with one `smartCostLimit` set once and no mode writes per
slot.

## Start here

- `audits/2026-12-22-evcc-0321-delta.md`, section 4, "Custom planner tariff", variant A.
- evcc `tariff/tariff.go` (`forecast` plugin), `tariff/tariffs.go` (planner precedence).

## Steps

1. Serve `[{start, end, value}]` from the adopted plan: low value in charging slots, high elsewhere.
2. Run evcc in Docker with a simulated charger, mode `smart`, and this series as `tariffs.planner`.
3. Record what happens outside the slots (evcc still charges on PV surplus), inside them (full
   current, whatever EMHASS planned) and when the series is stale or empty.

## Done when

- The three behaviours are recorded with log excerpts.
- The verdict names the users for whom this is good enough, or says that it is not.
