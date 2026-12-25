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

## Outcome

2026-12-25, branch `feat/evcc-backend`. **Code done, waiting for the owner.** The guide is
[`prototypes/flexd/docs/evcc.md`](../../prototypes/flexd/docs/evcc.md): what to check first, the order of the switches, the
first evening, the way back. Its step 2 changes nothing at the charger and is a good place to stop for a day.

- Steps 1 to 4 and 6: 60 tests in `tests/test_evcc_optimizer.py` around them. Forced charging is a demand with a fixed course,
  so it expires, is shown and is withdrawn like every other. The contract fixture is evcc-io/optimizer at
  `9f8c9d284be8d46ca61ad22cab6bdab520b7527b`, the newest on that day.
- `python -m pytest -q`: `971 passed, 21 skipped` (the page's tests need a browser); `tests/test_real_emhass.py` with
  EMHASS's own code `8 passed`; `bash tests/e2e/test_compose_smoke.sh` against `v0.21.0`: `E2E OK`.
- Step 5, five simulated runs (one more than asked, a car in mode now beside one with a goal): charger and plan differ
  by less than one ampere in 519 of 527, 509 of 526, 848 of 872, 521 of 527 and 650 of 852 samples. Tables, the reasons for the
  rest and what stays open: [audit, After E4](../../audits/2026-12-22-evcc-optimizer-backend.md#after-e4).
- The first round of runs found that a new plan of equal cost moved a car at the start of a slot. Fixed with `steady`
  demands: the step that begins stays as announced.
- `simplify` with four readers, then a review with `gpt-6.3-astra`: 15 findings in the code, all confirmed. Fixed: a
  smaller charger got the old car's power for minutes, calm moved a fixed course, a price limit at times made the goal
  vanish, a returning car could fail for good, a rollback lost demands. Not changed: when evcc asks in the middle of a slot,
  the part that is over is made up for in the next slot and not in the same answer (test).
- Source: +507/-212 lines, one new setting (`evcc_optimizer.evcc_url`, only needed when evcc is not on port 7070 of the
  caller). `run.py` with six scenarios replaces `run.sh`.
- Not done: real hardware, on purpose.
