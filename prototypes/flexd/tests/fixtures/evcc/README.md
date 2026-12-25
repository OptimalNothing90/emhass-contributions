# evcc optimizer fixtures

Bodies that evcc posted to `OPTIMIZER_URI`, recorded with `tests/e2e/evcc/run.py record`.
All devices, prices and loads are simulated (`tests/e2e/evcc/sim.py`), so there is no
private data in them. `received_at` is the recorder's clock; the request itself carries no
time stamp.

- evcc: `evcc/evcc:nightly.20261222-6565718` (0.322.0-dev, contains evcc-io/evcc#37274),
  level `full`, read-only battery meter, no solar forecast.
- `openapi.yaml`: evcc-io/optimizer at `9f8c9d284be8d46ca61ad22cab6bdab520b7527b` (MIT, copyright
  evcc.io); only trailing blanks removed. Still the newest on 2026-12-25. It has efficiencies per battery
  (`eta_c`, `eta_d`, evcc-io/optimizer#373); the recorded requests are older and do not.

| File | Situation |
|---|---|
| `unplugged.json` | no car; evcc sends the house battery alone |
| `plugged-no-plan.json` | car at 40 %, mode smart, no plan |
| `plan-0700.json` | same car, 80 % by 07:00 |
| `mode-now.json` | same car, mode now, charging |
| `soc-unknown.json` | vehicle without SoC, no plan |
| `soc-unknown-energy-plan.json` | same vehicle, 20 kWh by 07:00 |
