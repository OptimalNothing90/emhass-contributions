# Start times for machines with a program

Dishwasher, washing machine and dryer can often wait, but they have a hard end: the dishes have to be
ready to unload at breakfast. For them flexd **suggests start times, and the household starts the
machine**. flexd controls nothing here: you, the machine's own timer or your home automation takes the
time and uses it. Do not switch the mains of such a machine; the manuals forbid it
([evidence](../../../audits/2026-12-25-appliance-model.md#how-the-machines-can-be-controlled)).

| Device | Use |
|---|---|
| Runs a program once, must not be interrupted | this page: ask, start, confirm |
| May be switched on and off at any time (pump, water heater) | a demand and its `on` value |
| Modulates (heat pump, wallbox) | a demand with `modulating: true` and its `setpoint` |

## Switch it on

```yaml
start_suggestions:
  enabled: true          # or FLEXD_START_SUGGESTIONS_ENABLED=true
templates:
  - id: dishwasher
    # mean power in W per 15 minutes, read from a metering plug
    profile_w: [2100, 600, 100, 100, 100, 100, 2100, 50]
    profile_step_min: 15
    deadline_rules:      # when it has to be finished, by the time you ask
      - if_started_between: "06:00-12:00"
        finish_by: "15:00"
      - if_started_between: "12:00-06:00"
        finish_by: "06:30"
  - id: dryer            # no profile known: energy and duration do, the answer is an estimate
    nominal_power_w: 1000
    energy_wh: 2000
    duration_min: 120
    quiet: ["22:00-06:00"]
```

EMHASS `v0.18.7` or later is needed for the dry runs. flexd's EMHASS must know your real prices and
forecasts (`runtime_params_provider`), or the answer is a good start time for another house.

## Ask

```bash
curl -X POST http://<flexd-host>:8321/api/v1/suggestions \
  -H "Content-Type: application/json" -d '{"machine": "dishwasher"}'
```

| Field | Meaning |
|---|---|
| `machine` | a template, or any id of your own together with `program` |
| `program` | `{"profile_w": [...], "step_min": 15}` or `{"energy_wh": 1300, "duration_min": 120}`. Without a duration nobody can say when to start, so it is required |
| `ready_by` | when the machine must be **finished**, hard. `"06:30"` means the next 06:30; otherwise ISO 8601 with offset. Default: the template's `deadline_rules` |
| `not_before` | optional, in the same form. Later than `ready_by` is an error |
| `quiet` | optional, `["22:00-06:00"]`: the program must not run then, not even its phases without power |

```json
{
  "id": "4f1c09d2a7be",
  "machine": "dishwasher",
  "ready_by": "2026-07-07T06:30:00+02:00",
  "latest_start": "2026-07-07T04:30:00+02:00",
  "best": {"start": "2026-07-07T02:00:00+02:00", "end": "2026-07-07T04:00:00+02:00", "extra_cost": 0.2494},
  "alternatives": [{"start": "2026-07-07T03:00:00+02:00", "end": "...", "extra_cost": 0.2546}],
  "now": {"start": "2026-07-06T21:00:00+02:00", "end": "...", "extra_cost": 0.4461},
  "ready_if_started_now": "2026-07-06T23:00:00+02:00",
  "estimate": false,
  "valid_until": "2026-07-06T22:00:00+02:00",
  "reason": null
}
```

- `latest_start` is flexd's own arithmetic and there even when EMHASS is down. **No start in an answer is
  later.** It is `null` only when the program cannot be ready in time any more; `reason` then says so,
  and `ready_if_started_now` when it would be.
- `extra_cost` is what the house pays more than without the program, in the currency of your prices,
  battery and PV included.
- `now` is `null` when starting now is not allowed (quiet, `not_before`, too late).
- `best` can be `null` with a `reason`: planner unreachable, no usable forecast, no start fits.
- An answer reserves nothing. Two machines can get the same hour; confirming settles that.
- A time that the spring clock change skips is refused (`422`). In autumn the next occurrence counts.

With `ts_round: nearest` EMHASS plans from the next step on in the second half of each step. A relay that
writes `first_step_start` for the current step only then gets `no usable inputs` in answers from that
half. Let it write the document for the coming step in time, or use `ts_round: first` on both sides.

## Confirm (optional)

Tell flexd which start you chose, and EMHASS plans battery, car and heat pump around it:

```bash
curl -X POST http://<flexd-host>:8321/api/v1/runs -H "Content-Type: application/json" \
  -d '{"answer": "4f1c09d2a7be", "source": "agent", "start": "best"}'
```

`start` is `best`, `latest`, `now` or a time. flexd never moves a confirmed run.

- **`409`** means that the house has no plan with this start any more, because another machine took the
  hour or the start has passed. Nothing is stored, and `suggestion` in the reply is a new answer.
- When the planner cannot be asked, the run is accepted unchecked: the household decides.
- Confirming the same start twice changes nothing.

| Then | Call |
|---|---|
| The machine really started (also without asking first) | `POST /api/v1/runs/running` with `{"machine": "dishwasher", "source": "agent"}`, optionally `started_at`. Always accepted. The reply has the new `end` and `misses_ready_by` |
| No report | the run counts as started at the chosen time, because the machine keeps the timer |
| Cancelled, or finished early | `DELETE /api/v1/runs/dishwasher?source=agent` |
| Finished on time | nothing: it leaves the plan by itself |
| What is planned or running | `GET /api/v1/runs` |

If your load forecast already contains the machine's usual consumption, a confirmed run counts twice.

## The same as plain text

One value per URL, for clients such as Loxone:

| Call | Answer |
|---|---|
| `POST /simple/programs/dishwasher/ask` (`?ready_by=06:30&quiet=22:00-06:00`) | `1` when there is a best start, `0` when not |
| `GET .../best`, `GET .../latest_start` | the time with date and offset, `-` for none |
| `GET .../best_in_min`, `GET .../latest_start_in_min` | whole minutes until then, `-1` for none or passed |
| `GET .../extra_cost`, `GET .../reason`, `GET .../state` | cost of the best start; why there is none; `none`, `planned` or `running` |
| `POST .../confirm?source=loxone&start=best` | `1`; `409` when it no longer fits, then ask again |
| `POST .../running?source=loxone` | `1`, or `late` when it will miss its time |
| `POST .../finished?source=loxone`, `POST .../cancel?source=loxone` | `1` |

The `GET` calls read the last answer and cost nothing. `ask` makes EMHASS solve several times and
takes some seconds: call it when somebody loads the machine, not in a polling loop.

## The same over MQTT

Publish to `flexd/programs/<source>/<machine>/ask`, `confirm`, `running`, `finished` or `cancel`, with the
JSON fields from above or an empty payload. The reply comes on `flexd/programs/<source>/<machine>/answer`,
not retained, with `action` and either the fields from above or `error` (and `suggestion` on a conflict).
