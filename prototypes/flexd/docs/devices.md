# Machines with a program

Dishwasher, washing machine and dryer can often wait, but they have a hard end: the dishes have to be
ready to unload at breakfast. flexd keeps the list of these machines and of what they need. **The
household starts them.** flexd switches nothing here, and nobody should switch the mains of such a
machine; the manuals forbid it
([evidence](../../../audits/2026-12-25-appliance-model.md#how-the-machines-can-be-controlled)).

**State of this feature:** flexd registers needs and tells the last possible start. It does not plan a
good start time yet, so `start_at` stays empty until somebody has taken a time, and these needs are not
part of EMHASS's plan. That is the next package on the
[roadmap](../../../docs/roadmap/A4-joint-start-times.md).

| Device | Use |
|---|---|
| Runs a program once, must not be interrupted | this page |
| May be switched on and off at any time (pump, water heater) | a demand and its `on` value |
| Modulates (heat pump, wallbox) | a demand with `modulating: true` and its `setpoint` |

## Describe the machines

```yaml
devices:
  - id: dishwasher
    programs:
      - id: eco
        profile_w: [2100, 600, 100, 100, 100, 100, 2100, 50]   # mean power per step
        step_min: 15
      - id: quick
        energy_wh: 900         # no profile known: energy and duration do
        duration_min: 60
        peak_w: 2200           # optional
    default_program: eco       # the first one when left out
    deadline_rules:            # ready by when, by the time of day it is loaded
      - {if_started_between: "06:00-12:00", finish_by: "15:00"}
      - {if_started_between: "12:00-06:00", finish_by: "06:30", not_before: "21:30"}
  - id: dryer
    programs: [{energy_wh: 2000, duration_min: 120}]
    quiet: ["22:00-06:00"]     # it must not run then, not even a phase without power
```

A program needs a duration, because without it nobody can say when to start. If runs differ in length,
give the longest. There can be any number of devices; `max_demands` limits what is needed at the same
time.

## Announce, start, report

| What happens | Call |
|---|---|
| The machine is loaded | `POST /api/v1/devices/dishwasher/announce` with `{"source": "agent"}`. Optional: `program`, `ready_by`, `not_before` |
| Somebody has taken a time, for example as the machine's own delay | `POST /api/v1/needs/dishwasher/set` with `{"start": "02:15"}` |
| It runs | `POST /api/v1/needs/dishwasher/running` with `{"source": "agent"}`, optionally `started_at` |
| It has finished | `POST /api/v1/needs/dishwasher/done` |
| Not today | `POST /api/v1/needs/dishwasher/cancel` |
| Overview | `GET /api/v1/devices`, `GET /api/v1/needs` (`?ended=true` adds the last seven days) |

Under `needs/` you can use the id of the need or of the device; the device means its newest need. Times
are ISO 8601 with an offset, or `HH:MM` for the next occurrence. The answer always has dates and offsets.

- While a device has a need that has not ended, **announcing again changes nothing** and returns that need.
- `latest_start` is the last moment to be ready in time, with quiet windows counted in. flexd computes it by
  itself, also while EMHASS is down. It is an upper bound and not a reservation: two machines can have the
  same one.
- `misses_ready_by` says that a time that was taken, or a late start, ends after `ready_by`.
- `estimate` is true when the program has no profile.
- A time that the spring clock change skips is refused with `422`. In autumn the next occurrence counts.

| State | Meaning |
|---|---|
| `open` | waits for somebody to take a time |
| `set` | a time was taken. When it has come and nobody reported, `execution_unknown` is true: the machine probably runs, flexd does not know |
| `running` | reported. It ends by itself after the program's duration |
| `done`, `cancelled` | ended |
| `missed` | the last possible start passed while the need was open |

**A machine that runs is always accepted**: after `missed`, without an announcement, and beyond any limit.
Any client may report on any device; `source` only records who announced it.

One machine has one run at a time. A report on an old need counts for the current one. Repeating "it runs"
is the same run, also up to half an hour after its time was up; after `done` it is a new one.

## One value per URL

For clients such as Loxone, always about the newest need of the device:

| Call | Answer |
|---|---|
| `POST /simple/devices/dishwasher/announce?source=loxone` | `1` |
| `POST .../set?start=02:15`, `POST .../done`, `POST .../cancel` | `1` |
| `POST .../running?source=loxone` | `1`, or `late` when it will not be ready in time |
| `GET .../state` | a state from above, or `none` |
| `GET .../latest_start`, `.../start_at`, `.../ready_at` | time with date and offset, `-` for none |
| `GET .../latest_start_in_min`, `.../start_at_in_min`, `.../ready_at_in_min` | whole minutes until then, `-1` for none or passed |
| `GET .../reason` | text, `-` for none |
