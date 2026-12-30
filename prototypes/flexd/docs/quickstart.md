# Quickstart: EMHASS with flexd in front

One Compose file brings both. Whatever wants a plan asks flexd, flexd adds your car and your machines, and EMHASS is asked once.

You need Docker with `docker compose` on a 64-bit computer (amd64 or arm64). EMHASS needs to know your solar power, your consumption and your electricity price; with Home Assistant it reads them there.
The commands are for Bash. Run them on the computer that will run flexd.

**Already run EMHASS?** Do not install a second one: [put flexd beside it](install.md#you-already-run-emhass).
**Only want to look?** The [demo](install.md#try-it-the-demo) needs no settings.

## 1. Get the files

```bash
mkdir -p flexd/mosquitto && cd flexd
files=https://raw.githubusercontent.com/OptimalNothing90/emhass-contributions/main/prototypes/flexd
for f in docker-compose.yml flexd.yaml.example mosquitto/mosquitto.conf mosquitto/acl \
         docker-compose.demo.yml flexd.demo.yaml demo_forecast.py; do
  curl -fsSL "$files/$f" -o "$f"
done
```

Keep the folder's name `flexd`: Docker names the volumes after it.

## 2. Write the settings

This makes a token for EMHASS. Put your own time zone in the place of `Europe/Berlin`.

```bash
[ -e flexd.yaml ] || cp flexd.yaml.example flexd.yaml
[ -e .env ] || printf 'EMHASS_API_TOKEN=%s\nFLEXD_TIMEZONE=Europe/Berlin\n' "$(openssl rand -hex 32)" > .env
```

With Home Assistant, open `.env` and add its address and a long-lived access token from your profile there.
The address has to work from inside a container, so not `localhost`.

```dotenv
HASS_URL=http://<your-home-assistant>:8123/
HASS_TOKEN=<long-lived access token>
```

## 3. Start

```bash
docker volume create flexd_emhass-config
docker compose up -d
```

The first start downloads about half a gigabyte.

## 4. Set up EMHASS, once

Open [EMHASS's sign-in page](http://localhost:5000/login) and enter the token that `grep EMHASS_API_TOKEN .env` shows.
Behind the gear enter your solar and load sensors, your prices and your battery ([how](https://emhass.readthedocs.io/en/latest/)) and save.
Back on the start page switch to **Advanced** and press **MPC Optimization**, the plan for the next hours.
When that plan looks like your house, open [flexd](http://localhost:8321/) and check **Is it working?**.

Without Home Assistant, something of yours has to deliver the [forecasts](forecasts.md).
On a server without a screen, reach both pages with `ssh -L 5000:127.0.0.1:5000 -L 8321:127.0.0.1:8321 user@server`.

## Connect

Both pages answer on this computer only. For anything on another one, a phone included, open flexd to your network with a token of its own, once. Never open it to the internet ([who can reach what](exposure.md)).

```bash
printf 'FLEXD_BIND_ADDR=0.0.0.0\nFLEXD_API_TOKEN=%s\nFLEXD_API_TOKEN_FOR_READS=true\n' "$(openssl rand -hex 32)" >> .env
docker compose up -d
```

### Your automation: one address

If an automation asks EMHASS for plans, give it `http://<flexd-host>:8321/emhass` where it had `http://<emhass-host>:5000`, and a timeout of 180 seconds.
The token at this address is EMHASS's, `EMHASS_API_TOKEN` in `.env`. [More](one-address.md).

### evcc: watch first

Add `FLEXD_EVCC_OPTIMIZER_ENABLED=true` to `.env`, run `docker compose up -d`, and set EMHASS's `optimization_time_step` to 15 minutes.
Give evcc the environment variable `OPTIMIZER_URI=http://evcc:<FLEXD_API_TOKEN>@<flexd-host>:8321`, switch on *Experimental* and *Optimizer*, and leave *Automatic control* off:
evcc charges as before and flexd shows what it would do. Without a sponsor token your evcc has to contain [evcc-io/evcc#37274](https://github.com/evcc-io/evcc/pull/37274).
Read [the evcc guide](evcc.md) before you let flexd decide.

### Your machines

On flexd's page press **Add the first machine**. With the machine loaded press **Loaded, use flexd's time** and set the machine's timer to what the card says.
Buttons and messages: [Home Assistant](clients/home-assistant.md), [Loxone](clients/loxone.md), [anything with HTTP or MQTT](clients/any-automation.md).

## More

[Update](install.md#update), [go back](install.md#back-to-the-version-before), [remove](install.md#remove-it), [MQTT](install.md#mqtt), [build it yourself](install.md#build-it-yourself), [when something is wrong](install.md#when-something-is-wrong).
