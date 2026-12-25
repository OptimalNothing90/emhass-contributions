# Loxone

flexd talks to Loxone through the Simple-API: plain `text/plain` values over HTTP, matching what
a Loxone Miniserver's Virtual Outputs and Virtual Inputs expect natively. No JSON; everything is a query-string
GET or POST. With an API token write the address as `http://flexd:<token>@<flexd-host>:8321`; the
Miniserver should turn that into an `Authorization` header (not tried on one).

Replace `<flexd-host>` below with the flexd container's address on your LAN (e.g. its Docker
host IP) and `8321` with your configured port.

## Machines with a program

Dishwasher, washing machine, dryer: a button per machine, and the time to start it on the panel. Loxone
switches nothing here, and nobody should cut the power of such a machine. First tell flexd about the machine, for
example on [its page](../page.md); below its id is `dishwasher`.

**Buttons.** One Virtual Output with the address `http://<flexd-host>:8321`, and in it one command per button,
method POST:

```
POST /simple/devices/dishwasher/announce?source=loxone
POST /simple/devices/dishwasher/set?start=suggested
POST /simple/devices/dishwasher/running?source=loxone
POST /simple/devices/dishwasher/done
POST /simple/devices/dishwasher/cancel
```

| Button | When |
|---|---|
| Loaded (`announce`) | the machine is loaded. This one is needed, the others make the plan better |
| I set it (`set`) | you have set the suggested time as the machine's own delay |
| It runs (`running`) | you have started it, or a power meter in the circuit says so |
| Finished (`done`) | optional; a run ends by itself after the length of its program |
| Not today (`cancel`) | the door was opened again, or you have changed your mind |

**Panel.** One Virtual HTTP Input with the address of flexd, asked every 60 seconds, and a command per value:

```
GET /simple/devices/dishwasher/state
GET /simple/devices/dishwasher/start_at_in_min
GET /simple/devices/dishwasher/latest_start_in_min
GET /simple/devices/dishwasher/start_at
GET /simple/devices/dishwasher/program
```

- `state` is a word: `none`, `open` (waits), `set`, `running`, `done`, `cancelled`, `missed`,
  `probably-done` (its time is up, nobody has said more) and `unconfirmed` (a time was taken, nobody has said that it was started).
- The two `_in_min` values are whole minutes from now, so they are what you set as the machine's delay. `-1`
  means none. After `announce` it takes some seconds, sometimes minutes, until there is a start.
- `start_at` is the same time as text with the date, `-` for none.
- `program` is the one to choose at the machine. With `&program=any` behind the address of `announce` flexd picks it
  ([which ones](../devices.md#any-program)).

**A reminder** needs only two of them: when `start_at_in_min` reaches 0 while `state` is `open`, let Loxone send
a message to start the machine. All machines at once, with buttons, are on
[flexd's own page](../page.md#on-a-wall-display), for a tablet on the wall.

**A dryer** of `type: dryer` does not run between 22:00 and 06:00 unless you say otherwise
([why](home-assistant.md#the-dryer-at-night-and-when-nobody-is-home)). flexd does not know whether somebody is at
home. If Loxone does, press "Loaded" for the dryer only then.

A test runs these addresses in this order (`tests/test_clients.py`). A Miniserver has not run them yet.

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

![TODO screenshot: Virtual Output configuration dialog]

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

![TODO screenshot: second Virtual Output for done/refresh]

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
refresh, template start) behave the opposite way — they fail loudly with a non-2xx status so a
misconfigured Virtual Output is visible in the Miniserver's log.

![TODO screenshot: Virtual Input polling configuration]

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

![TODO screenshot: watchdog logic block]

### 5. Trigger a template — one button, deadline computed for you

If you've configured a [trigger template](../devices.md#templates) (e.g. `water-heater`) in
`flexd.yaml`, wire a Loxone start button to:

```
POST /simple/templates/water-heater/start?source=loxone
```

flexd works out the deadline from the template's `deadline_rules` and the current time — you
don't need to compute `deadline_in_h` yourself. Pressing the button again while the instance is
still active is a harmless refresh (the deadline is not recomputed); to restart with a fresh
deadline, call `done` first, then `start` again.

## Fail-safe contract

- **Follow `on` (or `setpoint`), and only until its `valid_until`.** flexd puts every rule into this one
  value: it is off when the demand is not in a usable plan, its window is closed or its deadline has
  passed. After a failed cycle the plan before it stays in force for a while
  ([why](../emhass.md#what-a-setpoint-promises)). You need no check of the state word.
- **Switch off by yourself** when `valid_until` has passed without a newer value, when a request fails or times out.
  Then flexd, the broker or the network is gone, and nobody will send the OFF. For an EV charger
  "off" can also mean its own mode, such as evcc's `pv`.
- The state word is for people and alarms: `ok`, `skipped` (nothing to solve), `rejected` (EMHASS found
  no plan or refused the request), `down` (EMHASS unreachable), `stale_inputs` (the forecast document
  was unusable), `stale` (no plan young enough), `no-run` (none yet).
- Everybody who reaches flexd's port can use it unless you set `FLEXD_API_TOKEN`; `source` is a name and no
  proof. Never open flexd, EMHASS or the broker to the internet.
  [Who can reach what](../exposure.md) has the settings.
- Simple-API poll endpoints (`setpoint`, `on`, `status`) never return a 404 or other HTTP error —
  they always return a value. Mutating endpoints (`register`, `done`, `refresh`,
  `templates/.../start`) fail loudly with a non-2xx status instead of failing silently.
