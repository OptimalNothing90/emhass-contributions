# Loxone

flexd recommends and listens; it switches nothing. For each machine it writes **two files that Loxone Config imports**: one reads the values, one has the buttons.

The two files have been imported into Loxone Config 17.2, and in the first house the Miniserver has read the values and pressed the buttons since 2026-12-26. That is one house and a few weeks short of experience:
if yours refuses a file, [the addresses by hand](#by-hand) do the same; please say so in an issue.

## The shortest way

1. flexd runs on a computer beside the Miniserver, which cannot run it itself ([quickstart](../quickstart.md); it needs an EMHASS and, without Home Assistant, [forecasts](../forecasts.md)).
2. Open it to your network, with a token: [Quickstart, Connect](../quickstart.md#connect).
3. Add one machine on flexd's page and import its [two files](#the-two-files).
4. Wire *Loaded* to a push button and *Start now* to a message. That is enough for a first week.

## The two files

1. Add the machine on [flexd's page](../page.md), under *Machines*.
2. There, open *Loxone* at the machine. Check the address: it has to be the one at which the **Miniserver** reaches flexd, so no `localhost`. Get both files.
3. In Loxone Config, import the first one as a template for a virtual HTTP input, the second one as a template for a virtual output.
4. Drag what you need onto a page.

Over REST: `GET /api/v1/devices/<id>/loxone/read.xml` and `.../press.xml`, with `?address=http://192.168.1.5:8321`. The titles are the machine's name and the words of
[`language`](../settings.md).

**With an access token** ([when you need one](../exposure.md)) the buttons need it. The page asks whether it shall stand in the files. Whoever has such a file can do everything in flexd, so do
not pass it on. Over REST, `with_token=true` puts the token of that very request into the file.

### What it reads

One request every 30 seconds, `GET /simple/devices/<id>/values`, with a line for each value:

| Value | |
|---|---|
| Start now | `1` while flexd recommends to start the loaded machine at once, else `0`. Also `0` for a machine flexd does not know and for a plan that is too old |
| Start now holds for | the seconds until then, see [below](#when-flexd-is-silent) |
| Best start in, Latest start in, Ready in | whole minutes, `-1` for none. The first is what you set as the machine's delay |
| Program (number) | the recommended one, or the next one while nothing is announced |
| Waits for its start, running | `1` or `0` |
| Has to be taken out | `1` or `0`, for a machine whose load must not lie in the drum |

**Programs are numbers**, because a radio button gives numbers. Which is which stands in the comment of the command, for example `1 = eco, 2 = quick`. A program keeps its number for good; a new one gets
the next, and the number of one that is gone is not used again. You need no new file when a program is added. A program that gets another name is a new one.

### The buttons

| Button | When |
|---|---|
| Loaded | the load is in the machine. This one is needed, the others make the plan better |
| I set it | you have set the suggested time as the machine's own delay |
| It runs already, It is finished | see [Started at the machine](#started-at-the-machine) |
| Cancel this load | you have changed your mind |
| Taken out | the drum is empty, for a dryer or a washing machine |
| Program | from a radio button with the numbers above, before or after *Loaded*. `0` changes nothing |

### Start now

Connect *Start now* to a message to your phone, or to the input of whatever can start your machine by itself, such as its own remote start. **Never to a socket**: a dishwasher, washing machine or dryer must
not lose its power. It only comes on after *Loaded* has been pressed for this load, also for the dryer behind the washing machine.

A `dryer` does not run between 22:00 and 06:00 unless you say otherwise ([why](home-assistant.md#the-dryer-at-night-and-when-nobody-is-home)). With a remote start it may run with nobody at
home. If Loxone knows whether somebody is there, add that as a condition.

### The whole house

What EMHASS has planned for battery, sun, house, grid and its own loads (heat pump, hot water) in this step, for a Miniserver that controls them: [what each value means](../emhass.md#what-the-plan-says-for-the-house).
**These are recommendations. Modes, limits and the protection of your battery or heat pump stay in your Loxone program.** There are two ways; take one.

**The file.** On flexd's page under *Machines* open *Loxone: what the plan says for the house*, check the address as above, and import the file as a template for a virtual HTTP input. Over REST it is
`GET /api/v1/house/loxone/read.xml?address=http://192.168.1.5:8321`. It has the values that flexd's plans have had since it was started, so get it after the first plan, by day when there is sun, and again when a battery or a load is added. One request every 30 seconds.

**A LoxBerry with its MQTT gateway.** flexd and the gateway use the same broker. Subscribe the gateway to `flexd/plan/house/#` and `flexd/availability`; each topic becomes a virtual input. Nothing has to be imported.
Not tried: what the gateway makes of a topic that is emptied. So go by `valid`: when a plan ends, it says `0` before the others are emptied.

In both cases:

- Put *Plan in force* in front of every use. At `0` your own logic takes over.
- Load *Plan holds for* into a countdown, as [below](#when-flexd-is-silent): an input keeps its last value when flexd or the network is gone. Over MQTT use `flexd/availability` for that.
- The battery is positive when it gives, the grid when you buy. Turn the sign where your battery's block wants the other one.
- The file has not been imported into a real Loxone Config yet. It is built like those of the machines.

### When flexd is silent

When flexd or the network is gone, a value may stay as it was. Load *Start now holds for* into a countdown: each answer sets it again, and at zero *Start now* counts as off, and your own logic takes over.

### Started at the machine

People press the button on the machine. Tell flexd in one of two ways, from a meter in the circuit:

- **Power (kW)**, the better one: connect the power of the meter. flexd sees by itself when the machine runs and ends, and [learns its programs](../devices.md#let-a-power-meter-find-the-programs).
- **Runs (signal)**: on while the machine runs, for example the power over a threshold, with a delay before it goes off, because machines pause. On is "it runs", off is "finished". A load
  that only waits is left alone.

Use one of the two. A run is taken as it is, also when nobody has pressed *Loaded*.

## By hand

Replace `<flexd-host>` with flexd's address in your network. With an API token write the address as `http://flexd:<token>@<flexd-host>:8321`; the Miniserver should turn that into an
`Authorization` header (not tried on one). [Any automation](any-automation.md) explains the same calls with their answers.

**Buttons.** One virtual output with the address `http://<flexd-host>:8321`, and in it one command per button, method POST:

```
POST /simple/devices/dishwasher/announce?source=loxone
POST /simple/devices/dishwasher/set?start=suggested
POST /simple/devices/dishwasher/running?source=loxone
POST /simple/devices/dishwasher/done
POST /simple/devices/dishwasher/cancel
```

For a dryer that waits for the washing, and for a second load, add `&loaded=true` to `announce` once the load is in. With `&program=any` flexd picks the program
([which ones](../devices.md#any-program)). Analog commands: `/simple/devices/dishwasher/program?number=<v>` and `/simple/devices/dishwasher/power?kw=<v>`.

**Values.** One virtual HTTP input with the address `http://<flexd-host>:8321/simple/devices/dishwasher/values`, and in it one command per value, whose search text is the name in the
answer, such as `start_now=\v`:

```text
start_now=0
start_now_for_s=0
start_at_in_min=600
latest_start_in_min=630
ready_at_in_min=840
program=1
waiting=1
running=0
to_empty=0
```

`start_at_in_min` is `0` only while `start_now` is `1`. When the time has come and flexd does not recommend the start, for example at night for a dryer, it is `-1`.

A single value as text has an address of its own:

```
GET /simple/devices/dishwasher/state
GET /simple/devices/dishwasher/start_at_in_min
GET /simple/devices/dishwasher/latest_start_in_min
GET /simple/devices/dishwasher/start_at
GET /simple/devices/dishwasher/program
```

- `state` is a word: `none`, `open` (waits), `set`, `running`, `done`, `cancelled`, `missed`,
  `probably-done` (its time is up, nobody has said more) and `unconfirmed` (a time was taken, nobody has said that it was started).
- After `announce` it takes some seconds, sometimes minutes, until there is a start. `-` is "none".

All machines at once, with buttons, are on [flexd's own page](../page.md#on-a-wall-display), for a tablet on the wall.

A test runs these addresses in this order (`tests/test_clients.py`). On a Miniserver the ones of the two files are in use.

## Loads that may be switched at any time

A pool pump, a water heater, an EV charger.

### 1. Register a demand — Virtual Output (HTTP)

Create a **Virtual Output** in Loxone Config with the command:

```
POST /simple/demands/register?source=loxone&id=<load>&power_w=<power_w>&energy_wh=<energy_wh>&deadline_in_h=<deadline_in_h>
```

against `http://<flexd-host>:8321`.

Parameters:

| Param | Meaning |
|---|---|
| `source=loxone` | ownership tag — only requests with this `source` may later update or withdraw this demand id |
| `id` | a stable identifier for this load, `[a-z0-9-]`, e.g. `water-heater` |
| `power_w` | nominal power draw in watts while running |
| `energy_wh` | total energy this run needs, in Wh |
| `hours` | alternative to `energy_wh`: how many hours at `power_w`. **If both `energy_wh` and `hours` are given, `energy_wh` wins** — `hours` is silently ignored, not an error |
| `deadline_in_h` | hours from now by which the energy must be delivered (default 8 if omitted) |
| `modulating` | `1` only for devices that can run at any power up to `power_w` (modulating heat pump, variable-speed pump): flexd then plans fractional hours. Omit for everything else: the device runs at `power_w` or not at all, and flexd rounds the energy UP to whole timesteps (a 1400 Wh / 2000 W water heater on a 30-minute grid becomes two slots) |

Example: a water heater needing 1.4 kWh at 2000 W, done within 8 hours (not modulating, so
`modulating` is omitted; a modulating device would add `&modulating=1`):

```
POST /simple/demands/register?source=loxone&id=water-heater&power_w=2000&energy_wh=1400&deadline_in_h=8
```

A successful call returns `1`. In Loxone Config, wire this Virtual Output's command to a
Virtual Input Text or a program-start block that fires once when the load should start being
considered.

### 2. Mark it done, or refresh — a second Virtual Output

When the appliance actually finishes (or you want to cancel), call:

```
POST /simple/demands/water-heater/done?source=loxone
```

To extend an active demand's expiry without changing its target (e.g. a periodic "still
running" heartbeat), call refresh instead:

```
POST /simple/demands/water-heater/refresh?source=loxone
```

`source` must match the one used at registration, or the call is rejected.

### 3. Read the setpoint — Virtual Inputs (HTTP polling)

Create two **Virtual Inputs** polling every 30 seconds:

```
GET /simple/demands/water-heater/setpoint
GET /simple/demands/water-heater/on
```

`setpoint` returns the current recommended power draw in watts as a bare number (e.g. `2000`).
`on` returns `1` or `0`.

**These poll endpoints never return an HTTP error, even for an id flexd has never seen.** They
always return a number, so a Virtual Input's error handling never has to special-case flexd:
`0` covers "off", "unknown id", and "expired" alike. Mutating endpoints (register, done,
refresh) behave the opposite way — they fail loudly with a non-2xx status so a
misconfigured Virtual Output is visible in the Miniserver's log.

### 4. Watchdog — switch off when flexd falls silent

flexd switches a demand off itself when the plan behind it is no longer usable. It cannot do that when
the container or the network is gone, so poll a third value along with the other two:

```
GET /simple/demands/water-heater/valid_for_s
```

It returns for how many seconds the current `on` holds, `0` when it is off. Load it into a countdown in
Loxone: each answer sets the time again, and when it reaches zero the device goes off, or back to its
own logic. A failed request must not count as an answer.

For people and alarms there is one word for the last cycle, into a Virtual Input Text:

```
GET /simple/status
```

| Value | Meaning |
|---|---|
| `ok` | the last cycle brought a plan |
| `skipped` | nothing is registered, so nothing was solved |
| `rejected` | EMHASS found no plan or refused the request |
| `down` | EMHASS was unreachable |
| `stale_inputs` | the forecast document was too old or unusable, so flexd did not solve |
| `stale` | no plan is young enough to be used |
| `no-run` | there has been no plan yet |

After `rejected`, `down` or `stale_inputs` the plan before it stays in force for a while, and `on` says so.
**With nothing registered `status` cannot show `down`**, because flexd does not contact EMHASS then
(except with `solve_without_demands`). `/healthz` shows EMHASS's health at any time.

## Fail-safe contract

Follow `on` (or `setpoint`), and only until its `valid_until`. **Switch off by yourself** when that has passed without a newer value,
when a request fails or times out: then nobody will send the OFF.
[The whole contract](../emhass.md#fail-safe-contract) is the same for every client.
