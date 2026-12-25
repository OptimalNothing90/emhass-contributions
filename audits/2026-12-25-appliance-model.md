# Appliances: how EMHASS should plan them and what flexd lacks

Dishwasher, washing machine, dryer: needed spontaneously, returning every few days, and often able to
wait some hours. Date 2026-12-25, EMHASS 0.21.0 from PyPI, synthetic data, no appliance hardware.

**Result.** Plan a program as a *sequence load* (a list of powers as nominal power), and answer with a start
time instead of a setpoint per step. **flexd must not control such a machine today:**
a 1.4 kWh dishwasher job was given 11.0 kWh in a rolling simulation, because one-off demands never count
what they already received.

## Which EMHASS model

Program 1.31 kWh in 2 h, 15 minute powers `[2100, 600, 100, 100, 100, 100, 2100, 50]` W, loaded at 07:00,
due 17:00, PV peak 3 kW, dynamic price. Cost is what the real profile adds at the chosen start. Starting
at once costs 0.443 EUR.

| Model | 15 min steps | 30 min steps | Remark |
|---|---|---|---|
| Sequence | 12:15, 0.105 EUR | 10:00, 0.105 EUR | equals the best start found by trying all |
| One constant block, average power | 09:00, 0.182 EUR | 09:00, 0.171 EUR | wrong start |
| One constant block, peak power | 11:45, 0.105 EUR | 11:00, 0.105 EUR | plans 4.2 kWh instead of 1.31 |

- Both keep the program in one piece and solve in about 0.1 s.
- A window one step too short makes the plan for **the whole house** infeasible, in both models. A sequence
  longer than the whole horizon is cut off instead (read in `optimization.py`, not run). The window limits
  power, so a first or last phase with zero watts may lie outside it.
- A sequence ignores `operating_hours`. Zero hours does not switch it off; it has to leave the payload.

## A program that is already running

The remainder stays in place when the full profile goes out with `def_current_state` and the completed
steps (`def_current_operating_timesteps`), or when only the remainder goes out with a window that starts
now and has exactly its length. Completed steps alone let EMHASS **postpone** the remainder;
`def_current_power` alone is ignored. A deadline earlier than the remaining length is infeasible, so the
end is the later of the two.

## Several machines, a car and a battery

Dishwasher, washer, dryer, car and a 10 kWh battery solved in 0.3 to 4.3 s. A load group below a single
machine's peak is infeasible. A grid limit of 1.5 kW without PV ran for 119 s.

More machines, 15 minute steps, 24 h, random deadlines, relative gap 1 %, on a machine busy with other
work. Every program was planned whole and in time in each run:

| Appliances | Car and battery | Grid limit | Solve |
|---|---|---|---|
| 3 | yes | 17 kW | 8.9 s |
| 6 | yes | 17 kW | 16.1 s |
| 6 | yes | 7 kW | 9.6 s |
| 10 | yes | 17 kW | 2.8 s |
| 10 | yes | 7 kW | 3.9 s |
| 10 | no | 17 kW | 41.6 s |
| 15 | yes | 17 kW | 4.4 s |

The time does not grow with the number of machines, but it varies a lot. One run each; a caller needs a
time limit and an answer for when it is reached.

## The start time wanders

With 15 % PV noise the planned start moved 12.8 times in 15 solves. Keeping the old start unless the new
one saves more than 0.02 EUR moved it 0 times and cost nothing. No EMHASS parameter does this. flexd has to
keep a suggestion unless a new one is clearly better. A startup penalty on a sequence load raises a `TypeError` in 0.21.0
(davidusb-geek/emhass#1507, fix in #1508).

## Not everything fits

Checked with solves on 2026-12-25, after a review:

- `deferrable_load_groups` with `max_power` works with sequences: two dishwashers under 2500 W were
  staggered, 2200 W at most.
- `mutual_exclusion` looks at power. A program `[2000, 0, 0, 0, 2000]` let a second machine run in its
  middle. Windows work the same way.
- Three needs in an exclusive group, A only at step 0, B and C both needing two of the steps 1 to 3:
  infeasible. Without A still infeasible, without C solved. Dropping the tightest need is the wrong rule.
- The same case with `deferrable_load_max_cost` of 100 each solves at once and returns A and B. That is a
  usable diagnosis. It does not promise the largest possible set.

## A machine nobody has loaded yet

Leave it out of the optimiser. A deferrable load tells EMHASS that the job follows its time, which an
unloaded machine will not do. The habit belongs in the load forecast. Once the machine is loaded, the run
must be taken out of that forecast, or it counts twice (`sensor_power_load_no_var_loads`).

## What flexd lacks

1. One-off demands never subtract delivered energy (`templates.py`, `scheduler.py`: only standing
   demands accrue).
2. `interruptible: false` is stored and ignored (`aggregator.py`).
3. A job that no longer fits is shortened to the window and later set to zero hours while the state stays
   `ok`. The machine then never runs. Only the REST view shows it (`truncated`, `unschedulable`); the simple
   API and MQTT do not.
4. One power and one energy per demand, no profile.
5. No states for a run (armed, committed, running, finished), no real start time.
6. Every new plan replaces the old start.
7. Output is a power per step. A machine needs one start time.
8. A trigger after the finish time silently moves to the next day.

## How the machines can be controlled

From documentation, not tried on a device.

| Machine | Path |
|---|---|
| Home Connect dishwasher | The user loads it, chooses the program and arms remote start. One start command with `BSH.Common.Option.StartInRelative`; the machine keeps the timer. |
| Home Connect washer, dryer | The same with `FinishInRelative`, which names the end |
| Any machine with a delay button | Notification "set the delay to 3 h" |
| Machine without either | Notification with a start time |

- Arming has to be done at the machine and usually lapses after 24 h
  ([states](https://api-docs.home-connect.com/states/)); on Bosch dishwashers opening the door ends it
  ([manual](https://media3.bosch-home.com/Documents/9001397770_C.pdf)).
- **Do not switch the mains.** Bosch dishwasher manuals forbid external switching devices
  ([example](https://media3.bosch-home.com/Documents/9001775369_A.pdf)). A metering plug stays on.
- Because the machine keeps the timer, a flexd or network failure does not strand the load.
- The German insurers' loss institute has advised against running such machines at night or with nobody
  at home ([IFS, 2018](https://www.ifs-ev.org/archiv/pressemitteilungen/1805_PM_IFS_Brandursachen_Elektrogeraete.pdf)).
  For a dryer that is the default.
- Local Home Connect access exists as community projects; the official cloud API allows 1000 requests a
  day ([limits](https://api-docs.home-connect.com/general)).

## Method

The EMHASS runs call the function behind the dry-run route, as in `ev-model/run.py`. The 11.0 kWh run uses
flexd's own `TemplateManager`, `Registry` and `build_runtimeparams` and solves every 30 minutes; it was
run twice with the same result. Not run: flexd's scheduler and transports, Docker, any appliance
interface. The scripts are not published; package A1 covers the case with tests.
