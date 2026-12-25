# U4: evcc cookbook shows the v0.21 EV options

Branch `docs/ev-cookbook-v021-models` in the fork. Needs E1. Card EPIC-EVCC. Size S. Gate `post` (PR).

## Why

Both evcc recipes upstream teach the car as an on/off load with whole time steps. EMHASS v0.21.0
can also plan modulated charging with a 6 A minimum, several charging windows, and a car with a
state of charge. Nobody finds that by reading the parameter list.

## Start here

- The outcome of E1: only what was run goes into the recipe.
- `docs/cookbook/ev_evcc_executor.md`, `ev_evcc_nodered_mqtt.md` (ours), `_template.md`.
- `docs/passing_data.md`, battery availability section.

## Steps

1. Add a section to our Node-RED recipe: which model for which user, with one payload each.
2. In the Home Assistant recipe add a short pointer. Its author maintains it; ask before changing
   more.
3. Add the API token to every request in our recipe that lacks it.

## Done when

- For each payload shown: energy, window and minimum power of the returned plan were checked, not only
  `status: ok`.

- Each payload in the text was sent to a v0.21.0 dry-run and returned `status: ok`; the PR says so.
- The docs build adds no warnings.
- The PR text is in `.tmp/U4-post.md` and has been shown to the owner.
