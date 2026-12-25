# M3: the whole house on one page

Branch `feat/whole-house-view` in this repo. Needs M2 and E4. Card FLEXD-1. Size M. The page part of A6 comes after this one.

## Why

The page shows machines well and everything else hardly at all. A car is one line under "Other needs" ("9 kWh still needed
by 16:00"), without its charge, its charging times or how it is doing. The house battery, the sun, the grid and what the
house itself draws are in EMHASS's plan, but not on the page. The heat pump is "Fixed load 1". The owner: "I need this complete,
so that one has an overview."

## The view

**Today** has groups, each only when the house has it:

1. **Now**, one line: sun, house, battery with its charge, grid, price, and the next thing that happens ("23:30 the car charges").
2. **Cars.** A card like that of a machine: name, state of charge now and the goal with its time, "charges 23:30 to 01:00 and 01:30 to
   02:30, 20 kWh, about 2.80", power now, whether the goal will be reached and if not by how much it is missed, "Why then?".
3. **Machines**, as today.
4. **Heating and hot water**, and other fixed loads, under names people know, with their planned times. For information; flexd does not
   plan them.
5. **Other needs**: pumps and the like.
6. **The next 24 hours**: one timeline for all of it, with sun, battery (charging, discharging, state of charge), grid and price on
   the same hours. Readable on a phone.

## Steps

1. Look at the whole with real data first: which values does EMHASS's plan give (`P_PV`, `P_Load`, `P_batt`, `SOC_opt`,
   `P_grid`, costs), which does evcc send (`evcc_optimizer.py`: charge, goal, capacity, minimum and maximum power, name if there
   is one), and what is missing. Show nothing that is only guessed; say what is a plan and what is a reading.
2. The API first: `timeline` and one overview answer carry cars, battery, sun, grid and fixed loads, for the page and for MCP's
   `overview` alike. Extend what is there; no second overview.
3. Cars that come through evcc: read-only here, because goal and mode belong to evcc. Say so and link to evcc's page.
   Cars without evcc: a small form, energy or percent with the capacity, ready by when, minimum and maximum power; change and
   withdraw. It registers the same demand a client would.
4. Names for fixed loads: a setting beside `fixed_loads`, default "Fixed load 1".
5. Empty states: no car, no battery, no sun. A house with machines only looks as it does today.
6. The demo gets a car, sun and a battery, so that the view shows something. Its machines and prices stay as they are.

## Done when

- Browser tests: a house with everything, one with machines only, a car that misses its goal, a car that is away, an evcc car
  beside one without evcc, EMHASS down. At 320 and 1200 pixels, light and dark, German and English.
- Numbers on the page equal those of the plan (test): energy and cost of the car, charge of the battery at the end.
- MCP's `overview` answers "is the car full by seven?" (test).
- "Keep it small" holds: `simplify`, lines added and removed, review with `gpt-6.3-astra`.
- New pictures in `docs/page.md`.

## Outcome

2026-12-25, branch `feat/whole-house-view`. Guide with the picture: [docs/page.md](../../prototypes/flexd/docs/page.md#today).

**What the data gives** (step 1). EMHASS's plan has sun (`P_PV`), house (`P_Load`), battery (`P_batt`, positive when it gives), its
charge at the end of each step (`SOC_opt`, or `SOC_opt_0` and so on), grid and prices, and the course of each load. It has no
measurement. evcc's request has energy, goal and power of each car and no name; its `/api/state`, which flexd reads for every
request anyway, has name, charge, charging power and whether a car is plugged in. The two are matched by order and
checked by the car's charge. When that does not agree, or two cars without a known charge are there, the card is called "evcc 1" and
shows no charge.

- `python -m pytest -q`: `1392 passed, 1 skipped`.
- `bash tests/e2e/test_compose_smoke.sh` against EMHASS `v0.21.0`: `E2E OK`. The demo's phase now asks for the columns EMHASS
  really sends: `demo: the house has battery charge grid house sun`. In the demo a car entered by hand with 20 kWh got 20,000 Wh.
- **Browser tests:** a house with everything at 320 and 1200 pixels, light and dark, German and English (eight cases): an evcc car that
  charges, one that is away, a car entered by hand that misses its goal, a machine that runs, a heat pump, sun, battery. Further: machines
  only (the headings are the same as before), a car added, changed and withdrawn by hand, EMHASS down, a car somebody else has
  withdrawn.
- **Numbers equal the plan** (`tests/test_cars.py`): energy and cost of the car with sun and battery and a first step that is
  partly over; charge of the battery at the end, in the answer and on the page.
- **MCP** answers "is the car full by seven?": `reaches_goal`, `goal_reached_at`, `short_by_wh`.
- `simplify` with four readers: 34 items, some of them twice, 27 taken.
- Review with `gpt-6.3-astra`, twice: 15 findings, then 8 on the fixes; 22 fixed, each with a test where it changes what is
  answered. The worst: an odd `network` value in evcc's state would have switched off the check that evcc does not command the
  house battery, because the link for the page was read in the same step. A refused request showed the plan of the car that stood there
  before. "Goal reached" was said for a goal that had been raised, and for a first step that was half over. The one that stays:
  0.2.0 does not know a demand with a name, so going back loses cars entered by hand (in the changelog). The fixes of the
  second pass were not reviewed again.
- Source: 1,181 lines added, 126 removed, of them 380 and 44 for the page.

Decisions:

- `GET /api/v1/status` has `house`, `cars` and `evcc`, `GET /api/v1/timeline` has `flows`. MCP's `overview` uses the same answers;
  there is no second overview.
- What was measured and what is planned stay apart, in the API (`reading`, `plan`) and in the words of the page ("measured
  07:02", "Now, as planned").
- One rule for the cost of a run (`explain.run_cost`) and one for "is the plan enough" (`plan_view.missing_wh`), for machines,
  cars and `what_if`.
- A car entered by hand is a demand of source `household`, the same for page and agents (`PUT /api/v1/cars/{car}`, MCP `plan_car`).
- One new setting, `fixed_load_names`: EMHASS has no names for its loads, so flexd cannot find them out.
- Each track of the timeline has a scale of its own, because a car would flatten sun and house. The highest value stands beside it.
- A running machine is listed under "Now" with its start and end. A7 fills in the right end.

Limits:

- flexd does not see what a car without evcc has charged. It plans the whole amount again with every cycle until somebody changes or
  withdraws the car; the card says so. Every client that registers a demand once has the same problem.
- "At once" in "Why then?" ignores the grid limit and what the battery would do instead, like the costs of machines.
- evcc's side was played with recorded requests and an invented state. **Not checked:** a real evcc with this version, a real
  car, Safari and Firefox, a screen reader, a real phone.
