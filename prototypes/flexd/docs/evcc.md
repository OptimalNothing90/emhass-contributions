# evcc: flexd plans the car

evcc asks an optimizer every few minutes when to charge. This guide makes flexd that optimizer: EMHASS then
decides about the car together with the house battery and everything else. evcc stays the only one that talks to
the charger, and its own plans, modes and buttons keep working.

With a real car flexd has so far only watched: one night, evcc asked 27 times and got an answer every time. **It has steered no
real charger yet.** Steering is tried in simulation only (evcc 0.322.0-dev with evcc-io/evcc#37274, EMHASS 0.21.0). If you are the first,
take the steps in this order and stay near the car for the first evening.

## Before you begin

| Check | Where | Why |
|---|---|---|
| Only before step 3: every house battery is read-only in evcc | `http://<evcc>:7070/api/state`, every entry in `battery.devices` has `"controllable": false` | EMHASS controls the battery. With a second controller they work against each other, so flexd refuses to answer. As long as evcc only watches, nothing has to be changed |
| evcc and EMHASS know the same prices | after step 2, `tariff` in `GET /api/v1/evcc` is `same` | evcc charges through a pause of 15 minutes when its own price is not higher in it. With a flat price it always does |
| evcc knows the grid limit | *Load Management*, root circuit, the same watts as `maximum_power_from_grid` in EMHASS | several cars in mode *Fast* could draw more than EMHASS can plan with |
| EMHASS's load forecast does not contain the car | the sensor behind `sensor_power_load_no_var_loads` | otherwise the car counts twice |
| Your automation does not send the car as a load of its own | what it sends to EMHASS | from step 2 on evcc brings the car, and it would be planned twice. Set its hours to 0 [there](one-address.md#before-you-begin), or leave the car to your automation and evcc without `OPTIMIZER_URI` |
| EMHASS plans in steps of 15 minutes or less | `optimization_time_step` | evcc's slots are that long. With longer steps flexd refuses |
| evcc has run for a day | | it does not ask before it knows a day of your consumption |

## Switch it on

1. **flexd**: set `evcc_optimizer.enabled: true` in `flexd.yaml` (or `FLEXD_EVCC_OPTIMIZER_ENABLED=true`) and restart
   it. If evcc does not answer on port 7070 of the machine that calls flexd, for example behind a proxy, set
   `evcc_optimizer.evcc_url` too.
2. **evcc, only to watch**: set the environment variable `OPTIMIZER_URI=http://<flexd>:8321` and restart evcc. If flexd has an
   [API token](exposure.md), it goes into the address: `http://evcc:<token>@<flexd>:8321`. In the settings
   switch on *Experimental* and then *Optimizer*. Leave *Automatic control* off.
   evcc now charges as before and only tells flexd what it is going to do. Plug the car in, set a plan, and
   look at `GET /api/v1/evcc` on flexd: `only_watches` is `true`, `problem` is `null`, `tariff` is `same`, and the car is in `cars`. The page says it, too.
   **Stay here for some days** and compare what flexd would do with what evcc does. A house battery that evcc could command is no obstacle here: evcc says that it leaves it alone, and flexd asks at every request.
   Mind that EMHASS plans the car at the times flexd would choose, while evcc charges at its own. When EMHASS already controls your battery, its plan is off by that much; then watch with an EMHASS of its own.
3. **evcc**: look at the first line of the table above, then set *Automatic control* to *Home battery & charging points*. From now on EMHASS decides when a car
   in mode *Smart* charges.

## The first evening

Set a plan that leaves room, for example 10 % more by tomorrow morning, and compare:

- `GET /api/v1/evcc`: `cars[0].goal` has the energy that is still missing and the time from evcc. It gets smaller
  while the car charges.
- `GET /api/v1/plan/demands/evcc-0`: `setpoint_w` is what EMHASS wants now. The charger follows within half a
  minute. When the sun covers a part of it, evcc's own surplus control takes over: it starts about a minute later
  and follows the measured sun. What a car charges whatever anybody plans is `evcc-0-forced`.
- evcc's own page shows the plan's charging times.
- The house battery does not discharge into the car, unless EMHASS planned it.

Do this once with flexd stopped, too: evcc keeps the last plan for 30 minutes and then reaches the goal with
its own planner.

flexd's [page](page.md#cars) shows the same: every car with its charge, its goal, the planned times and whether that is
enough. Goal and mode are changed in evcc. The page links to evcc's *external URL* when evcc has one set, else to the
address at which flexd reaches it. Names, currency and that link need `evcc_optimizer.evcc_url` (`FLEXD_EVCC_OPTIMIZER_EVCC_URL`), for example `http://<evcc-host>:7070`; without it a car is "evcc 1".

## Go back

Set *Automatic control* to *off*: evcc decides by itself from its next cycle on, a few seconds later. To remove it
completely, take `OPTIMIZER_URI` away, restart evcc, and set `evcc_optimizer.enabled: false`.

For one charge only, use the modes on evcc's page: *Fast* charges at once and *Off* stops, whatever the plan
says. EMHASS learns about it with the next call and plans the rest of the house around it.

## What evcc asks and what EMHASS does with it

| In evcc | In the plan |
|---|---|
| Plan: 80 % by 07:00 | the missing energy, by 07:00, where it costs least, at any power the charger can do |
| Mode *Fast*, or a price limit that is met | the car's own course, step by step. Everything else is planned around it |
| *Always charge* with a plan | the minimum power as given, EMHASS decides about the rest |
| Mode *Smart* without a plan | nothing. evcc charges from surplus as it always did |
| Car unplugged | gone with the next call |

Not passed on: late charging (evcc keeps that by itself), evcc's safety margin for the forecast, circuits and grid
limits of evcc (EMHASS has its own grid limit), chargers for heating, cars whose capacity evcc does not know.

When *Fast* leaves too little time for the rest of a plan, EMHASS may give a step less than the charger's minimum. evcc
charges with the minimum then, a little more than planned.

## When flexd refuses

evcc logs the text, `GET /api/v1/evcc` has it in `problem`, and the page shows it as a problem of the house. evcc goes on with its last plan for up to 30
minutes and then charges as if there were no optimizer.

| Text | What to do |
|---|---|
| `evcc can command the house battery …` | *Automatic control* is on, or evcc charges or holds the battery by a rule of its own. Switch that off to go on watching, or remove `batterymode` from that meter in evcc |
| `flexd cannot see at … whether evcc controls the house battery` | set `evcc_optimizer.evcc_url` |
| `no EMHASS plan: rejected (…)` | it does not fit: too much energy until then, or the grid limit is in the way. The rest of the house still gets its plan |
| `no EMHASS plan: down` | EMHASS cannot be reached; flexd tries again with the next call |
