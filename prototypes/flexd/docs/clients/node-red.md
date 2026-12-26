# Node-RED

## Machines with a program

Dishwasher, washing machine, dryer, without Home Assistant. flexd names the best time, and the machine or you
start it; nothing switches the machine, and nobody should cut its power. First tell flexd about the
machine, for example on [its page](../page.md).

Import the file that fits (menu, Import, select a file), double-click the new tab and fill in its
**environment variables**:

| Variable | Meaning |
|---|---|
| `FLEXD`, `FLEXD_TOKEN` | flexd's address, and the value of `FLEXD_API_TOKEN` if you have set one |
| `NTFY`, `TOPIC` | your [ntfy](https://docs.ntfy.sh/) server and topic, for messages with buttons on the phone |
| `NODE_RED` | the address at which your phone reaches Node-RED, for the buttons |
| `TIMEZONE` | for the times in messages |
| `LANGUAGE` | `en` or `de`, for the messages of this tab. *What the household has to do* passes on what flexd says: set [`language`](../settings.md) there |
| `PROGRAM` | empty for the usual one, or `any`: flexd picks it ([which ones](../devices.md#any-program)) |

Use a [server of your own](https://docs.ntfy.sh/install/) for ntfy: on the public one everybody who knows or guesses
the topic reads along and could press the buttons. Any other messenger works too; replace the last node.

### Any machine: a message with three answers

[`flexd-tell-me.json`](node-red/flexd-tell-me.json), one tab for all machines. "Loaded" is the inject node, whose
`msg.machine` is the machine's id in flexd, or `POST http://<node-red-host>:1880/flexd/dryer/loaded` from a button.

> **dryer.** Best start 13:15. Set the delay to 3 h. Latest start 16:40.
> *I set it* · *I start it now* · *Cancel this load*

`DELAY_STEP` is the step of the machine's delay button in minutes. "Start now" asks you to start the machine, and flexd
hears that it runs when you confirm it. Use this one for a dryer
([why](home-assistant.md#the-dryer-at-night-and-when-nobody-is-home)).

Each message has buttons of its own that work once, and only those of a machine's last message. "Loaded" can be pressed by everybody who
reaches Node-RED, unless you protect its HTTP nodes (`httpNodeAuth`). After a restart of Node-RED press "loaded" again.

### What the household has to do

[`flexd-household.json`](node-red/flexd-household.json), one tab for all machines, and the only one most houses need for messages. It looks once a minute and says
[what somebody has to do](../devices.md#messages), with the answers as buttons; the first answer counts for everybody. `TOPIC` is for the household, `KEEPER` for whoever
looks after flexd. ntfy cannot take a message back: an old button does nothing. The buttons call Node-RED, so `NODE_RED` has to be an address the phones reach.

### A message when it is done

[`flexd-is-done.json`](node-red/flexd-is-done.json), one tab for all machines whose
[power meter](../devices.md#let-a-power-meter-find-the-programs) flexd reads. It looks once a minute and says "Finished at 00:01", five to 20
minutes after the machine came to rest, because programs pause. Not for a run that ended while Node-RED was away.

### Home Connect (Bosch, Siemens, Neff, Gaggenau)

[`flexd-home-connect.json`](node-red/flexd-home-connect.json), one tab per machine. Needs
[`node-red-contrib-homeconnect`](https://github.com/alexkn/node-red-contrib-homeconnect) and an application of your own at Home Connect's developer
page; its README says how. Also fill in `MACHINE` (the id in flexd) and `HAID` (the appliance's id at Home Connect).
With `any` as `PROGRAM`, `PROGRAM_KEYS` says which program that is for the machine, for example `{"eco":
"Dishcare.Dishwasher.Program.Eco50"}`; for one that is missing your phone says what to choose.

What you do: load the machine, choose the program, close the door, press **remote start** on the machine. The flow
announces it, gives the machine the start as its own delay and tells flexd. **From then on the machine keeps the
timer**, whatever happens to Node-RED or flexd. A door that is opened, or a remote start that has ended, cancels the
run in flexd, and your phone says so.

**All machines on a wall display:** [flexd's page](../page.md#on-a-wall-display).

### Tested with

Node-RED 5.0.12 in Docker, both flows, two Home Connect machines and an ntfy server that were stand-ins
([`run_node_red.py`](../../tests/e2e/clients/run_node_red.py)). Not yet with a real machine or the real
Home Connect node.

## Loads that may be switched at any time

A pool pump, a water heater, an EV charger. An importable flow covering the three things most consumers need: register a demand on a
trigger, poll the setpoint and drive a device, and watch flexd's health so you can fall back
when it's unavailable.

All URLs and entity references below are placeholders — replace `<flexd-host>` and
`<your-device-node>` with your own values before deploying. No private hostnames or tokens are
included.

With `FLEXD_API_TOKEN` set, open the `http request` nodes, tick "Use authentication", choose basic
authentication, and enter any user name and the token as the password.

### Import this flow

In Node-RED: hamburger menu → Import → paste the JSON below → Import to a new flow.

```json
[
  {
    "id": "flexd-register-inject",
    "type": "inject",
    "name": "Register the water heater",
    "props": [
      {
        "p": "payload"
      }
    ],
    "repeat": "",
    "once": false,
    "topic": "",
    "payload": "",
    "payloadType": "date",
    "wires": [["flexd-register-request"]]
  },
  {
    "id": "flexd-register-request",
    "type": "http request",
    "name": "POST /simple/demands/register",
    "method": "POST",
    "ret": "txt",
    "url": "http://<flexd-host>:8321/simple/demands/register?source=node-red&id=water-heater&power_w=2000&energy_wh=1400&deadline_in_h=8",
    "wires": [["flexd-register-log"]]
  },
  {
    "id": "flexd-register-log",
    "type": "debug",
    "name": "register result",
    "active": true,
    "wires": []
  },
  {
    "id": "flexd-poll-inject",
    "type": "inject",
    "name": "Poll every 30s",
    "props": [
      {
        "p": "payload"
      }
    ],
    "repeat": "30",
    "once": true,
    "topic": "",
    "payload": "",
    "payloadType": "date",
    "wires": [["flexd-poll-on", "flexd-poll-status"]]
  },
  {
    "id": "flexd-poll-on",
    "type": "http request",
    "name": "GET .../valid_for_s",
    "method": "GET",
    "ret": "txt",
    "url": "http://<flexd-host>:8321/simple/demands/water-heater/valid_for_s",
    "wires": [["flexd-on-switch"]]
  },
  {
    "id": "flexd-on-switch",
    "type": "switch",
    "name": "seconds left?",
    "property": "payload",
    "propertyType": "msg",
    "rules": [
      {
        "t": "regex",
        "v": "^[1-9][0-9]*$",
        "vt": "str",
        "case": false
      },
      {
        "t": "eq",
        "v": "0",
        "vt": "str"
      }
    ],
    "checkall": "true",
    "outputs": 2,
    "wires": [
      [
        "flexd-device-on"
      ],
      [
        "flexd-device-off"
      ]
    ]
  },
  {
    "id": "flexd-device-on",
    "type": "change",
    "name": "ON for that long",
    "rules": [
      {
        "t": "set",
        "p": "delay",
        "pt": "msg",
        "to": "$number(payload) * 1000",
        "tot": "jsonata"
      },
      {
        "t": "set",
        "p": "payload",
        "pt": "msg",
        "to": "on",
        "tot": "str"
      }
    ],
    "wires": [["flexd-silence"]]
  },
  {
    "id": "flexd-device-off",
    "type": "change",
    "name": "build OFF command",
    "rules": [
      {
        "t": "set",
        "p": "payload",
        "pt": "msg",
        "to": "off",
        "tot": "str"
      }
    ],
    "wires": [["flexd-silence"]]
  },
  {
    "id": "flexd-poll-status",
    "type": "http request",
    "name": "GET /simple/status",
    "method": "GET",
    "ret": "txt",
    "url": "http://<flexd-host>:8321/simple/status",
    "wires": [["flexd-status-switch"]]
  },
  {
    "id": "flexd-status-switch",
    "type": "switch",
    "name": "status == ok?",
    "property": "payload",
    "propertyType": "msg",
    "rules": [
      {
        "t": "eq",
        "v": "ok",
        "vt": "str"
      },
      {
        "t": "else"
      }
    ],
    "checkall": "true",
    "outputs": 2,
    "wires": [
      [],
      [
        "flexd-fallback"
      ]
    ]
  },
  {
    "id": "flexd-fallback",
    "type": "debug",
    "name": "status is not ok",
    "wires": [],
    "active": true
  },
  {
    "id": "flexd-silence",
    "type": "trigger",
    "name": "off when the time is over",
    "op1": "",
    "op2": "off",
    "op1type": "pay",
    "op2type": "str",
    "duration": "1",
    "extend": true,
    "units": "s",
    "reset": "",
    "bytopic": "all",
    "outputs": 1,
    "wires": [["<your-device-node>"]],
    "overrideDelay": true
  }
]
```

### Walkthrough

**Register** — the `inject` node fires (wire it to a real trigger in your own flow: a button, a
thermostat, an MQTT message). It calls the Simple-API register
endpoint with `source=node-red` so this flow owns the `water-heater` demand id. Swap the query
parameters for your load's actual power/energy/deadline; see the
[Loxone guide](loxone.md#1-register-a-demand--virtual-output-http) for what each parameter
means — the Simple-API is identical regardless of which client calls it.

**Poll and drive** — every 30 seconds, two parallel requests go out:

- `GET /simple/demands/water-heater/valid_for_s` says for how many seconds the device may run, `0` for
  off. The `switch` node takes nothing else, so an error page counts as no answer.
- The `trigger` node in front of your device (`<your-device-node>`: a relay node, an `http request` to
  Home Assistant, an MQTT out node) sends `on` and starts that time. Every new answer starts it again.
  When none comes, because flexd or the network is gone, it sends `off` at the end.
- `GET /simple/status` says how the last cycle went. It goes to a debug node here; wire it to a
  notification. It must not switch the device: `on` already contains every reason to be off.

**Withdraw** — add a mirror of the register `http request` node pointed at
`POST /simple/demands/water-heater/done?source=node-red`, triggered when the water is hot.
Not included above to keep the flow minimal; it's the same pattern as register with a different
URL and no query parameters beyond `source`.

If you'd rather work in JSON than plain values, every one of these calls has a REST/JSON
equivalent under `/api/v1/...` — see the [agent guide](agents.md) for the JSON shapes.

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
