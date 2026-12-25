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

Open `flexd.yaml` and set `timezone`. That is all it needs: EMHASS tells flexd the length of a step and how plans
begin, and everything else has a default.

- [Settings](settings.md) lists every setting with its default and its environment name.
- [Machines with a program](devices.md): dishwasher, washing machine, dryer.
- [Forecasts from outside](forecasts.md), if something of yours computes prices, sun or load.
- `fixed_loads`, only when EMHASS also plans loads without flexd:
  [Which EMHASS does flexd talk to](../README.md#which-emhass-does-flexd-talk-to).

## 3. EMHASS's own minimum configuration

flexd calls EMHASS's existing `naive-mpc-optim` action — it does not configure EMHASS for you.
For full setup, follow the
[official EMHASS documentation](https://emhass.readthedocs.io/en/latest/). At minimum, EMHASS
itself needs:

- a cost function (`costfun`, e.g. `profit`)
- sensor entity IDs for power/PV/load (or EMHASS's built-in test/mock data, if you just want to
  see the pipeline work end to end before wiring real sensors)
- your location's latitude, longitude, and timezone (for solar forecasting)
- `optimization_time_step`: any length that divides an hour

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
| `devices.json` | the machines clients have added |
| `standing_ledger.json` | per-day accounting for standing (recurring) demands |
| `adopted_plan.json` | the last plan flexd accepted from EMHASS, with the machines' start times |
| `emhass.json` | the step length and rounding EMHASS named last, for a start while it is away |
| `last_cycle.json` | a debug crumb written every cycle: timestamp, payload hash, result, and for `stale_inputs` and `rejected` the reason |

If something looks wrong — a setpoint that doesn't match expectations, a demand that seems
stuck — **`last_cycle.json` is the first thing to check**: it tells you whether the last cycle
ran (`ok`), skipped (`skipped`: nothing to solve; `stale_inputs`: the runtime-params provider
document was too old, built for another step, had a list of the wrong length or was unreadable,
with the exact reason in `reason`, see [forecasts](forecasts.md)), or failed (`rejected`, `down`). For `rejected`,
`reason` says why: a text starting with `EMHASS API token problem` means that the token is missing,
differs between the two sides, or is one EMHASS cannot use; an unsupported plan schema and a
request EMHASS refused each have their own text.
