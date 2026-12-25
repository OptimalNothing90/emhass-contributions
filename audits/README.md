# audits/

Schema and plan-output audits against the upstream EMHASS source pinned in `../upstream/`.

## Files

- `2026-04-28-param-definitions.md` — input-side schema audit (param_definitions.json vs config_defaults.json vs utils.treat_runtimeparams). Source for board cards AC-2, AC-2a, AC-2b, AC-2-fix.
- `2026-04-28-plan-output.md` — output-side schema audit (the 5 _publish_* helpers in command_line.py). Source for board card AC-1.
- `2026-12-22-ev-gap-v0210.md` — EV requirements against EMHASS v0.21.0: what is covered, payload sketches, gaps, outdated lines in our own documents.
- `2026-12-22-ev-model-choice.md` — the car as deferrable load or as second battery, measured on v0.21.0. Script and table in `ev-model/`.
- `2026-12-22-evcc-optimizer-backend.md` — flexd as evcc's optimizer server: mapping, simulated run, verdict. Log in `evcc-optimizer-backend/`.
- `2026-12-22-evcc-0321-delta.md` — evcc 0.317.1 to 0.321.1: optimizer control, handover interfaces, breaking changes.
- `2026-12-22-flexd-compat-v0210.md` — flexd and the public skills against EMHASS v0.21.0.
- `2026-12-25-appliance-model.md` — dishwasher, washer, dryer: which EMHASS model fits, what flexd lacks, how such machines can be started.
- `2026-12-25-family-week.md` — flexd 0.2.0 in a simulated family week: what holds, what breaks, what it saves.
- `reproducer.py` — re-runs both audits against the current submodule pin. (Pending — TODO Task: port from loxonesmarthome session output.)

## Reproducing an audit

```bash
cd ..
git submodule update --init --recursive
python audits/reproducer.py
```

The reproducer reads from `upstream/` so the pin determines what's audited. Each audit file documents the upstream commit it reflects.

## Adding a new audit

1. Re-run the reproducer to refresh outputs.
2. Save with a date-prefixed filename (e.g. `2026-06-15-param-definitions.md`).
3. Old files stay for history — never overwrite past audits.
