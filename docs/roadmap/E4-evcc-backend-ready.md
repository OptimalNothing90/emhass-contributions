# E4: the evcc backend is ready for a real car

Branch `feat/evcc-backend` in this repo. Needs F5, F6 and A1 (one need type for cars). Card EPIC-EVCC. Size M.
Gate `owner` before real hardware.

## Why

E2's verdict is "build it": evcc accepts flexd as its optimizer and charges as EMHASS plans. The spike left
conditions that no other package covers. After this one, the owner can decide about the real car.

## Start here

- `docs/roadmap/E2-evcc-optimizer-backend.md`, `## Outcome`.
- `audits/2026-12-22-evcc-optimizer-backend.md`: mapping, conditions, limits.
- `prototypes/flexd/src/flexd/transports/evcc_optimizer.py`, `tests/e2e/evcc/`.

## Steps

1. Forced charging (`p_demand`) goes into the plan as a fixed load at its own steps. Energy covered by it is
   taken off an open goal.
2. Request, registry change, solve and answer belong to one planning generation (A1).
3. Efficiency per battery from the request (`eta_c`, `eta_d`, evcc-io/optimizer#373); refresh the contract
   fixture and name the commit it comes from.
4. Tariffs: evcc bridges a one-slot gap when its own price is not higher there. Compare the prices in evcc's
   request with those EMHASS plans with, and report a difference.
5. Simulated runs: PV surplus below the minimum current, phase switching, two cars, a car that leaves early.
6. Refuse to answer when evcc reports a battery it can control, read per battery from its state.
7. Guide for the owner: order of settings in evcc, how to go back, what to watch on the first evening.

## Done when

- `python -m pytest -q` passes in `prototypes/flexd`, with tests for steps 1 to 4 and 6.
- Logs of the four runs in step 5 show the charger against the plan; summary in `## Outcome`.
- `gate`: the owner has the guide and decides.
