# S1: public skills match v0.21.0

Branch `fix/skills-emhass-v0210` in this repo. No card. Size M, mostly mechanical.

## Why

The published plugin gives wrong answers on a current EMHASS. The validator reports seven errors on
EMHASS's own default configuration, the plan explainer cannot log in, and the log scanner looks for
messages that no longer exist.

## Start here

- `audits/2026-12-22-flexd-compat-v0210.md`, section 6: every finding with file and line.
- `skills/README.md` (test and lint commands), `skills/CHANGELOG.md`.
- Sources to copy from: `upstream/src/emhass/static/data/param_definitions.json`,
  `runtime_params.json`, `upstream/src/emhass/data/config_defaults.json`, `associations.csv`.

## Steps

1. Bundle the v0.21.0 schema files, keep v0.18.6 selectable, and make v0.21.0 the default.
2. Validator: scalar values are valid for the inverter list keys and
   `battery_self_discharge_power`; add `deferrable_power_change_cost` to the per-load keys; check
   `PARAM_BOUNDS`.
3. Plan explainer: token from an option or environment variable, accept `Optimal (Incumbent)`, use
   `step_duration_seconds` for energy when present.
4. Log scanner: replace the dead patterns, add signatures for failed authentication, refused host
   or origin, and the 429 for a second run. Quote the logger strings from the source.
5. PR readiness: compare the quoted upstream `AGENTS.md` section with v0.21.0.
6. Changelog, version, and the version statements in `README.md` and each `SKILL.md`.

## Done when

- `validate_config.py upstream/src/emhass/data/config_defaults.json` reports 0 errors and 0 unknown
  keys.
- `python -m pytest skills/tests -q` passes, with a test that runs the validator on the bundled
  defaults.
- A test fails when a scanner pattern does not occur in the `upstream/` source. It is skipped when the
  submodule is not checked out, and `.github/workflows/skills-tests.yml` checks it out.
- `grep -rn "0\.18\.6" skills` lists only the older schema bundle and the changelog.

## Outcome

2026-12-25, plugin `emhass-skills` 0.2.0 (`b3df431`, `680f747`, `2c7a276`).

- Validator on the `upstream/` defaults: `OK: 0 error(s), 0 warning(s), 5 info` (the five are
  null-valued keys; no unknown key).
- `python -m pytest skills/tests -q`: `168 passed`. It includes a run of the validator on the bundled
  v0.21.0 defaults.
- Scanner drift test: failed on the four dead patterns before the fix, passes now. Without the
  submodule: `SKIPPED ... upstream/ submodule is not checked out`. The workflow checks it out.
- `grep -rn "0\.18\.6" skills`: only `skills/CHANGELOG.md` lines (the old bundle has no match inside
  its files).
- `AGENTS.md` is identical at v0.18.6 and v0.21.0. The quote gained its one dropped sentence.

Added beyond the steps, after a review of the diff: checks for `number_of_inverters` above 1, the
range of `number_of_batteries`, and crashes on odd input (NaN timestamp, string time step, a legacy
YAML section that is no mapping).

Not run: any script against a running EMHASS. Messages, token handling and rules come from reading
`upstream/` and from the tests.

Left as they were before this package, all minor: two legacy YAML names that map to one key are not
reported, a rejected select value is printed back in the finding, and the plan explainer reads a
power value given as a string as 0.
