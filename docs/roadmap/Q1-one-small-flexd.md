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
