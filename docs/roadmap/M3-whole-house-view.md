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
