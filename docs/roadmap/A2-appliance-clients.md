# A2: from a suggested time to a running machine

Branch `feat/appliance-clients` in this repo. Needs A1. Gate `owner` for the hardware test. Size M.

## Why

A1 answers with a time. The household does the rest, and this package shows how with as few steps as
possible: load the machine, press one button, done. All of it lives in the user's automation; flexd does
not talk to any machine.

## Start here

- `audits/2026-12-25-appliance-model.md`, "How the machines can be controlled", with its sources.
- `prototypes/flexd/docs/clients/`.
- Home Assistant: the `home_connect` integration (remote start sensor, `StartInRelative`,
  `FinishInRelative`). Check names against its current documentation.

## Steps

1. Notification, for any machine: "Best start 01:15. Set the delay to 3 h. Latest start 03:40", with the
   answers "I set it", "start now" and "not today". The first two confirm the run.
2. Home Connect through Home Assistant: remote start becomes active, ask, send the best start as the
   machine's own delay, confirm. The machine keeps the timer, so nothing depends on flexd afterwards.
   Door opened or arming lapsed: cancel and tell the user.
3. The same two paths for Node-RED without Home Assistant, as an importable flow.
4. Loxone: a button, best and latest time on the panel, using the plain-text API.
5. Dryer: quiet windows default to night and absence. Say why, with the source.
6. Try the flows against a stand-in machine that arms, starts, finishes and opens its door.

## Done when

- Each guide's flow was run against the stand-in from loading to finished, and once with the door opened.
  Log excerpts are in `## Outcome`.
- With flexd stopped after the delay was set, the stand-in still runs on time.
- No guide switches the mains of a machine (`grep` for smart plug and relay in `docs/clients`, result in
  `## Outcome`).
- `gate`: the owner has started one real program this way, or has declined.
