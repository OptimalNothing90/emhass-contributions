# Quickstart

You need Docker with the `docker compose` plugin (Docker Desktop on Windows and macOS). Everything else comes along.

```bash
git clone https://github.com/OptimalNothing90/emhass-contributions.git
cd emhass-contributions/prototypes/flexd
```

## 1. Try it

One command, no settings, no Home Assistant. It starts flexd and an EMHASS of its own with a made-up house: 4 kW
of sun at noon, a battery, a car that needs 10 kWh every day, 400 W all day, and EMHASS's example prices, 0.14 per kWh from 20:24 to 02:54 and from 15:24 to 17:24, and 0.19 at all
other times. It uses the ports 8321 and 5000 and touches no other installation.

```bash
docker compose -f docker-compose.demo.yml up -d --build
```

Open `http://localhost:8321/`. The page has the car, sun, battery and one machine, a dishwasher. Choose "flexd chooses the program", say
that it is loaded and when it has to be ready, and about half a minute later you see which program to choose and when to
start it. The same from a terminal:

```bash
curl -X POST http://localhost:8321/api/v1/devices/dishwasher/announce \
  -H "Content-Type: application/json" -d '{"source": "me", "program": "any", "ready_by": "07:00"}'
curl http://localhost:8321/api/v1/devices/dishwasher/explain
```

`start_at` is `null` with `reason: planning` until the plan is there. flexd chooses between a typical `eco` of four hours and
an `auto` of two and a half, so `07:00` has to be further away than that; after four in the morning, take a later time. Take the demo away again:

```bash
docker compose -f docker-compose.demo.yml down -v
```

## 2. Which EMHASS

flexd needs an EMHASS that can plan your house, and it has to be the only one that calls it.

- **You run one already.** Name it in `.env`, with its API token, and start flexd alone. Go to step 4.

  ```bash
  echo "FLEXD_EMHASS_URL=http://<your-emhass-host>:5000" >> .env
  echo "EMHASS_API_TOKEN=<the token of that EMHASS>" >> .env
  ```

  The token is what you set there as `EMHASS_API_TOKEN`, or the one it made up (`docker exec <emhass-container> cat
  /data/emhass_api_token`; in the Home Assistant add-on, the key icon in the EMHASS web UI). An EMHASS before
  v0.18.10, or one with `EMHASS_API_AUTH_DISABLED=true`, needs none. If it plans a heat pump or another load, set
  `fixed_loads` first: [Which EMHASS does flexd talk to](emhass.md#which-emhass-does-flexd-talk-to).
- **You have none.** The one in the bundle is yours. Go on with step 3.

## 3. An EMHASS for your house

EMHASS reads the consumption of your house from Home Assistant. In `.env`:

```bash
echo "EMHASS_API_TOKEN=$(openssl rand -hex 32)" >> .env
echo "HASS_URL=http://<your-home-assistant>:8123/" >> .env
echo "HASS_TOKEN=<a long-lived access token from your Home Assistant profile>" >> .env
echo "FLEXD_TIMEZONE=Europe/Berlin" >> .env
```

Start EMHASS alone with `docker compose up -d emhass`, open `http://localhost:5000/` and tell EMHASS about your sensors, prices, panels
and battery. Its [documentation](https://emhass.readthedocs.io/en/latest/) explains each field. You are done when its
own button for the MPC optimization gives a plan.

**Without Home Assistant**, something of yours has to hand over the forecasts: [Forecasts from outside](forecasts.md).

EMHASS refuses tokens with fewer than 16 characters. Keep `.env` out of version control.

## 4. Start flexd

```bash
cp flexd.yaml.example flexd.yaml
docker compose up -d --build         # with the EMHASS of the bundle
docker compose up -d --build flexd   # with your own
```

`flexd.yaml` has one machine in it and otherwise nothing you must change: EMHASS tells flexd the length of a step, and
everything else has a default. Now or later:

- [Your machines](devices.md): dishwasher, washing machine, dryer, with their real programs.
- [Clients on other machines](exposure.md): everything is published on this computer only, until you set
  `FLEXD_BIND_ADDR=0.0.0.0`. Read there who can do what then, and set a token.
- [All settings](settings.md) with their defaults.

Is it working? `http://localhost:8321/` says so at the top, or what is wrong and what to do.

```bash
curl http://localhost:8321/healthz
# {"status":"ok","emhass":"ok"}
```

`emhass` stays `down` until EMHASS has planned for the first time.

## 5. Connect the house

| You use | Guide |
|---|---|
| a phone, a tablet on the wall | [The page](page.md) |
| anything that can send an HTTP request or an MQTT message | [Any automation](clients/any-automation.md): two calls |
| Home Assistant, Node-RED, ioBroker, Loxone | [Home Assistant](clients/home-assistant.md), [Node-RED](clients/node-red.md), [ioBroker](clients/iobroker.md), [Loxone](clients/loxone.md) |
| Claude or another agent | [Agents](clients/agents.md) |
| evcc and an electric car | [evcc](evcc.md) |

Home Assistant and ioBroker talk to flexd over MQTT. The bundle has a broker for that:

```bash
echo "FLEXD_MQTT_PASSWORD=$(openssl rand -hex 16)" >> .env
echo "FLEXD_MQTT_CLIENT_PASSWORD=$(openssl rand -hex 16)" >> .env
echo "FLEXD_MQTT_ENABLED=true" >> .env
docker compose --profile mqtt up -d flexd mosquitto
```

flexd signs in as `flexd`, your clients as `client` with the second password.

## Update

```bash
git pull
docker compose up -d --build         # with the EMHASS of the bundle
docker compose up -d --build flexd   # with your own
```

Without `--build` Docker goes on with the old version. What changed is in the [changelog](../CHANGELOG.md). flexd
reads the files of the version before.

## When something is wrong

The page and `GET /api/v1/status` name the problem and what to do. `docker compose logs flexd` has the details. Ports
that are taken: `FLEXD_HOST_PORT` (8321), `FLEXD_EMHASS_HOST_PORT` (5000) and `FLEXD_MQTT_HOST_PORT` (1883) in `.env`.

What flexd remembers lies in the volume `flexd-data`:

| File | Contents |
|---|---|
| `demands.json` | what the house needs now |
| `devices.json` | machines that were added by a client or on the page |
| `learned.json` | what power meters have found out about them |
| `mqtt_devices.json` | the machines a broker may still know |
| `next_programs.json` | the program somebody has chosen for the next load, per machine |
| `program_numbers.json` | the numbers of the programs for Loxone; without it they may change |
| `links.json` | the [links](page.md#a-link-for-each-view) you have made, without their keys |
| `standing_ledger.json` | what needs that return daily have had today |
| `adopted_plan.json` | the last plan, with the machines' start times |
| `emhass.json` | the step length and rounding EMHASS named last |
| `last_cycle.json` | how the last cycle ended, and why |
