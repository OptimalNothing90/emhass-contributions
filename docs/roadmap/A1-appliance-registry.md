# A1: one registry for every need in the house

Branch `feat/appliance-registry` in this repo. Needs F4 and F6. Card FLEXD-1. Size M.
A4 plans what this package stores; A5 adds chains and exclusive groups.

## Why

A home has several machines that can wait: dishwasher, washing machine, dryer, and more over time. Each has
a hard end: the dishes must be ready to unload at breakfast. Owner's decisions of 2026-12-25:

- flexd is the **registry**. Any number of machines announce what they need and by when.
- All open needs are planned **together**, with the car, the heat pump and the battery.
- Each machine gets **good times back**. The household starts it. flexd controls nothing here.

Today flexd knows a demand (energy, power, deadline) and templates that create one. It has no notion of a
device, of a program, or of a run that somebody has taken in hand.

## The model

One registry, two kinds of need. No second registry for appliances.

| Object | Holds |
|---|---|
| **Device** | identity, programs, `ready_by` rules by time of day, quiet windows. Any number |
| **Need** | one run: its own id, device, source, window, state, revision, and one requirement |
| Energy requirement | remaining energy, minimum and maximum power, modulating or not: car, pool pump. Today's demand |
| Program requirement | duration, power profile with its step length: dishwasher, washer, dryer |
| **Standing rule** | creates an ordinary need every day, as `standing.py` already does |

- **Announce.** Loading a machine creates a need: device, program (or its default), `ready_by` (hard, or from
  the device's rule), optional `not_before`. One button press is enough. A device has at most one program need
  that has not ended; pressing again changes nothing.
- The need keeps a copy of the program as it was when announced.
- `max_demands` limits active needs, not devices.

**Program data.** Duration is required, because without it no latest start exists. For programs that vary,
it is an upper bound, and its origin is stored (written by hand, learned). With energy and duration but no
profile, the answer carries `estimate: true`, and a power limit counts as kept only when a peak is given.

**State.**

| State | Meaning |
|---|---|
| `open` | waits for a choice; the suggested time may still move |
| `set` | the household has taken a time, e.g. as the machine's own delay. Reserved |
| `running` | an actual start was reported |
| `done`, `cancelled`, `missed` | ended |

Time alone proves nothing. A `set` need whose start has passed without a report stays reserved for its
duration and carries `execution_unknown`. A later report wins, also over `missed`: a machine that is running
is always accepted. The chosen and the actual start are stored separately.

## Answer for each need

| Field | Meaning |
|---|---|
| `start_at`, `ready_at` | the suggestion, from A4. Never in the past, never beyond `ready_by` |
| `latest_start` | from duration, `ready_by`, quiet windows and `not_before`. flexd computes it itself, so it is there when EMHASS is down. An **upper bound, not a reservation**: two machines can have the same one |
| `state`, `reason`, `execution_unknown`, `estimate` | |

When no valid time is known, there is no `start_at`, and `reason` says why. flexd never shortens a program and
never moves a deadline. Being ready in fact is up to the household; flexd can only say when to start.

## Start here

- `audits/2026-12-25-appliance-model.md`.
- `prototypes/flexd/src/flexd/`: `registry.py` (persistence, ownership, revision), `models.py`, `templates.py`,
  `standing.py`, `config.py`, `transports/`.

## Steps

1. Device and need in the registry, with today's demand, template and standing APIs kept as adapters on top.
2. A planning generation, separate from `revision`: every change that affects feasibility raises it.
   `revision` stays the same when a live demand is declared again, so it cannot serve for this.
3. Clock rules become dated UTC instants once, with the configured time zone. On the spring change a time
   that does not exist is refused; in autumn the next future occurrence counts (`_next_occurrence` gets both
   wrong today). Quiet windows span midnight. Durations are counted in UTC. A `not_before` that leaves no room
   is an error.
4. `latest_start`, `missed` and `execution_unknown` are evaluated by flexd's own clock, between planning
   cycles and right after a restart. They do not wait for EMHASS.
5. Calls on REST and the simple API: devices, announce, `set`, `running` (with time), `done`, `cancel`, list
   all needs. Devices come from `flexd.yaml`; creating them through the API can wait.

## Done when

- `python -m pytest -q` passes in `prototypes/flexd`, with tests for:
  - eight devices from YAML with needs in all states at once, before and after a restart;
  - `latest_start` with a 4 h program for 06:30 in Berlin: 01:30 on 2027-03-28, 02:30 summer time on
    2026-10-25; a 2 h program does not cross the change and proves nothing;
  - loaded at 21:00 for 06:30; a quiet window over midnight; no room between `not_before` and `ready_by`;
  - a latest start that passes between two cycles, and while flexd is down;
  - button pressed twice; a second need while the first is open; a start reported after `missed`;
  - today's clients: the existing API tests pass unchanged.

## Outcome

2026-12-25, branch `feat/appliance-registry`. For users: `prototypes/flexd/docs/devices.md`.

- `python -m pytest -q`: `648 passed, 1 warning`, 71 of them new in `tests/test_devices.py`. The tests of the
  demand, template and standing APIs are unchanged.
- **One expected value above is wrong.** Four hours before 06:30 on 2026-10-25 in Berlin is 02:30 winter time
  (`02:30+01:00`), not summer time: 06:30+01:00 is 05:30 UTC, minus four hours is 01:30 UTC, and the clock
  changed at 01:00 UTC. 01:30 on 2027-03-28 is right. The review came to the same result.
- `bash tests/e2e/test_compose_smoke.sh` against `v0.21.0`: `E2E OK`. A washer announced before flexd's
  container was replaced is still there afterwards: `washer after a restart: open, 209 min left`. The plan of
  the two demands beside it is the same as before.
- Codex review with `gpt-6.2-sol`: 14 findings. Fixed: a report on an old need gave a device two live ones,
  a repeated report after the end began a new run, the generation lagged behind the clock, a missed need
  blocked one that fits, ids of runs, devices and demands could meet, three errors around the spring change,
  a damaged entry that stopped every read, a date in the year 1, and two leftovers in F6 (a run whose
  plan EMHASS failed to store, an `on` sent after its end). Checked and not a defect: `not_before` of a rule
  staying when `ready_by` is given.

Decisions:

- `Demand` stays the energy need and is not wrapped. A program need is a second class in the same registry:
  one file, lock, limit, id counter and generation. `GET /api/v1/needs` shows both kinds.
- The generation is derived from what can be planned and read together with it (`Registry.snapshot`). So a
  change by the clock counts as well, and a repeated declaration does not.
- Any client may report on any device. Devices come from flexd's configuration, so nobody can take an id from
  somebody else, and a report must not be refused because another client announced the need.
- A `set` run without a report ends as `done` with `execution_unknown`, when its time is over. A later
  report corrects it.
- Needs without room are refused when `not_before` or quiet windows cause it. When the time is simply too short, the
  need is created as `missed`: the household learns when the machine would be ready, and can start it.
- Program needs do not reach EMHASS yet. That is A4, and `start_at` says so until then.

For A4: branch `feat/start-suggestions` was written for the earlier cut of this package. It has a tested dry-run
call, sequence loads that keep a decided run in place, and costs from fixed starts. It is not merged.

Not run: a device interface of a real machine.
