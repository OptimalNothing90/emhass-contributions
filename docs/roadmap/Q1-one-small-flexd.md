# Q1: flexd gets smaller and says everything once

Branch `refactor/one-small-flexd` in this repo. Needs A4. Card FLEXD-1. Size M. Behaviour stays the same.

## Why

flexd grew from a prototype to 5,700 lines in a few days, package by package. A reader meets five words for
similar things (demand, template, standing demand, device, need), defaults sit in models, configuration,
compose file and guides, and each transport repeats parts of the same action. M1 and M2 add two more ways in.
They should find **one** set of actions to call.

## Start here

- `prototypes/flexd/src/flexd/`, `flexd.yaml.example`, `docs/`, and the `## Outcome` of F4, F6, A1, A4, F2, F5.
- The `simplify` skill, run on the whole package and not only on a diff.

## Steps

1. Write down the vocabulary: device, need, plan. Say for each older word what it is now. `templates` and
   devices do the same thing for a machine: keep `templates` working, build it on devices, call it deprecated.
2. One module with the actions (announce, take a time, report, cancel, register energy, withdraw, list, explain).
   REST, simple API, MQTT and evcc only translate. Checks, errors and wording live in the actions.
3. One place for every setting: name, default, unit, range, one sentence. The example file, the environment names
   and the reference in the docs are generated from it or tested against it.
4. **Start with nothing.** flexd runs with `emhass_url` alone. Every other setting has a default that suits a
   normal house, and flexd says at startup which ones it uses. Values both sides must agree on (step length,
   rounding, time zone) are read from EMHASS where it offers them; otherwise a mismatch is named at startup.
5. Ship ready device types: dishwasher, washing machine, dryer, with typical programs marked as estimates, so that
   `devices: [{type: dishwasher}]` is enough.
6. Remove what nobody uses: dead branches, settings without effect, comments that tell the history of a review
   instead of the reason. Merge helpers that exist twice.

## Keep

- Every public address, topic and file format, or an adapter for it. LesIT1 runs `main` against his house.
- Comments that explain why EMHASS needs something odd.

## Done when

- The test suite passes; tests change only where they touched private names. The compose and evcc runs pass.
- `## Outcome` has lines of source before and after. It is smaller, although the device types came in.
- A test starts flexd with `emhass_url` as the only setting and one device type, and gets a time.
- A test fails when a setting is missing from the reference or has two defaults.
- Files written by the version before are read.

## Outcome

2026-12-25, branch `refactor/one-small-flexd`.

- Source: 6,771 lines before, 6656 after, with three device types, a reference of all settings, the questions to EMHASS and
  a new start when its answer changes among them.
- `python -m pytest -q`: `870 passed, 1 skipped`; `tests/test_real_emhass.py` with EMHASS's own code `6 passed`.
  Existing tests changed where they built parts by hand or patched private names; `tests/parts.py` keeps the old way of
  building them, so what they assert is what they asserted before.
- `tests/test_start.py`: one address and one device type give a time; the reference is compared with the code; no default
  stands a second time in the example; files written by commit `573627c` are read.
- `bash tests/e2e/test_compose_smoke.sh` against `v0.21.0`: `E2E OK`.
- `simplify` on the whole package with four readers, then a review with `gpt-6.3-astra`: 18 findings, all confirmed, 20 of
  23 new tests in `tests/test_q1_review.py` failed before the fixes. The ones that would have hurt: a shortened
  `expires_at` reached MQTT consumers late, `/api/v1/settings` showed keys inside addresses, an MQTT delete left a
  retained value behind, some valid `flexd.yaml` files were refused.
- The simulated evcc run (`tests/e2e/evcc/run.sh run`, 2.5 h), which ended after the merge: charger and plan agree in 327
  of 329 samples while flexd was up. flexd stopped at 16:31 UTC: the next planned slot was charged at 16:45, evcc's
  own planner took over at 17:00, and the car had its 56 % at 17:59, a minute before departure.

What is where now:

| Question | Place |
|---|---|
| What can a client do? | `actions.py`; REST, simple API and MQTT translate, and the words are explained at its top |
| Why was it refused? | `errors.py`, three kinds with their HTTP status |
| Which settings exist? | `config.py`, once; `docs/settings.md`, the environment names and `GET /api/v1/settings` come from it |
| Is this plan the answer? | `plan_check.py` |
| How is a file written? | `storage.py` |

Decisions:

- Templates stay demands. Turning them into runs of a device would change `on` and `setpoint` for everybody who uses
  them. They share the rules and the manager with devices and are marked as deprecated.
- The evcc adapter keeps its own way to register and solve, because evcc waits for the answer to exactly its request. It
  withdraws through the actions.
- EMHASS's settings do not name a time zone (it is a secret there). flexd points out when clock times are used without one.

Left as they are: a time zone whose offset is no multiple of the step (Nepal with 30 minutes) rounds differently in
EMHASS and flexd. The length, rounding and horizon still travel as three values through some constructors.
