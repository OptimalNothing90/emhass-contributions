# A2: start real appliances without cutting their power

Branch `feat/appliance-clients` in this repo. Needs A1. Gate `owner` for the hardware test. Size M.

## Why

A1 yields one start time. This package brings it to the machine. The user loads the machine, picks a
program and arms it; from there on nobody should have to think about it.

## Start here

- `audits/2026-12-25-appliance-model.md`, "How the machines can be controlled", with its sources.
- `prototypes/flexd/docs/clients/`.
- Home Assistant: the `home_connect` integration (remote start sensor, `StartInRelative`,
  `FinishInRelative`). Check names against its current documentation.

## Steps

1. Home Connect through Home Assistant: remote start becomes active, template starts, `start_at` becomes
   a delay, one start command. The machine holds the timer. Move the start only when the saving is above
   A1's threshold. Door opened or arming lapsed: cancel the run and tell the user.
2. Machines without remote start: a notification with the start time and the delay to set, plus "I have
   started it" and "not today" as answers.
3. The same two paths for Node-RED without Home Assistant, as an importable flow.
4. Loxone: button and status, using the plain-text API.
5. Dryer: default window only while somebody is home and awake. Night or absence need an explicit
   setting. Say why, with the source.
6. Try the flows against a simulated machine: a small MQTT or HTTP stand-in that arms, starts, finishes
   and opens its door.

## Done when

- Each guide's flow was run against the stand-in from arming to `finished`, and once with the door
  opened. Log excerpts are in `## Outcome`.
- No guide switches the mains of a machine (`grep` for smart plug and relay in `docs/clients`, result in
  `## Outcome`).
- `gate`: the owner has started one real program through it, or has declined.
