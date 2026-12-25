# A1: a registry for any number of appliances, with a good start time for each

Branch `feat/appliance-registry` in this repo. Needs F4 and F6. Card FLEXD-1. Size L.

## Why

A home has several machines that can wait: dishwasher, washing machine, dryer, and more over time. Each
has a hard end: the dishes must be ready to unload at breakfast. Owner's decisions of 2026-12-25:

- flexd is the **registry**. Any number of machines announce what they need and by when.
- All open needs are planned **together**, with the car, the heat pump and the battery.
- Each machine gets **good times back**. The household starts it. flexd controls nothing here.

Today flexd offers a running on/off setpoint per step. For a program that is wrong in kind, and in a
rolling simulation it gave a 1.4 kWh job 11.0 kWh.

## The model

**Device.** Kept in the registry, any number (`max_demands` still applies to open needs).

| Field | Meaning |
|---|---|
| `id`, `name` | |
| `programs` | per program a power profile, or energy and duration. One is the default |
| `ready_by` rules | by time of day: loaded in the evening, ready 06:30; loaded in the morning, ready 15:00 |
| `quiet` | windows in which it must not run, e.g. the dryer at night |
| `group` | optional shared limit: washer and dryer on one circuit, or "one at a time" |

A device can be defined in `flexd.yaml` or through the API. Today's `templates` become devices.

**Need.** One run of one device, created when somebody loads the machine: device, program, `ready_by`
(hard), optional `not_before`, optional `after` (the dryer follows the washer). One button press is
enough, because the device knows its defaults. A device has at most one open need; pressing again changes
nothing.

**Life of a need.**

| State | Meaning | In the plan |
|---|---|---|
| `open` | waits for its start; the suggested time may still move | one block between now and `ready_by` |
| `set` | the household has taken a time, e.g. as the machine's own delay | fixed at that time |
| `running` | reported, or the time of a `set` need has come | what is left, from now |
| `done`, `cancelled` | | no |
| `missed` | nobody started it by `latest_start` | no; the household is told what "now" would mean |

**Answer, for every open need, after each planning cycle.**

| Field | Meaning |
|---|---|
| `start_at`, `ready_at` | the suggested time |
| `latest_start` | `ready_by` minus duration, earlier if a quiet window or `after` forces it. flexd computes it itself, so it is there when EMHASS is down |
| `state`, `reason` | why there is no `start_at`, or that it cannot be ready in time |
| `estimate` | true when no power profile is known |

Times are dated instants with their offset. No answer names a start after `latest_start`.

## Rules

1. **Together.** One solve holds all open needs. Two machines never get the same cheap hour when the limits
   do not allow both.
2. **One bad need never costs the others their plan.** EMHASS answers "infeasible" for the whole house when
   one block does not fit. flexd checks each need, each group and each `after` chain before the solve. If
   the solve still fails, it leaves out the need with the least room, reports it, and solves again.
3. **Calm times.** People read the time and make plans. Keep a suggestion unless the new one saves more than
   a threshold (setting) or the old one is no longer possible.
4. **Reality wins.** A machine that is already running is always accepted. The chosen and the actual start
   are stored separately; a late start moves the end, and the answer says that `ready_by` is missed.
5. **A new need is answered soon.** Registering one triggers a solve. Until it is done the answer carries
   `latest_start` and `reason: planning`.
6. **Needs survive** a restart of flexd.

## Start here

- `audits/2026-12-25-appliance-model.md`: which EMHASS model fits, what a running program needs, and the
  measured solve times with up to 15 machines.
- `prototypes/flexd/src/flexd/`: `registry.py` (persistence, revisions, ownership), `templates.py`
  (finish rules by time of day), `models.py`, `aggregator.py`, `scheduler.py` (`notify_change`),
  `transports/`.
- Upstream: `docs/passing_data.md` for sequence loads (a list as nominal power) and
  `deferrable_load_groups`.

## Steps

1. Devices and needs as their own types in the registry, next to today's demands. Pool pumps, cars and
   standing demands keep working as they do.
2. Clock times become instants once, when the need is created. On the spring change a time that does not
   exist is refused with a reason; in autumn the next future occurrence counts. `_next_occurrence` in
   `templates.py` gets both wrong today. A `not_before` after `ready_by` is an error.
3. Payload: every open need is a sequence between now and `ready_by`; quiet windows cut its window, and
   phases with zero watts count as running. `set`: a window of exactly its length. `running`: only the
   remainder by time overlap, starting at step 0. Everything else is not in the payload; zero hours does not
   switch a sequence off. A program longer than the horizon is refused, because EMHASS cuts it off silently.
4. `after`: plan the first machine, then give the second one the window behind it. Say in the outcome how
   far this is from planning both freely.
5. Solve time: a limit per cycle (setting, default 45 s as in EMHASS). When it is reached and EMHASS returns
   a plan, use it; when it does not, keep the last suggestions as long as they are still possible.
6. Calls on REST, simple API and MQTT: define a device, announce a need, set a time, running, done, cancel,
   list all needs with their times. Plain-text answers for Loxone, one value per URL.
7. Rewrite the dishwasher examples in `docs/clients/` and drop the warnings that point to this package. The
   guide says which kind of device uses a setpoint and which uses times.

## Done when

- `python -m pytest -q` passes in `prototypes/flexd`, with tests for:
  - eight devices with open needs at once: every need has a time, each block is whole and in time, and the
    limits hold; one device is then `set`, one `running`, one `cancelled`, and the rest is planned again;
  - one need that cannot fit beside seven that can: seven times and one reason;
  - washer and dryer in one group, and the dryer `after` the washer;
  - loaded at 21:00 for 06:30, over midnight, and on both clock-change days;
  - EMHASS down from announcement to `latest_start`; a restart in every state;
  - each run is delivered exactly once over a day of re-solves;
  - a noisy forecast does not move a suggestion back and forth;
  - a start 20 minutes late on a 30 minute grid.
- For the audit's example with a single machine, `start_at` is the start that trying every start finds.
- The compose smoke test takes three devices through a day against EMHASS `v0.21.0`; two get times, one
  is refused with a reason.
- Demands that do not use this send the same payload as before (test).
