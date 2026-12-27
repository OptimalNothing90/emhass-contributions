# Quickstart

You need Git and Docker with `docker compose` on the computer that will run flexd. The commands below use Bash.
Open the links **on that computer**. On a headless server, forward the port over SSH (for the demo `ssh -L 8322:127.0.0.1:8322 user@server`, later the same with 8321 for flexd and 5000 for EMHASS).

```bash
git clone https://github.com/OptimalNothing90/emhass-contributions.git
cd emhass-contributions/prototypes/flexd
```

## 1. Try it

No accounts, sensors or settings. The first build downloads images and Python packages.

```bash
docker compose -p flexd-demo -f docker-compose.demo.yml up -d --build
```

1. Open [Today](http://localhost:8322/). If the page is still starting, give EMHASS a minute.
   Under **House** you should see the plan for a simulated car, solar panels and a battery. The clock is Berlin time.
2. On **Today**, select **flexd chooses the program** for the dishwasher. Leave **Ready by** empty.
   Press **Loaded, I choose the time**. No appliance is connected.
3. Look for a program and a best start. **Why then?** compares it with starting now. Starting now can win.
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

When you have seen enough, this **removes the demo** with all it holds:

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

**Only for a new EMHASS.** With Home Assistant, add these lines to `.env`. Generate a fresh random token for EMHASS
(for example with `openssl rand -hex 32`). The Home Assistant token is a different one, from your profile.

```dotenv
EMHASS_API_TOKEN=<random token, at least 16 characters>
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
| Existing EMHASS | `docker compose up -d --build flexd` |
| New EMHASS from step 3 | `docker compose up -d --build emhass flexd` |

Open [flexd](http://localhost:8321/) and check **Is it working?**. Fix any warning first. A reachable EMHASS with no plan yet is normal.
`/healthz` is for container checks. It can say `down` before the first plan. [Status](http://localhost:8321/api/v1/status) distinguishes `no-run` from `down`.

1. On **Today**, press **Add the first machine**. Start with one dishwasher.
   Give it a name, compare program durations with the machine and save. Return to **Today**. Machines you put in `flexd.yaml` can only be changed there.
2. With the dishwasher loaded, select a program. Set **Ready by** far enough ahead for it to finish, for example eight hours from now.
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

Keep the same directory and Compose project name so the volumes stay attached. **Never use `down -v` on the real installation.**
Before updating, read the [changelog](../CHANGELOG.md), record `git rev-parse HEAD`, and back up `.env`, `flexd.yaml` and the volumes privately.
Stop clients or put their fallback in place during maintenance.

```bash
git pull --ff-only
```

Then **one** of the two. With the EMHASS of the bundle:

```bash
docker compose up -d --build
```

With an EMHASS of your own, or a second one would start beside it:

```bash
docker compose up -d --build flexd
```

With the bundled broker repeat the MQTT command as well. Without `--build` Docker keeps running the old code. Check your machines and the next plan before you
connect clients again.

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
docker compose up -d --build
```

Look at the settings on EMHASS's page, and keep the file until they are right.

## When something is wrong

Check `docker compose ps` and `docker compose logs --tail 50 flexd`. If a port is taken, change `FLEXD_HOST_PORT` (8321),
`FLEXD_EMHASS_HOST_PORT` (5000) or `FLEXD_MQTT_HOST_PORT` (1883) in `.env`. Leave internal ports alone.
If the config mount fails, check that `flexd.yaml` is a file, not a directory.

The `flexd-data` volume holds machines, links, program numbers, learning history, current needs, caller and plan state.
Back up the whole volume with flexd stopped. The bundled EMHASS uses `emhass-data` and `emhass-config`.
