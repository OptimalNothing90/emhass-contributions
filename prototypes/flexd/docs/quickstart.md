# Quickstart

You need Docker with `docker compose` on the computer that will run flexd: a PC, a mini PC or a NAS with a 64-bit system, amd64 or arm64.
The commands below use Bash. Nothing has to be cloned or built.
Open the links **on that computer**. On a headless server, forward the port over SSH (for the demo `ssh -L 8322:127.0.0.1:8322 user@server`, later the same with 8321 for flexd and 5000 for EMHASS).

On Unraid without Compose see [flexd on Unraid](unraid.md).

## Get the files

Seven small files into a folder of their own. Keep the folder's name `flexd`: Docker names the volumes after it.

```bash
mkdir -p flexd/mosquitto && cd flexd
files=https://raw.githubusercontent.com/OptimalNothing90/emhass-contributions/main/prototypes/flexd
for f in docker-compose.yml flexd.yaml.example mosquitto/mosquitto.conf mosquitto/acl \
         docker-compose.demo.yml flexd.demo.yaml demo_forecast.py; do
  curl -fsSL "$files/$f" -o "$f"
done
```

The image is `ghcr.io/optimalnothing90/flexd`; Docker downloads it when it first needs it. If Docker says it may not pull it, or you want to build it yourself, see [below](#build-it-yourself).

## 1. Try it

No accounts, sensors or settings. The first start downloads flexd and EMHASS, about half a gigabyte.

```bash
docker compose -p flexd-demo -f docker-compose.demo.yml up -d
```

1. Open [Today](http://localhost:8322/). If the page is still starting, give EMHASS a minute.
   Under **House** you should see the plan for a simulated car, solar panels and a battery. The clock is Berlin time.
   A German browser gets the page in German; the button at the top changes it.
2. On **Today**, open **Something else** at the dishwasher and select **flexd chooses the program**. Leave **Ready by** empty.
   Press **Loaded, I choose the time**: flexd proposes a start and you decide. (**Loaded, use flexd's time**, the button in
   sight, takes its first one without asking.) No appliance is connected.
3. Look for a program and a best start. **Why then?**, again under **Something else**, compares it with starting now. Starting
   now can win, also when a later time is a little cheaper: [waiting has to be worth it](devices.md#waiting-has-to-be-worth-it).
   Press **Cancel this load** to try again.

Or, instead of step 2, try the same from a terminal. If the first response still says `planning`, repeat just the GET.

```bash
curl -fsS -X POST http://localhost:8322/api/v1/devices/dishwasher/announce \
  -H "Content-Type: application/json" -d '{"source":"me","program":"any","wait_s":60}'
curl -fsS http://localhost:8322/api/v1/devices/dishwasher/explain
```

Only the demo page and API are exposed on loopback. If 8322 is taken, `export FLEXD_DEMO_PORT=18322` before starting and use that port.
When something is wrong, look at the log:

```bash
docker compose -p flexd-demo -f docker-compose.demo.yml logs --tail 30
```

The log's `no configuration from EMHASS` at the start only says that EMHASS was not up yet.

When you have seen enough, this **removes the demo** with all it holds (the downloaded images stay):

```bash
docker compose -p flexd-demo -f docker-compose.demo.yml down -v
```

## 2. Choose who asks EMHASS

For a real house you need **one working EMHASS, and only one that asks it for plans** (the caller): your own automation, or flexd. EMHASS keeps only the last plan.
If you are unsure who uses it, stay with the demo. Even a trial load on the real server can replace the plan other automations read.

Copy `flexd.yaml.example` to `flexd.yaml` **once**. Create a private plain text file named `.env` beside it.
Set `FLEXD_TIMEZONE=Europe/Berlin` there, substituting your house's time zone. Match EMHASS.
Use a text editor for secrets. Keep both files out of version control and support requests.

### You already run EMHASS

Add these lines to `.env`, replacing both values. Use an address reachable **from the flexd container**.
`localhost` there means flexd itself. On Docker Desktop the host is `host.docker.internal`.

```dotenv
FLEXD_EMHASS_URL=http://<your-emhass-host>:5000
EMHASS_API_TOKEN=<the existing EMHASS API token>
```

For the Home Assistant add-on look for the key icon in EMHASS. Otherwise use the configured token or the generated one in
`/data/emhass_api_token` inside EMHASS. Compose passes it to flexd as `FLEXD_EMHASS_TOKEN`.

- **An automation already asks EMHASS for plans** (`naive-mpc-optim`). Leave `fixed_loads`, `extra_runtime_params` and `runtime_params_provider` out of `flexd.yaml`.
  Start only flexd in step 4. **Before adding any needs**, follow [one address](one-address.md) and verify your automation's requests arrive and your existing sensors still work.
  If that route does not fit, use a separate EMHASS for testing.
- **flexd will make the requests itself.** Check [fixed loads](emhass.md#which-emhass-does-flexd-talk-to) first.
  If EMHASS already plans hot water or heating, copy those settings before starting or they can disappear from the plan.
  Make sure no other caller is active.

Skip to step 4.

## 3. An EMHASS for your house

**Only for a new EMHASS.** Generate a fresh random token for it (for example with `openssl rand -hex 32`) and add
it to `.env`:

```dotenv
EMHASS_API_TOKEN=<random token, at least 16 characters>
```

With Home Assistant, add its address and a long-lived access token from your profile there, too:

```dotenv
HASS_URL=http://<your-home-assistant>:8123/
HASS_TOKEN=<Home Assistant long-lived access token>
```

```bash
docker volume create flexd_emhass-config   # once: keeps what you save on EMHASS's pages
docker compose up -d emhass
```

`flexd` in this name is the name of the Compose project, which is that of the folder. With another one Docker says which volume it misses; create that one.

Open [EMHASS](http://localhost:5000/), sign in with its API token and [configure](https://emhass.readthedocs.io/en/latest/)
your load and solar sensors, prices and battery. Save the settings. **Get a plan with EMHASS's own MPC button first** (MPC: the plan for the next hours that is made anew every few minutes).
Check that the prices and power values resemble your house. If this fails, inspect `docker compose logs emhass` before adding flexd.

**Without Home Assistant**, you need a forecast source of your own. A Miniserver alone does not provide the inputs.
Use [forecasts from outside](forecasts.md) with EMHASS and verify the first plan against those inputs.

## 4. Start flexd

Run **one** command for your setup. Use the same command after changing `.env`.

| Setup | Command |
|---|---|
| Existing EMHASS | `docker compose up -d flexd` |
| New EMHASS from step 3 | `docker compose up -d emhass flexd` |

Open [flexd](http://localhost:8321/) and check **Is it working?**. Fix any warning first. A reachable EMHASS with no plan yet is normal.
`/healthz` is for container checks. It can say `down` before the first plan. [Status](http://localhost:8321/api/v1/status) distinguishes `no-run` from `down`.

1. On **Today**, press **Add the first machine**. Start with one dishwasher.
   Give it a name, compare program durations with the machine and save. Return to **Today**. Machines you put in `flexd.yaml` can only be changed there.
2. With the dishwasher loaded, open **Something else** and select a program. Set **Ready by** far enough ahead for it to finish, for example eight hours from now.
   Press **Loaded, I choose the time**. Look for a start, a finish and a new plan under **Is it working?**.
3. You set the timer at the machine. Only then press **I have set the timer**. If you started it yourself, report that instead.
   Cancelling in flexd never cancels a real timer.

## 5. Connect the house

For the first week, keep starting the machine yourself. Compare several suggested times, the actual duration
and what **Why then?** says waiting saves. A flat tariff without solar may give little reason to wait.
If the times fit, add one way to report a start or receive a reminder. Pick one route per machine.

| What you want | Next step |
|---|---|
| A phone or wall display | [Give each view its own link](page.md#a-link-for-each-view) |
| Home Assistant buttons and messages | [MQTT discovery](clients/home-assistant.md) or [REST without a broker](clients/home-assistant.md#machines-without-mqtt) |
| Loxone | [Download the two templates](clients/loxone.md) and check a read before using a button |
| Other clients | [HTTP or MQTT](clients/any-automation.md), [Node-RED](clients/node-red.md), [ioBroker](clients/iobroker.md), [agents](clients/agents.md) |
| evcc | [Check the prerequisites](evcc.md#before-you-begin) before enabling the experimental optimizer |

**Dryers** need someone home and awake for the whole run. Keep the night quiet, set [attendance times](devices.md)
and mark absences under **Today is different**. A schedule cannot verify presence. Start a dryer in person only.

### Reach flexd from another device

By default the ports are local. For HTTP on a trusted LAN set `FLEXD_API_TOKEN` to a separate random token,
`FLEXD_API_TOKEN_FOR_READS=true` and `FLEXD_BIND_ADDR` to the server's LAN address in `.env`. Reapply step 4.
Use that address instead of localhost. [Read about exposure](exposure.md) first, especially the separate EMHASS
token under `/emhass/`. Never expose an unauthenticated EMHASS this way.

### MQTT

If Home Assistant already uses a broker, use **that broker**. Add `FLEXD_MQTT_ENABLED=true`, `FLEXD_MQTT_HOST`,
`FLEXD_MQTT_USERNAME` and `FLEXD_MQTT_PASSWORD` to `.env` and reapply step 4. Set `FLEXD_MQTT_PORT` if it differs from 1883.

For the bundled broker instead, set `FLEXD_MQTT_ENABLED=true` and two different random passwords in `.env`,
`FLEXD_MQTT_PASSWORD` and `FLEXD_MQTT_CLIENT_PASSWORD`. Set `FLEXD_MQTT_BIND_ADDR` to the server's LAN address
if clients are on another machine. Leave the HTTP ports local if you need only MQTT.

```bash
docker compose --profile mqtt up -d flexd mosquitto
```

Home Assistant signs in as `client` with the second password. Check that the machine appears and its state changes when you announce a load.

## Update

Read the [changelog](../CHANGELOG.md) first. In the `flexd` folder, keep a copy of what flexd knows, fetch the files and the image, and start again:

```bash
docker compose stop flexd
docker compose cp flexd:/data ./flexd-data-$(date +%F-%H%M)
```

Run the [download commands](#get-the-files) again from the folder above `flexd`. They replace `docker-compose.yml` and the broker's rules, never your `.env` or `flexd.yaml`.
If you have changed those two files yourself, keep your copy and compare.

```bash
docker compose pull flexd
docker compose up -d flexd
```

With the EMHASS of the bundle add `emhass` to the second command, with the bundled broker `--profile mqtt` before `up` and `mosquitto` after it.
Check your machines and the next plan before you connect clients again.

**Installed from a clone:** stay in that folder, so that the volumes stay attached. `git pull --ff-only` takes the place of the download, then the two commands above.

### What happens to your data

Everything flexd knows is in the volume `flexd-data`: machines, links, program numbers, what it has learned, needs that wait or run, the plan and who asks for it. Your settings are in `.env` and `flexd.yaml`
beside the compose file, those of the bundled EMHASS in `emhass-config`. An update keeps all of it, and a new version reads the files of the one before.
Going back is not always that easy: what only the newer version knows is lost, and the [changelog](../CHANGELOG.md) says what, at its top. **Never use `down -v` on the real installation.**

### Back to the version before

Name it in `.env` and start again:

```dotenv
FLEXD_VERSION=0.9.1
```

```bash
docker compose up -d flexd
```

Take the line out again to follow the newest one. Versions before 0.9.1 have no image. If you came from a clone, go back in that folder:
`git checkout flexd-v0.9.0`, then `docker compose up -d --build flexd` (with the bundled EMHASS add `emhass`), and `git checkout main` when you move forward again.

To put a copy of the data back, with flexd stopped, and hand the files to the user flexd runs as:

```bash
docker compose stop flexd
docker compose cp ./flexd-data-<date>/. flexd:/data
docker compose run --rm --no-deps --user 0 flexd sh -c 'chown -R 1000:1000 /data'
docker compose start flexd
```

### Once, from a version before 0.8.0, with the EMHASS of the bundle

Until 0.7.1 the settings you saved in EMHASS were inside its container, and were gone with it. From 0.8.0 on they are in a volume of their own.
**`external volume "flexd_emhass-config" not found` means that this step is missing.** Nothing has been changed then, and the old EMHASS still has its settings.

```bash
docker compose cp emhass:/share/config.json ~/emhass-before-update.json
```

"Could not find the file" means that nothing was ever saved there; leave out the commands with that file. For any other error stop here. Otherwise go on:

```bash
docker compose stop flexd
docker volume create flexd_emhass-config
docker compose up -d emhass
docker compose cp ~/emhass-before-update.json emhass:/share/config.json
docker compose restart emhass
docker compose up -d
```

Look at the settings on EMHASS's page, and keep the file until they are right.

## Remove it

1. Give your automations their old address back ([one address](one-address.md#how-to-go-back)), and switch off those that follow flexd.
2. With Home Assistant over your own broker: take its machines out of Home Assistant first. Set `mqtt: {discovery_prefix: ""}` in `flexd.yaml` and start flexd once more. If you had a prefix of your own there, delete the machines on flexd's page instead, while it still runs.
3. In the `flexd` folder:

```bash
docker compose --profile mqtt down
```

Your data is still there, and `docker compose up -d` brings everything back. To delete it for good, machines, what flexd has learned and EMHASS's saved settings:

```bash
docker compose --profile mqtt down -v --rmi all
docker volume rm flexd_emhass-config
```

Then delete the folder. The demo has its own command, [above](#1-try-it).

## Build it yourself

For a change of your own, or without the published image. It needs Git.

```bash
git clone https://github.com/OptimalNothing90/emhass-contributions.git flexd-source
cd flexd-source/prototypes/flexd
docker compose up -d --build
```

The same `--build` works for the demo. The folder is called `flexd` too, so this takes the same volumes.

## When something is wrong

Check `docker compose ps` and `docker compose logs --tail 50 flexd`. If a port is taken, change `FLEXD_HOST_PORT` (8321),
`FLEXD_EMHASS_HOST_PORT` (5000) or `FLEXD_MQTT_HOST_PORT` (1883) in `.env`. Leave internal ports alone.
If the config mount fails, check that `flexd.yaml` is a file, not a directory.

The `flexd-data` volume holds machines, links, program numbers, learning history, current needs, caller and plan state.
Back up the whole volume with flexd stopped. The bundled EMHASS uses `emhass-data` and `emhass-config`.
