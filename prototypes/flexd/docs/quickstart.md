# Quickstart

About 10 minutes from a clean checkout to a running system with one demand scheduled.

## 1. Prerequisites

- Docker and the `docker compose` plugin (Docker Desktop on Windows/macOS, or `docker-ce` +
  `docker-compose-plugin` on Linux).
- Nothing else — the bundle below brings its own EMHASS and (optionally) its own MQTT broker.

## 2. Get the config

```bash
git clone https://github.com/OptimalNothing90/emhass-contributions.git
cd emhass-contributions/prototypes/flexd
cp flexd.yaml.example flexd.yaml
```

Open `flexd.yaml` and work through it top to bottom:

- `emhass_url` — where flexd reaches EMHASS. The compose bundle below sets this via
  `FLEXD_EMHASS_URL`, so leave the file's value as-is unless you're running flexd outside compose.
- `emhass_token` — the EMHASS API token, sent as `Authorization: Bearer`. The compose bundle sets
  it via `FLEXD_EMHASS_TOKEN` from the `.env` file of step 4, so leave it commented out there; set
  it when flexd runs outside compose. Without a token flexd sends no header, which is right for an
  EMHASS that runs without authentication.
- `timestep_min` — **must equal** the `optimization_time_step` in your EMHASS config. flexd
  builds its runtimeparams around this value; a mismatch does not raise an error, it just makes
  the plan wrong. Check `emhass/config_emhass.yaml` (or your EMHASS `config.json`) for the value
  currently in use and copy it here.
- `horizon_steps` — how many timesteps ahead flexd asks EMHASS to plan. 48 steps at a 30-minute
  timestep is a 24 h horizon; adjust together with your EMHASS `optimization_time_step` if you
  change either.
- `timezone` — an IANA name (e.g. `Europe/Berlin`). Used to interpret standing-demand windows
  and trigger-template deadline rules in local time; everything else in flexd is UTC internally.
- `data_dir` — leave as `/data` inside the container; it's where `demands.json`,
  `standing_ledger.json`, `adopted_plan.json` and `last_cycle.json` live
  (see step 7).
- `ts_round` — must match `method_ts_round` in the EMHASS config (default `nearest` in both).
  flexd anchors its timestep grid on the same rounding rule EMHASS applies to the first
  optimization step, so start and end slots line up with the plan EMHASS returns.
- `stale_after_cycles` / `default_ttl_s` — safe to leave at their defaults for a first run.
- `max_demands` (default 32) — registering a new id beyond this many active demands returns
  `409`, so one misbehaving client cannot grow the registry and the optimization without limit.
  `expires_at` is also capped at one year from now on registration.
- `save_debounce_s` (default 5) — refreshes inside this window are written to `demands.json`
  once, together, instead of rewriting the file on every refresh (SD-card hosts). Registrations
  and withdrawals are written immediately.
- `mqtt:` block — only needed if you plan to use MQTT (Home Assistant, ioBroker). Set
  `enabled: true`. The compose bundle sets the host: the bundled Mosquitto of step 4, or your own broker
  through `FLEXD_MQTT_HOST` in `.env`. `host` and `port` in this file count when flexd runs outside compose.
  Loxone and plain REST/agent use don't need MQTT.
- `extra_runtime_params` — advanced escape hatch merged into every EMHASS optim call (e.g.
  `soc_init`). Read once at boot, so only for values that never change. Leave commented out to
  start.
