# E1: measure both EV models and choose one

Branch `audit/ev-model-v0210` in this repo. Cards EPIC-EVCC, DISC-1150. Size M, needs judgment.

## Why

EMHASS v0.21.0 can represent a car in two ways, and each has a hole. As a second battery it knows
state of charge, window and target, but may plan 900 W, which no charger can deliver. As a
modulating deferrable load it respects the 6 A minimum, but knows no state of charge and fails hard
when the energy does not fit. Every later EV package builds on the choice. So far both exist only
as payloads that nobody has run.

## Start here

- `audits/2026-12-22-ev-gap-v0210.md`, section 3 (both payloads) and the two code facts in
  section 1.
- Upstream `docs/passing_data.md` (battery availability recipe), `docs/dry_run.md`.
- `docs/ev-requirements.md`, R1 to R4, R8 to R10, R15, R16, R21, R22.

## Steps

1. Get a runnable v0.21.0: the release image if Docker runs, otherwise a venv with
   `pip install emhass==0.21.0` outside the repo. Use synthetic prices, PV and load; no live system.
2. Write `audits/ev-model/run.py`: it builds both payloads per scenario, solves them and writes one
   table. Scenarios:
   a. car 40 %, target 80 % by 07:00, flat night price;
   b. the same with a short cheap block;
   c. midday PV surplus below 4140 W, no deadline;
   d. target not reachable in the window;
   e. two windows with an absence between them;
   f. house battery full, car plugged in, expensive evening (does the house battery feed the car?);
   g. car away.
3. Per scenario and model record: status, energy delivered, steps between 0 and 4140 W, house
   battery energy that ends up in the car, cost, solve time.
4. Test the workarounds: `soc_final` as a soft target, `battery_discharge_availability` on the house
   battery during charging steps, a `deferrable_load_groups` budget with a battery member.
5. Write `audits/<date>-ev-model-choice.md`: the table, the recommended model with its limits, and
   for U5 and U6 whether the numbers support an upstream request.

## Done when

- `python audits/ev-model/run.py` reproduces the table from a clean checkout; the file states the
  exact install command.
- Every scenario has a result for both models, or the reason why a model cannot express it.
- The document answers in its first paragraph: which model, for which user, and what is lost.
- D1, U4, U5, U6 and E2 are set to `ready` or, where the numbers remove their reason, `parked`.
