# A2: from a suggested time to a running machine

Branch `feat/appliance-clients` in this repo. Needs A4. Gate `owner` for the hardware test. Size M.

## Why

A4 gives every registered machine a time. The household does the rest, and this package shows how with as few steps as
possible: load the machine, press one button, done. All of it lives in the user's automation; flexd does
not talk to any machine.

## Start here

- `audits/2026-12-25-appliance-model.md`, "How the machines can be controlled", with its sources.
- `prototypes/flexd/docs/clients/`.
- Home Assistant: the `home_connect` integration (remote start sensor, `StartInRelative`,
  `FinishInRelative`). Check names against its current documentation.

## Steps

1. Notification, for any machine: "Best start 01:15. Set the delay to 3 h. Latest start 03:40", with the
   answers "I set it", "start now" and "not today". "I set it" reports `set` with
   its time; "start now" asks to start and reports `running` only when the person confirms it.
2. Home Connect through Home Assistant: remote start becomes active, announce the need, send the
   suggested start as the machine's own delay, report it as `set`. The machine keeps the timer, so nothing depends on flexd afterwards.
   Door opened or arming lapsed: cancel and tell the user.
3. The same two paths for Node-RED without Home Assistant, as an importable flow.
4. Loxone: a button per machine, suggested and latest time on the panel, using the plain-text API.
5. One overview of all machines with their times and states, for a wall display.
6. Dryer: quiet windows default to night and absence. Say why, with the source.
7. Try the flows against two stand-in machines at once, each of which arms, starts, finishes and opens its door.

## Done when

- Each guide's flow was run against the stand-in from loading to finished, and once with the door opened.
  Log excerpts are in `## Outcome`.
- With flexd stopped after the delay was set, the stand-in still runs on time.
- No guide switches the mains of a machine (`grep` for smart plug and relay in `docs/clients`, result in
  `## Outcome`).
- `gate`: the owner has started one real program this way, or has declined.

## Outcome

2026-12-25, branch `feat/appliance-clients`. State `gate`: everything up to the hardware is done.

**For the owner:** start one real program this way, or decline. Recommendation: the Home Connect dishwasher with
the Home Assistant blueprint, by day, standing next to it; stop flexd once the machine shows its delay. The steps are in
[the guide](../../prototypes/flexd/docs/clients/home-assistant.md#home-connect-bosch-siemens-neff-gaggenau).

- `python -m pytest -q`: `1101 passed, 1 skipped`.
- `bash tests/e2e/test_compose_smoke.sh` against EMHASS `v0.21.0`: `E2E OK`.
- **Home Assistant 2026.12.3 and Node-RED 5.0.12 in Docker**, each against two Home Connect machines and a phone that are
  stand-ins, with the files people import (`python tests/e2e/clients/run_home_assistant.py`, `run_node_red.py`).

```
17:44:19 1. two machines at once, from loading to finished
17:44:19   by hand: dishwasher arm
17:44:19   by hand: washer arm
17:44:20   flexd: dishwasher set to 2026-12-25T17:46:20+01:00
17:44:28   flexd: washer set to 2026-12-25T17:46:28+01:00
17:46:20   dishwasher runs, 21 s after the planned start
17:46:20   washer runs, 21 s after the planned start
17:47:20   both finished, flexd knows
17:47:20 2. the door is opened while the machine waits
17:47:20   by hand: dishwasher arm
17:47:21   by hand: dishwasher open
17:47:21   phone: dishwasher: It will not start by itself any more: the door was opened ...
17:47:21   by hand: dishwasher close
17:47:21   by hand: washer arm
17:47:30   by hand: washer open
17:47:31   phone: washer: It will not start by itself any more: the door was opened ...
17:47:31   by hand: washer close
17:47:31   by hand: dishwasher arm
17:47:32   armed again, set again
17:47:32 3. any machine: a message with three answers
17:47:33   phone: heat-dryer: Best start 17:50. Set the delay to 2 min. Latest start 06:29.
17:47:33   tap: I set it
17:47:33   flexd: dryer set to 2026-12-25T17:49:33+01:00
17:47:34   phone: heat-dryer: Best start 17:50. Set the delay to 2 min. Latest start 06:29.
17:47:34   tap: Start now
17:47:34   phone: heat-dryer: Start it now, then tell me.
17:47:35   tap: It runs
17:47:38   phone: heat-dryer: Best start 17:50. Set the delay to 2 min. Latest start 06:29.
17:47:38   tap: Not today
17:47:38 4. flexd is stopped after the delay was set
17:47:39   phone: heat-dryer: flexd has no time for it: it does not answer.
17:49:31   dishwasher runs, -28 s after the planned start
17:50:31   the dishwasher ran and finished on its own timer
flexd-stand-ha OK
```

  Node-RED gives the same log with its own times. The washing machine withdraws the permission for remote start as soon as it
  has its order and shows the delay eight seconds later, as a real one might.
- **Loxone:** `tests/test_clients.py` runs the addresses of the guide in their order, from loading to finished and
  with the door opened. ioBroker's guide points to the same addresses.
- **No guide switches a machine:** `grep -rniE "plug|relay|steckdose" docs/clients` finds one line, a relay node for a
  water heater in `node-red.md`. A test keeps it that way. The older examples switched a *dishwasher* by its `on` value; they
  now use a water heater.
- `simplify` with three readers: about 20 items taken. Source: 131 lines added, 47 removed.
- Review with `gpt-6.3-astra`: 15 findings, 13 fixed; the other two are the change for `type: dryer` below and this Outcome. The worst: a machine could get its order after somebody had taken the
  permission back; a delay rounded to whole hours could start a dryer in its quiet time; Node-RED could cancel a timer the machine had accepted;
  nobody was told when the door was opened while flexd was away; adding seconds to a local time was an hour off
  across a clock change; an old button could report a newer run.
- What the stand-ins found before the review: in Home Assistant a failed condition ends only its branch, so the
  automation went on and ordered a start again after every run; `context` does not exist yet among an automation's variables.

Decisions:

- New in the API: `GET /api/v1/needs/{need}`, `announce` with `wait_s`, `delay_min` for a machine's delay button, `set` with
  `in_min` or `"suggested"`. The rules behind them would otherwise be written in every client.
- **`type: dryer` is quiet from 22:00 to 06:00** and is ready by 22:00, or by 14:00 when loaded after 17:00. This changes a
  configuration with `type: dryer` alone, which has existed since the same day; `quiet: []` keeps it as it was.
- Absence: flexd does not know who is at home, so there is no window for it. The guides send a dryer through the message a person answers.
- The overview for a wall display is flexd's own page.
- `home_connect.start_program`, used by the old guide, no longer exists in the integration.

Not checked: any real machine; what a Home Connect appliance reports, and in which order, when it takes a delay or its
door is opened; the real `node-red-contrib-homeconnect` node and Home Connect's cloud; a Miniserver.