- `runtime_params_provider:` — optional. flexd runs against a stateless EMHASS, so without this
  block every solve sees the same static forecasts. Point `path:` (a file flexd can read) **or**
  `url:` (an HTTP GET) at a JSON object of EMHASS runtime parameters — `pv_power_forecast`,
  `load_power_forecast`, `load_cost_forecast`, `prod_price_forecast`, `soc_init`, anything
  `naive-mpc-optim` accepts — plus a `generated_at` timestamp (ISO 8601 with offset). flexd
  reads the document before every solve and merges it over `extra_runtime_params` (the provider
  wins). Keys flexd sets itself (the deferrable lists, `prediction_horizon`) are dropped with a
  warning, unless `fixed_loads` says that the per-load lists describe loads of yours. If the document is older than `max_age_s` (default 900 s), missing, unreachable or
  not parsable, the cycle is skipped and reported as `stale_inputs` (in `last_cycle.json`, on
  `flexd/plan/state` and from `/simple/status`); the previously adopted plan stays in place and nothing is published
  as fresh. flexd never solves on old data. An external relay that today rebuilds the whole
  EMHASS payload around flexd can be replaced by having it write this one document instead.
  Example document: [`tests/fixtures/runtime_params_provider.json`](../tests/fixtures/runtime_params_provider.json).
  Env overrides: `FLEXD_RUNTIME_PARAMS_PATH`, `FLEXD_RUNTIME_PARAMS_URL`,
  `FLEXD_RUNTIME_PARAMS_MAX_AGE_S`. A relative `path` is taken under `data_dir`.
  Two more checks protect the positional lists, and both report as `stale_inputs` too:
  - **Every list has the length EMHASS expects.** Forecasts are positional (entry *i* is step *i*) and
    have exactly `horizon_steps` entries. Lists per battery (`soc_init`, `battery_availability`) have one
    entry per battery, lists per load one per fixed load (see `fixed_loads`), and a series inside such a
    list again has `horizon_steps` entries. Anything else is refused before it reaches EMHASS, with the
    key and both lengths in the reason. Scalars are not checked. A list that is none of these (per-plant
    PV settings such as `surface_tilt` or `pv_module_model`) does not belong in this document: put it in
    `extra_runtime_params`, which is static and not length-checked.
  - **`first_step_start`, required as soon as the document holds a list over time** (ISO 8601 with offset, same rules as `generated_at`): the
    grid boundary the document was built for. Age alone cannot catch a mid-slot re-solve:
    with a 30-min step and `ts_round: nearest`, a demand change at 12:20 triggers a solve
    whose step 0 is **12:30**, while a relay that rebuilt its document at 12:00 is still well
    inside `max_age_s`. flexd would read every list one step shifted. So
    flexd compares the stamp with the step 0 of the solve about to run and skips on a mismatch, with
    both instants in the reason. If the relay rebuilds on flexd's cycle (`cycle_offset_s` after every boundary,
    plus re-solves after demand changes), stamp the boundary it built for; `ts_round` must be
    the same on both sides. Mind the order at the boundary: the regular cycle fires
    `cycle_offset_s` (default 5 s) after it, and a document the relay has not rewritten by
    then still carries the previous stamp and is skipped, not used shifted. Either write the
    document for the upcoming boundary shortly before it, or set `cycle_offset_s` above the
    relay's write latency.
  The reason for a `stale_inputs` cycle (the age, the mismatched stamp, the wrong list, or the
  HTTP status with up to 500 characters of the response body) is written to `last_cycle.json`
  (`reason`) and published on `flexd/plan/state` (`reason`); `/simple/status` stays a bare
  status word.
