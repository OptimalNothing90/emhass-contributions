# Install in detail, update and remove

The short way, with an EMHASS of its own, is the [quickstart](quickstart.md). This page has the demo, the other setups and what comes later.
On Unraid without Compose see [flexd on Unraid](unraid.md).

## Try it: the demo

No accounts, sensors or settings. In the folder with the [files](quickstart.md#1-get-the-files); the first start downloads flexd and EMHASS, about half a gigabyte.
On a server without a screen reach the page with `ssh -L 8322:127.0.0.1:8322 user@server`.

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

## You already run EMHASS

Before that, settle who asks EMHASS. You need **one working EMHASS, and only one that asks it for plans**: your own automation, or flexd. EMHASS keeps only the last plan.
If you are unsure who uses it, stay with the demo. Even a trial load on the real server can replace the plan other automations read.

Get the [files](quickstart.md#1-get-the-files) and make your settings file:

```bash
[ -e flexd.yaml ] || cp flexd.yaml.example flexd.yaml
```

Create a plain text file named `.env` beside it, with your time zone, EMHASS's address and its token. Use an address reachable
**from the flexd container**: `localhost` there means flexd itself, and on Docker Desktop the host is `host.docker.internal`.
Keep both files out of version control and support requests.

```dotenv
FLEXD_TIMEZONE=Europe/Berlin
FLEXD_EMHASS_URL=http://<your-emhass-host>:5000
EMHASS_API_TOKEN=<the existing EMHASS API token>
```

For the Home Assistant add-on look for the key icon in EMHASS. Otherwise use the configured token or the generated one in
`/data/emhass_api_token` inside EMHASS. Compose passes it to flexd as `FLEXD_EMHASS_TOKEN`.

- **An automation already asks EMHASS for plans** (`naive-mpc-optim`). Leave `fixed_loads`, `extra_runtime_params` and `runtime_params_provider` out of `flexd.yaml`.
  **Before adding any needs**, follow [one address](one-address.md) and verify your automation's requests arrive and your existing sensors still work.
  If that route does not fit, use a separate EMHASS for testing.
- **flexd will make the requests itself.** Check [fixed loads](emhass.md#which-emhass-does-flexd-talk-to) first.
  If EMHASS already plans hot water or heating, copy those settings before starting or they can disappear from the plan.
  Make sure no other caller is active.

Then `docker compose up -d flexd`, and go on with [the first check](#the-first-check).

## The first check

Open [flexd](http://localhost:8321/) and check **Is it working?**. Fix any warning first. A reachable EMHASS with no plan yet is normal.
`/healthz` is for container checks. It can say `down` before the first plan. [Status](http://localhost:8321/api/v1/status) distinguishes `no-run` from `down`.

1. On **Today**, press **Add the first machine**. Start with one dishwasher.
   Give it a name, compare program durations with the machine and save. Return to **Today**. Machines you put in `flexd.yaml` can only be changed there.
2. With the dishwasher loaded, open **Something else**, select a program and set **Ready by** far enough ahead for it to finish, for example
   eight hours from now. Press **Loaded, I choose the time**. Look for a start, a finish and a new plan under **Is it working?**.
3. You set the timer at the machine. Only then press **I have set the timer**. If you started it yourself, report that instead.
   Cancelling in flexd never cancels a real timer.

## After the first week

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

## MQTT

If Home Assistant already uses a broker, use **that broker**. Add `FLEXD_MQTT_ENABLED=true`, `FLEXD_MQTT_HOST`,
`FLEXD_MQTT_USERNAME` and `FLEXD_MQTT_PASSWORD` to `.env` and run the same `docker compose up` command again. Set `FLEXD_MQTT_PORT` if it differs from 1883.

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

Run the [download commands](quickstart.md#1-get-the-files) again from the folder above `flexd`. They replace `docker-compose.yml` and the broker's rules, never your `.env` or `flexd.yaml`.
If you have changed those two files yourself, keep your copy and compare.

```bash
docker compose pull flexd
docker compose up -d flexd
```

With the EMHASS of the bundle add `emhass` to the second command. With the bundled broker use these two instead, so that the broker is renewed too:

```bash
docker compose --profile mqtt pull flexd mosquitto
docker compose --profile mqtt up -d flexd mosquitto
```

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
docker compose run --rm --no-deps --user 0 --cap-add CHOWN --cap-add DAC_OVERRIDE flexd sh -c 'chown -R 1000:1000 /data'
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

Then delete the folder. The demo has its own command, [above](#try-it-the-demo).

## Build it yourself

For a change of your own, or without the published image. It needs Git.

```bash
git clone https://github.com/OptimalNothing90/emhass-contributions.git flexd-source
cd flexd-source/prototypes/flexd
```

Do steps [2](quickstart.md#2-write-the-settings) and [3](quickstart.md#3-start) of the quickstart there, with `--build` at the end of `docker compose up -d`.

The same `--build` works for the demo. The folder is called `flexd` too, so this takes the same volumes.

## When something is wrong

Check `docker compose ps` and `docker compose logs --tail 50 flexd`. If a port is taken, change `FLEXD_HOST_PORT` (8321),
`FLEXD_EMHASS_HOST_PORT` (5000) or `FLEXD_MQTT_HOST_PORT` (1883) in `.env`. Leave internal ports alone.
If the config mount fails, check that `flexd.yaml` is a file, not a directory.

The `flexd-data` volume holds machines, links, program numbers, learning history, current needs, caller and plan state.
Back up the whole volume with flexd stopped. The bundled EMHASS uses `emhass-data` and `emhass-config`.
