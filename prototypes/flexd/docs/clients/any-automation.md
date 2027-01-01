# Any automation

flexd recommends and listens. It switches nothing. Whatever can send an HTTP request or an MQTT message needs two calls:

1. **Ask**: when is it best to start this machine?
2. **Report**: it runs.

A third one, *finished*, is good to have: without it flexd goes by how long the program takes.

Every example is for a machine with the id `dishwasher` and for flexd at `localhost:8321`. A machine is added on [flexd's page](../quickstart.md) in a minute; or skip that and
[report one flexd does not know](#a-machine-flexd-does-not-know).

| | HTTP with JSON | Plain address, one value | MQTT | [Agent](agents.md) |
|---|---|---|---|---|
| **Ask**, nothing is registered | `GET /api/v1/devices/<id>/recommendation` | `GET /simple/devices/<id>/recommendation/<value>` | | `recommend` |
| **Announce**: it is loaded, plan it | `POST /api/v1/devices/<id>/announce` | `POST /simple/devices/<id>/announce` | `flexd/devices/<source>/<id>/announce` | `announce` |
| **Report**: it runs | `POST /api/v1/devices/<id>/running` | `POST /simple/devices/<id>/running` | `flexd/devices/<source>/<id>/running` | `report` |
| **Finished** | `POST /api/v1/devices/<id>/done` | `POST /simple/devices/<id>/done` | `flexd/devices/<source>/<id>/done` | `report` |

`<source>` is a name for whoever says it, for example `my-script`. With an [access token](../exposure.md) add `-H "Authorization: Bearer <token>"`, and with
the broker of the bundle `-u client -P <FLEXD_MQTT_CLIENT_PASSWORD>`.

## Ask

```bash
curl http://localhost:8321/api/v1/devices/dishwasher/recommendation
```

```json
{"device": "dishwasher", "name": "dishwasher", "program": "eco",
 "start_at": "2026-07-07T02:00:00+02:00", "ready_at": "2026-07-07T06:00:00+02:00",
 "latest_start": "2026-07-07T02:30:00+02:00", "ready_by": "2026-07-07T06:30:00+02:00",
 "reason": null, "state": "none", "delay_min": 600, "start_now": false, "start_now_until": null}
```

- `start_at` is the best start, `latest_start` the last one to be ready by `ready_by`. `null` comes with a `reason`.
- `delay_min`: the minutes until the best start, for the machine's own timer or for yours. `0` is now, `null` is "do not". Does the timer count in hours? `?delay_step_min=60`.
- `?program=quick`, `?ready_by=20:00` and `?not_before=12:00` ask for something else than the usual.
- `state` is `none` as long as nobody has announced a load. Then this is what flexd would say now, and a later question may have another answer. Is one announced, or does the machine
  run, the answer is about that one.
- `start_now` is the recommendation to start **without anybody there**. It is only ever true for a load that somebody has announced, because flexd cannot know what is in the machine, and no
  later than `start_now_until`.

Ask as often as you like: flexd plans once, and gives the same answer until something in the house or in the plan changes.

As a plain address, one value at a time. `start_at_in_min` is the delay, `-1` is "do not":

```bash
curl http://localhost:8321/simple/devices/dishwasher/recommendation/start_at_in_min
```

```text
600
```

The others are `start_at`, `latest_start`, `ready_at`, each also with `_in_min`, and `program`, `reason`, `state`, `start_now`.

## Announce

Say that the machine is loaded, and flexd plans it together with all others, keeps it in mind, and tells everybody else who asks. `wait_s` waits for the time:

```bash
curl -X POST http://localhost:8321/api/v1/devices/dishwasher/announce \
  -H "Content-Type: application/json" -d '{"source": "my-script", "wait_s": 60}'
```

```json
{"id": "dishwasher-1", "state": "open", "start_at": "2026-07-07T02:00:00+02:00", "latest_start": "2026-07-07T02:30:00+02:00"}
```

(and [much more](../devices.md#announce-start-report))

```bash
curl -X POST "http://localhost:8321/simple/devices/dishwasher/announce?source=my-script"
```

```text
1
```

```bash
mosquitto_pub -h localhost -t flexd/devices/my-script/dishwasher/announce -m '{}'
```

MQTT has no answers. What flexd recommends stands on topics that stay up to date, for as long as the load waits:

```text
flexd/plan/devices/dishwasher/start_at 2026-07-07T02:00:00+02:00
flexd/plan/devices/dishwasher/latest_start 2026-07-07T02:30:00+02:00
flexd/plan/devices/dishwasher/start_now 0
```

## Report

It runs. flexd takes that as it is, announced or not, and plans the rest of the house around it. Saying it again changes nothing.

```bash
curl -X POST http://localhost:8321/api/v1/devices/dishwasher/running \
  -H "Content-Type: application/json" -d '{"source": "my-script"}'
```

```json
{"id": "dishwasher-1", "state": "running", "ready_at": "2026-07-06T20:00:00+02:00"}
```

```bash
curl -X POST "http://localhost:8321/simple/devices/dishwasher/running?source=my-script"
```

```text
1
```

```bash
mosquitto_pub -h localhost -t flexd/devices/my-script/dishwasher/running -m '{}'
```

```text
flexd/plan/devices/dishwasher/phase running
```

With `program` when it is another one than the usual, and `started_at` when it has been running for a while.

## Finished

```bash
curl -X POST http://localhost:8321/api/v1/devices/dishwasher/done
```

```json
{"id": "dishwasher-1", "state": "done"}
```

```bash
curl -X POST http://localhost:8321/simple/devices/dishwasher/done
```

```text
1
```

```bash
mosquitto_pub -h localhost -t flexd/devices/my-script/dishwasher/done -m '{}'
```

```text
flexd/plan/devices/dishwasher/phase done
```

## A machine flexd does not know

Say what it draws and how long it runs, and flexd counts with it from the first report on:

```bash
curl -X POST http://localhost:8321/api/v1/devices/pool-pump/running \
  -H "Content-Type: application/json" -d '{"source": "my-script", "name": "Pool pump", "power_w": 800, "duration_min": 120}'
```

```json
{"id": "pool-pump-2", "name": "Pool pump", "state": "running", "ready_at": "2026-07-06T18:00:00+02:00"}
```

```bash
curl -X POST "http://localhost:8321/simple/devices/heater/running?source=my-script&power_w=2000&duration_min=30"
```

```text
1
```

```bash
mosquitto_pub -h localhost -t flexd/devices/my-script/sauna/running -m '{"power_w": 6000, "duration_min": 90}'
```

```text
flexd/plan/devices/sauna/phase running
```

The page then shows it with the button *Keep it as a machine*. Unless somebody presses that, flexd forgets it a week after its last run. For a machine that is described the three
values do nothing, so an automation can always send them.

Without them an unknown id is refused, so that a mistyped one does not become a machine:

```bash
curl -X POST http://localhost:8321/api/v1/devices/dishwahser/running \
  -H "Content-Type: application/json" -d '{"source": "my-script"}'
```

```json
{"detail": "no need or device 'dishwahser'; devices: dishwasher, heater, pool-pump, sauna. Or, to report a machine flexd does not know, say power_w and duration_min"}
```

Over MQTT the same words come on `flexd/devices/my-script/dishwahser/error`.

## More

[All calls for machines](../devices.md), [energy without a program](agents.md#1-register-an-ev-charging-demand), and ready-made files for [Home Assistant](home-assistant.md), [Node-RED](node-red.md),
[ioBroker](iobroker.md) and [Loxone](loxone.md).

What the plan says for battery, sun, grid and the loads EMHASS plans by itself: [the values of the house](../emhass.md#what-the-plan-says-for-the-house), `GET /simple/house/values`.