- `fixed_loads` / `solve_without_demands` — only when EMHASS also plans loads flexd does not
  manage, or a house battery that needs a plan while nothing is registered. See [Which EMHASS does flexd talk to](../README.md#which-emhass-does-flexd-talk-to).
- `standing_demands:` / `templates:` — both optional and commented out by default. They cover
  recurring daily loads (water heater) and event-triggered appliances (dishwasher) respectively.
  Skip these for the first run; see the [Home Assistant guide](clients/home-assistant.md) for a
  worked `templates:` example once you're past this quickstart.

## 3. EMHASS's own minimum configuration

flexd calls EMHASS's existing `naive-mpc-optim` action — it does not configure EMHASS for you.
For full setup, follow the
[official EMHASS documentation](https://emhass.readthedocs.io/en/latest/). At minimum, EMHASS
itself needs:

- a cost function (`costfun`, e.g. `profit`)
- sensor entity IDs for power/PV/load (or EMHASS's built-in test/mock data, if you just want to
  see the pipeline work end to end before wiring real sensors)
- your location's latitude, longitude, and timezone (for solar forecasting)
- `optimization_time_step` — the value you copied into `flexd.yaml` in step 2

If EMHASS can already produce a plan on its own (check its web UI or `/action/naive-mpc-optim`
directly), you're ready for step 4.

## 4. Start the bundle

EMHASS (v0.18.10 and later) asks every client for an API token. Put one into a `.env` file next to
`docker-compose.yml`; compose hands the same value to EMHASS and to flexd:

```bash
echo "EMHASS_API_TOKEN=$(openssl rand -hex 32)" >> .env
```

EMHASS refuses tokens shorter than 16 characters and the placeholder values from its own
documentation. If you set none, EMHASS generates one and keeps it in its own data folder
(`/data/emhass_api_token` in the `emhass-data` volume). flexd does not mount that volume and cannot
read the file, so every cycle ends as `rejected` until both sides have the same value.
The token also signs you in to the EMHASS web UI. Keep `.env` out of version control.

```bash
docker compose up -d
```

This starts `flexd` and `emhass`. If you need MQTT (Home Assistant, ioBroker), choose two passwords and
add the profile:

```bash
echo "FLEXD_MQTT_PASSWORD=$(openssl rand -hex 16)" >> .env
echo "FLEXD_MQTT_CLIENT_PASSWORD=$(openssl rand -hex 16)" >> .env
docker compose --profile mqtt up -d
```

That starts a Mosquitto broker too. flexd signs in as `flexd`. Your clients sign in as `client` with
the second password; they can read everything and write demands only.

Every port is published on this machine only. **For clients on other machines**, as in every guide under
`docs/clients/`, set `FLEXD_BIND_ADDR=0.0.0.0` (or the host's LAN address). That opens flexd and nothing
else, and everybody in the network can then use it, unless you set `FLEXD_API_TOKEN`. EMHASS and the broker
have their own switches, `FLEXD_EMHASS_BIND_ADDR` and `FLEXD_MQTT_BIND_ADDR`.
**[Who can reach what](exposure.md)** has the table, the token and TLS.

Port numbers on the host are `FLEXD_HOST_PORT` (8321), `FLEXD_EMHASS_HOST_PORT` (5000) and
`FLEXD_MQTT_HOST_PORT` (1883), for example `FLEXD_EMHASS_HOST_PORT=5001 docker compose up -d` when 5000 is taken.

Verify flexd is up:

```bash
curl localhost:8321/healthz
# {"status":"ok","emhass":"ok"}
```

`emhass: "ok"` means flexd can reach EMHASS and EMHASS reports healthy. It says `"down"`
while EMHASS is still starting up (give it a minute), when `emhass_url` is wrong, and on a fresh
EMHASS that has not completed a single optimization yet: EMHASS answers `/healthz` with
`503 degraded` until its first run, so expect `"down"` to turn into `"ok"` after the first
cycle in step 5.

## 5. Register your first demand and read it back

Using the Simple-API (the same call the Loxone guide uses), register a 2000 W load that needs
1000 Wh within the next 4 hours:

```bash
curl -X POST "http://localhost:8321/simple/demands/register?source=e2e&id=e2e-load&power_w=2000&energy_wh=1000&deadline_in_h=4"
```

Register parameters worth knowing beyond `power_w`, `energy_wh` and `deadline_in_h`:

- `modulating` (default `false`): set to `true` only for devices that can run at any power
  between zero and `power_w` (a modulating heat pump, a variable-speed pump). flexd then
  asks EMHASS for a continuous slot and fractional hours. For everything else (the default)
  the device runs at `power_w` or not at all: flexd asks for a semi-continuous slot and
  rounds the remaining energy UP to whole timesteps, so a 1200 Wh / 2000 W dishwasher on a
  30-minute grid is planned as two slots (1000 Wh would be unreachable). Expect
  over-delivery of less than one timestep per run.

flexd runs its solve cycle on a timer, but for a quick check you can trigger one immediately:

```bash
curl -X POST http://localhost:8321/api/v1/cycle
```

Then read the per-demand plan:

```bash
curl http://localhost:8321/api/v1/plan/demands/e2e-load
# {"setpoint_w": ..., "on": ..., "clamped": false, "truncated": false,
#  "unschedulable": false, "state": "ok", "pending": false, "expired": false,
#  "valid_until": "..."}
```

Or the plain-value poll a Loxone Virtual Input would use:

```bash
curl http://localhost:8321/simple/demands/e2e-load/setpoint
```

## 6. Bring your own EMHASS

Already run EMHASS? Name it in `.env` and start flexd alone:

```bash
echo "FLEXD_EMHASS_URL=http://<your-emhass-host>:5000" >> .env
docker compose up -d flexd
```

Give flexd that instance's API token: the value you set there as
`EMHASS_API_TOKEN`, or the generated one (`docker exec <emhass-container> cat
/data/emhass_api_token`; in the Home Assistant add-on, the key icon in the EMHASS web UI). Put it
into `.env` as `EMHASS_API_TOKEN`, or into `flexd.yaml` as `emhass_token`. An older EMHASS, or one
with `EMHASS_API_AUTH_DISABLED=true`, needs no token. flexd reads every plan schema `1.x`; another
major version is rejected with the version in the reason. The `emhass` service in `docker-compose.yml` is only there for
convenience — nothing in flexd requires it specifically.

If that instance already plans a heat pump or another load, set `fixed_loads` first, and let flexd be
the only caller: [Which EMHASS does flexd talk to](../README.md#which-emhass-does-flexd-talk-to).

## 7. Where flexd keeps its state

Everything flexd persists lives under `/data` (the `flexd-data` volume in the compose bundle):

| File | Contents |
|---|---|
| `demands.json` | the active demand registry, plus the ids whose retained MQTT topics still need clearing (written in the same snapshot as the withdrawal, so a crash between a withdraw and the next cycle cannot lose the clear) |
| `standing_ledger.json` | per-day accounting for standing (recurring) demands |
| `adopted_plan.json` | the last plan flexd accepted from EMHASS |
| `last_cycle.json` | a debug crumb written every cycle: timestamp, payload hash, result, and for `stale_inputs` and `rejected` the reason |

If something looks wrong — a setpoint that doesn't match expectations, a demand that seems
stuck — **`last_cycle.json` is the first thing to check**: it tells you whether the last cycle
ran (`ok`), skipped (`skipped`: nothing to solve; `stale_inputs`: the runtime-params provider
document was too old, built for another step, had a list of the wrong length or was unreadable,
with the exact reason in `reason`, see step 2), or failed (`rejected`, `down`). For `rejected`,
`reason` says why: a text starting with `EMHASS API token problem` means that the token is missing,
differs between the two sides, or is one EMHASS cannot use; an unsupported plan schema and a
request EMHASS refused each have their own text.
