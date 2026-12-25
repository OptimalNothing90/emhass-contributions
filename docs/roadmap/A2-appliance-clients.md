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
