# Changelog — emhass-skills plugin

All notable changes to the `skills/` plugin. Versioning follows the plugin's
`version` in `.claude-plugin/plugin.json`, independent of the EMHASS release the
bundled schema files come from.

## 0.2.0 — 2026-12-25

Matches EMHASS v0.21.0.

- `emhass-config-validate`: v0.21.0 schema bundled and default; `--emhass-version 0.18.6`
  selects the older copy. A single value is accepted for the inverter settings and
  `battery_self_discharge_power` (v0.21.0 defaults no longer raise errors).
  `deferrable_power_change_cost` is checked as a per-load list. New checks: range limits
  and `number_of_inverters` > 1.
- `emhass-plan-explain`: sends the API token (`EMHASS_API_TOKEN` or `--token`), accepts
  `Optimal (Incumbent)`, uses `step_duration_seconds` for energies.
- `emhass-anomaly`: replaced messages that no longer exist; new classes `auth_failed`,
  `auth_unusable`, `host_refused`, `busy_429`. A test now checks every pattern against the
  EMHASS source.
- `emhass-pr-readiness`: quote and checklist compared with `AGENTS.md` v0.21.0.

## 0.1.0 — 2026-10-17

First public release. All scripts are stdlib Python 3.10+ and work against a vanilla
EMHASS v0.18.6 install through its public surfaces only (`GET /api/v1/plan`,
`GET /api/v1/last-run`, `GET /healthz`, `action_logs.txt`, the schema files under
`src/emhass/static/data` and `src/emhass/data`).

- `emhass-config-validate`: `validate_config.py` checks config.json / config.yaml and
  runtime params against `param_definitions.json`, `runtime_params.json`,
  `config_defaults.json`, `associations.csv` (v0.18.6 copies bundled). Unknown and legacy
  keys, input types, select options, per-load and per-battery array lengths, SOC
  fractions, hybrid-inverter zero AC max (#875), semi-continuous operating hours, window
  sanity, runtime forecasts with NaN, `prediction_horizon` minimum.
- `emhass-plan-explain`: `explain_plan.py` summarises `/api/v1/plan` (+ `/api/v1/last-run`,
  config.json) per deferrable load and battery, with cheapest-hours reasoning and window
  clamping.
- `emhass-anomaly`: `scan_logs.py` classifies the v0.18.6 failure signatures in
  `action_logs.txt` / `logger_emhass.log` with counts, first/last position and a hint.
- `emhass-pr-readiness`: checklist quoting upstream `AGENTS.md`, plus `pr_readiness.sh`
  and `check_param_definitions.py` for the mechanical pre-PR checks in a fork checkout.
- Plugin manifest (`skills/.claude-plugin/plugin.json`) and repo-root marketplace
  (`.claude-plugin/marketplace.json`); 106 pytest cases under `skills/tests/`.
