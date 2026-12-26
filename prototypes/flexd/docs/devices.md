# Machines with a program

Dishwasher, washing machine and dryer can often wait, but they have a hard end: the dishes have to be
ready to unload at breakfast. flexd keeps the list of these machines and of what they need, plans them
together with everything else in the house, and says when to start each one. **The household starts
them.** flexd switches nothing here, and nobody should switch the mains of such a
machine; the manuals forbid it
([evidence](../../../audits/2026-12-25-appliance-model.md#how-the-machines-can-be-controlled)).

| Device | Use |
|---|---|
| Runs a program once, must not be interrupted | this page |
| May be switched on and off at any time (pump, water heater) | a demand and its `on` value |
| Modulates (heat pump, wallbox) | a demand with `modulating: true` and its `setpoint` |

## Describe the machines

```yaml
devices:
  - type: dishwasher           # or washing-machine, dryer
```

A type brings a name and typical programs. They are estimates (`estimate: true`), good enough to find the right
hour. **A `dryer` also brings times**: quiet from 22:00 to 06:00, ready by 22:00, or by 14:00 the next day when it is
loaded after 17:00. Each of the two counts until you give your own: other rules leave the night quiet, and only
quiet hours of your own, or `quiet: []`, open it. `safety` in `GET /api/v1/devices` has the quiet hours of the type, the reason, and whether the machine keeps
them. [Why](clients/home-assistant.md#the-dryer-at-night-and-when-nobody-is-home).

Better than typical programs are those of your own machine:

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
    deadline_rules:            # ready by when, by the time of day it is loaded; without
                               # them the house's: in the morning by 18:00, else by 06:30
      - {if_started_between: "06:00-12:00", finish_by: "15:00"}
      - {if_started_between: "12:00-06:00", finish_by: "06:30", not_before: "21:30"}
  - id: dryer
    programs: [{energy_wh: 2000, duration_min: 120}]
    quiet: ["22:00-06:00"]     # it must not run then, not even a phase without power
```

A program needs a duration, because without it nobody can say when to start. If runs differ in length,
give the longest. There can be any number of devices; `max_demands` limits what is needed at the same
time.

**Two people at once:** every machine has a `version`. Send it as `If-Match` with the `PUT`, and flexd answers `412` when
somebody else has changed the machine since you read it. The page does so.

**Without the file:** clients can add machines too, `PUT /api/v1/devices/dryer` with the same definition as JSON, for
example `{"type": "dryer", "name": "Dryer"}`. It replaces the whole definition; `DELETE` removes the machine once
it has no open need. `GET /api/v1/devices` shows every machine with its `definition` and `origin`: `file` is
changed in `flexd.yaml` only, `saved` lies in `devices.json` in flexd's data folder. When both describe the
same id, the file counts. `GET /api/v1/device-types` lists what each type brings.

## Let a power meter find the programs

Nobody knows the course of power of their "40 degrees, easy-care". A metering socket that stays on, or a meter in
the circuit, sees every run. Send flexd what the machine draws, whenever the meter has a value:

| Way | Call |
|---|---|
| MQTT | the watts as a plain number to `flexd/devices/<any-name>/dishwasher/power`, not retained |
| REST | `POST /api/v1/devices/dishwasher/power` with `{"watts": 2084.5}`, optionally `at` |
| Simple | `POST /simple/devices/dishwasher/power?watts=2084.5` |

Never let such a socket switch the machine.

- **flexd knows by itself when the machine runs and when it has finished**, also when nobody announced it, and plans the others around
  it. A run has drawn 10 Wh and at some time more than 50 W. It has ended after 20 minutes of rest, and sooner when flexd
  [knows its program](#which-program-runs-and-until-when) or somebody announces the next load. Both times are dated back.
- **What a machine draws while it does nothing is no run**: up to 10 W at once, up to 25 W after an hour, and up to 100 W when it has
  been the same for three hours, such as a lamp, a lock or a display. flexd keeps this for each machine (`meters.json`), and from
  then on 20 minutes of it are enough. Short turns of the drum against creases, less than three minutes and 10 Wh, are no part of the
  program either. So a program that never draws more than 50 W is not seen, and a gentle one whose drum hardly moves for 20
  minutes, without heat, can look like two.
- **Two loads one after the other** are two runs when somebody announces the second one after five minutes of rest. Without a word, a new
  heating phase after five minutes begins the next run when the one before was a whole program that flexd knows, and no longer one
  can still be under way. Else they look like one, up to 20 minutes of rest.
- **Whose run it was:** a run that nobody has announced goes to the load whose turn it is. When its owner says "it is in" only later, the run was
  somebody else's: it gets an entry of its own, and the load is planned as if nothing had run. While the machine draws power, "it is in" is refused.
- **Whole runs are kept** (the last five per program, in `learned.json`), unless somebody called them off or they lasted longer than a
  day. Runs of about the same length, energy and course are one program: 10 % or 10 minutes, 15 % or 50 Wh, and never more
  than 20 % or 50 Wh apart in what they have drawn until the same moment. The typical course is that of a real run, the one with the
  middle energy.
- **One odd run changes nothing.** A run gets the name of the program somebody announced, or of the only one the machine has, when it
  took between 0.8 and 1.35 times as long and between half and twice the energy, and when it is not nearer to another program. Is the
  course of that program known, it has to be like it. Else it was stopped, or something else was chosen at the machine: it is
  kept without a name, and the program stays as it was.
- **Say once which program it was**, when the card of the machine asks, on [the page](page.md#machines), with `PUT /api/v1/devices/dishwasher/learned/135min-1200wh` and
  `{"program": "eco"}`, or through an agent. What a person says counts, however odd the run looks. Until then it can be
  announced under the name flexd gave it.
- **Dishes dry at the end with next to no power, and a meter takes that for the end.** For a `type: dishwasher` a learned program therefore
  counts at least until the end of the one described under the same name, when it can be that one. If yours dries longer, write
  its duration at the device. The run itself is still reported as done when the power is gone.
- A learned course of power replaces a typical one and one of energy and duration. **One that you wrote yourself always
  counts.** `DELETE` on the same address forgets a program.
- **Not learned** is a run that was not seen from its beginning to its end, or one in which a meter that reports regularly was silent for
  more than about six minutes while the machine was on. flexd has seen the beginning when the machine rested for 20 minutes before,
  or when it has told two loads apart.

How exact it is, with made-up curves: start and end are right to one reading, the energy to 1 % at a reading every 10
seconds and 3 % at one a minute. With one every five minutes, or a gap of five minutes, the energy can be off by what the machine draws
in that time, up to 175 Wh while it heats, and twice that for slow readings. Ten seconds to a minute is a good
interval. A meter that only sends changes works too, if it speaks at least once an hour while the machine is on.

### Which program runs, and until when

While the machine runs, flexd compares what it has drawn since its start with the programs it knows, every five minutes. The measure
is the one from above: how far two courses are ever apart in the energy drawn until the same moment.

- **The most likely program gives the time**: `ready_at`. What it can still be instead is in `maybe`, each with its own time. The plan
  counts with the likely one. A dryer that waits for the washing, and "ready by", count with the longest that is still possible.
- One written only as energy and duration has no course to compare. It is ruled out when much more energy was drawn.
- `seen` says how sure it is: `certain` when only one is left, `likely`, or `unknown` when none fits. Then the end is that of the usual
  program, and the run is kept without a name. Without a comparison it is `null`.
- **A program that was announced counts** until the readings clearly contradict it and another one fits. `announced_as` then has its name.
- Typical programs are estimates. They stay possible for longer and are never the most likely one while a learned or written one with
  a course of power fits. So this begins to help with the first learned program.

How often the most likely one is right, with made-up curves of three programs each and heating that lasts 10 % longer or shorter:

| | after 5 min | 15 min | 30 min | 60 min |
|---|---|---|---|---|
| washing machine | 67 % | 67 % | 100 % | 100 % |
| dishwasher | 67 % | 67 % | 95 % | 91 % |
| two dishwasher programs that differ by a quarter of an hour, and a third | 33 % | 33 % | 50 % | 67 % |
| their end, to a quarter of an hour | 67 % | 67 % | 84 % | 100 % |
| dryer | 33 % | 33 % | 48 % | 61 % |

Programs begin alike, so the first minutes are a guess, and a dryer's programs differ only in when they end. The right one was
never ruled out. flexd does not change its mind for a program that ends within the same quarter of an hour.

- **The end:** when only one learned or written program is possible any more and its time is up, five minutes of rest are enough. Else it takes 20, unless the
  next load is announced or heats up, and until then the run goes on, so that nothing that waits for it starts in a pause.
- A meter that falls silent while the machine draws power has not seen the end: flexd then goes by the time of the program and says
  so (the state is `probably-done`), and there is no message.
- A run that had begun before flexd or the meter was there is not compared.

### A machine that is only watched

Many machines cannot be started from outside, and people press the button when they like. Tick "Only watch" on the page, or:

```yaml
devices:
  - {id: washing-machine, type: washing-machine, watch_only: true}
```

It needs no programs. flexd suggests no time and asks for nothing. It says "runs since 22:31, ready about 00:01", and plans the rest of
the house around it. During the first run it can only say that the machine runs; from the second one of the same program on it
knows the end.

## Announce, start, report

The short way, with an answer for every example: [Any automation](clients/any-automation.md).

| What happens | Call |
|---|---|
| When is it best? | `GET /api/v1/devices/dishwasher/recommendation`: best and latest start, program, `delay_min`. Registers nothing |
| The machine is loaded | `POST /api/v1/devices/dishwasher/announce` with `{"source": "agent"}`. Optional: `program` ([`any`](#any-program) for flexd's choice), `ready_by`, `not_before`, [`after`](#one-after-the-other), [`another` and `load`](#several-loads) |
| Somebody has taken a time, for example as the machine's own delay | `POST /api/v1/needs/dishwasher/set` with `{"start": "02:15"}`, `"suggested"` or `"now"`. `program` when it is another one than suggested |
| It runs | `POST /api/v1/needs/dishwasher/running` with `{"source": "agent"}`, optionally `started_at`, and `program` when it is another one. Under `devices/` also with `name`, `power_w` and `duration_min`, for [a machine flexd does not know](clients/any-automation.md#a-machine-flexd-does-not-know) |
| It has finished | `POST /api/v1/needs/dishwasher/done` |
| The load shall not run after all | `POST /api/v1/needs/dishwasher/cancel` |
| Why this time | `GET /api/v1/devices/dishwasher/explain`: what one run costs then, now, at the last moment and at each full hour, how much of it is your own sun, between which starts it makes no difference (`same_cost`), and the limits it is under |
| Another time | `GET /api/v1/devices/dishwasher/choices`: up to three other starts, now, and the best one with up to three other programs flexd may choose, each with what it costs more and which other machines would move. EMHASS plans the house anew for each, which takes some seconds |
| Overview | `GET /api/v1/devices`, `GET /api/v1/needs` (`?ended=true` adds the last seven days) |

Under `needs/` you can use the id of the need or of the device; the device means its newest need. `set`, `running`, `done` and `cancel` are under `devices/`, too. Times
are ISO 8601 with an offset, or `HH:MM` for the next occurrence. The answer always has dates and offsets.

- `program` is the one the times belong to. Choose it at the machine before you set its delay.
- `start_at` is the suggestion while the need is `open`, then the time that was taken or reported. `null` with
  a `reason` when there is none.
- **Announcing again** changes the need of a machine that still waits to what you say this time: another program, another
  `ready_by`. What you leave out stays, so the button pressed twice is one load. Once somebody has taken a time or it runs,
  nothing changes, unless its power meter says that it has been at rest for five minutes: then this is the next load. `announced` in the answer says `new`, `changed` or `unchanged`. With `wait_s` also `changed-since`: somebody else has announced
  it differently while you waited.
- `"loaded": true` says that this load is in the machine now. Only a load that had to wait needs it: a dryer behind a washer, or the next load of
  the same machine. Until somebody has said so, flexd never recommends to start it at once.
- `latest_start` is the last moment to be ready in time, with quiet windows counted in. flexd computes it by
  itself, also while EMHASS is down. It is an upper bound and not a reservation: two machines can have the
  same one.
- `misses_ready_by` says that a time that was taken, or a late start, ends after `ready_by`.
- `running` with `"which": "this"` means the load with this id and no other, and is refused when it is over; `"new"` means one flexd does not know about. Without it a report counts for
  what the machine has to do with now.
- `estimate` is true when the program has no profile of this machine.
- A time that the spring clock change skips is refused with `422`. In autumn the next occurrence counts.

| State | Meaning |
|---|---|
| `queued` | another load is before it, see [Several loads](#several-loads) |
| `open` | waits for somebody to take a time |
| `set` | a time was taken. When it has come and nobody reported, `execution_unknown` is true: the machine probably runs, flexd does not know |
| `running` | reported. For the plan it ends by itself after the program's duration |
| `done` | somebody or a meter has said that it is over |
| `probably-done` | it was started, and the time of its program is up. Nobody has said more. `running` again: it takes longer, 20 minutes at a time |
| `unconfirmed` | a time was taken and is over, and nobody has said that the machine was started: look at it |
| `cancelled` | called off. Also right for one of the two above that turns out never to have run |
| `missed` | the last possible start passed while the need was open. `reason` and `programs` name the programs that still fit |

`phase` says the same in more detail for a machine that waits: `planning`, `suggested`, `now` (its step has begun),
`no-time` (see `reason`), and `unconfirmed` when a time that was taken has come without a report.

**A machine that runs is always accepted**: after `missed`, without an announcement, and beyond any limit.
Any client may report on any device; `source` only records who announced it.

One machine has one run at a time. A report on an old need counts for the current one. Repeating "it runs"
is the same run, also up to half an hour after its time was up; after `done` it is a new one.

`announce` takes `"wait_s": 110` and then answers when there is a start or a reason. `GET
/api/v1/needs/dishwasher?delay_step_min=60` adds `delay_min`, the delay to set on a machine whose button counts in
hours: the nearest step that is not too late and leaves everything else where it is planned, `null` when there is none.
`set` takes it as `{"in_min": 180}`.

## Several loads

Three loads on a Saturday and one machine: announce each one, the later ones with `another`.

```json
{"source": "agent", "another": true, "load": "sports kit", "program": "quick"}
```

- A load that has to wait is `queued`. `expected_start` is an estimate, and `start_at` stays empty so that nothing starts by it: after the loads before it, with a quarter of an hour to change them. It gets
  its real time when the machine is free, and its "ready by" from the rule for that hour, unless you have said one.
- **The machine does not wait for a cheap hour while another load waits for it.** Its suggestion is as soon as possible. When its timer is
  set already, the need says `better_now`: whoever adds the load stands beside the machine.
- `POST /api/v1/needs/<id>/first` says that a load is urgent: before the others, also before one that is suggested and that nobody has decided on, and as
  soon as it can run.
- Starting or setting one that waits means that it is in the machine. A load that ran before it is then done; one that had not begun goes back.
- Nobody has to say that a load is done for the next one to get its turn; the time of the program is enough. A late "done" by the name of
  the machine is about the load that ran. A load whose turn comes at night
  is still there in the morning, with a new time. Cancel it when it was washed elsewhere.
- For the dryer, `after` can name a load that is not washed yet, by the id of its need. With the name of the machine it means its last load that
  no other one waits for.
- `need` of a machine is the load in it, or the first one that waits when it is empty: a dryer whose washing is not washed yet. The others
  are in `queue`, at most ten. Pressing "one more load" twice within five seconds is one load.

## Fewer presses

| What you do | Call | What it saves |
|---|---|---|
| "Loaded, use flexd's time" | `announce` with `"take": true` | The first time flexd finds is taken; no second press. At the step your timer has, see below |
| Wash, then dry | `announce` with `"then": "dryer"` | Both machines in one press |
| A load that waited is in | `POST /api/v1/needs/<id>/loaded`; with `"moved_over": true` what was in there goes on in the dryer | One press for the way from machine to machine |
| Moved over | `running` for the dryer | The washing machine is empty and done as well |
| Taken out | `POST /api/v1/needs/washer/taken-out` | Ends the task; `done` is not needed before |

Nobody has to report `running` or `done` for the plan to go on, and with a [power meter](#let-a-power-meter-find-the-programs) flexd sees both. A time
that was taken and that nobody has confirmed is shown as such, and never as a run.

**The task ends when the drum is empty.** Until then the machine has `to_empty`: which load, since when, and which need takes it over. Only for machines whose
load does not keep (`attended: end`, washing machines). The next load in the machine says that it is empty, too.

**What its own timer can do**: `delay` at the device is `start-in` (hours until it starts), `ready-in` (hours until it is ready), `clock` or `none`, and
`delay_step_min` its steps (60). The need then has `to_set` with exactly what to set, and a time that is taken is one the timer can hit. That works while somebody
stands there, for 15 minutes: when no step fits, or the time is found later, nothing is taken and the household decides. A machine with `none` gets a message when it
has to be started, and no time at which nobody is there.

## Messages

`GET /api/v1/messages`, or the topic `flexd/plan/messages`: what somebody has to do now. Mostly nothing.

- For the **household**, not for a person: washing that nobody has taken out 45 minutes after its end, and a machine without a timer whose time has come.
  One message, one more an hour later (half an hour for a start), and none after that. "Remind me" makes it one more at that time.
- Never at hours when nobody is there or awake (`at_home`); it waits until somebody is. None while the dryer is still busy, none about prices, plans, or runs that went well.
- For the **keeper** of flexd: a fault that has lasted for an hour.
- Each has `answers`. `POST /api/v1/messages/<id>/answer` with `{"do": "taken-out"}`: the first answer counts for everybody. A later one, or one to a message that is
  no longer true, gets `409` and changes nothing.
- A client that hands messages on asks `GET /api/v1/messages/news?client=<its-name>` once a minute: `new` since it asked last, `changed` (without ringing again), and
  `gone`, to take them back. When a phone cannot be reached, that message is lost; the second one comes an hour later.
- Whoever follows flexd (`take`) and has no time after 15 minutes hears that, with the latest hour to start by hand.

- **In German** with `language: de` ([settings](settings.md)), texts and buttons, over REST and MQTT. A machine without a name is then called what it is, "Geschirrspüler",
  in `title` here and in `name` of every need. The [page](page.md) has a language for each browser. What flexd refuses or explains to programs stays English.

Ready to use for [Home Assistant](clients/home-assistant.md#what-the-household-has-to-do) and [Node-RED](clients/node-red.md#what-the-household-has-to-do).

## When today is different

`PUT /api/v1/exceptions/<kind>` with `{"until": "10:00"}` or a date (until that day is over), and `since` if it begins later. It ends by itself; `DELETE` ends it sooner.

- `quiet`: no machine runs until then.
- `away`: no machine runs, and the household gets no messages. Cars, heating and other demands go on.
- `holidays`: every day counts as a Sunday for `at_home`. Without `at_home` it changes nothing.

What waits gets new times at once; what somebody has decided on stays. **Urgent, once:** `POST /api/v1/needs/<id>/first`, and the machine starts as soon as it may.

## Somebody has to take it out

Washing that ends at noon in an empty house lies wet until the evening. So it ends when somebody is there and awake, or up to three quarters of an hour before:

```yaml
at_home: ["mon-fri 06:30-08:00", "mon-fri 16:00-22:00", "sat,sun 08:00-22:00"]
```

- Without `at_home` washing ends between 05:15 and 22:00, and is not left for the night when it can be done today, however cheap the night is.
  A dryer keeps to its quiet times.
- With `at_home` a dryer runs only while somebody is there. That comes on top of its quiet times.
- The dishwasher may use the night and the empty house.
- A `ready_by` that you say yourself counts more: washing for 23:00 is ready at 23:00. When only the rule of the house leaves no time, the next hour
  counts at which somebody is there, up to a week ahead.
- `attended` at a device says otherwise: `end`, `run` or `no`. A machine without a `type` has `no`.

## Waiting has to be worth it

flexd suggests to start at once unless waiting saves the house more than `worth_waiting` (default 0.05, in the currency of your prices).
`waiting_saves` in the need says how much it is. A machine that takes over a load (`after`) starts as soon as the load is ready, whatever that costs. With `worth_waiting: 0` every
cent counts, and only another load that waits makes a machine hurry.

## Any program

Loaded at 08:00, ready by 13:00: *eco* would have to start at once, *classic* can wait for the sun and may be cheaper,
although it needs more. Announce the machine with `"program": "any"`, and flexd answers with a program and a time:

```json
{"program": "classic", "start_at": "2026-07-06T11:00:00+02:00", "latest_start": "2026-07-06T11:30:00+02:00",
 "programs": [
   {"program": "classic", "start_at": "2026-07-06T11:00:00+02:00", "latest_start": "2026-07-06T11:30:00+02:00", "extra_cost": 0},
   {"program": "eco", "start_at": "2026-07-06T08:00:00+02:00", "latest_start": "2026-07-06T08:00:00+02:00", "extra_cost": 0.27}]}
```

(shortened). `extra_cost` is what the whole house pays more than with the suggestion. `latest_start` of the need is
that of the program that can wait longest.

- **What it may use** is up to you. Without a word from you: every program of the machine except one called `quick`, which is no
  replacement for a full load. Those of the ready types are `eco` and `auto` for a dishwasher, `eco` and `cotton` for a
  washing machine, and only `cupboard` for a dryer. `any_programs: [eco, classic]` at the device says otherwise. A learned
  program counts as soon as it has a name.
- **The household decides.** Taking the time or reporting the start fixes the program: the suggested one, or the one
  you name.
- Program and time are one suggestion, and it stays as calm as every other one (`min_saving`).
- flexd tries one machine at a time with another program and keeps what is better, a dry run for each. On 150 made-up days with three machines
  that was the same as trying every combination on 148, at most 0.04 dearer on the others, with up to 7 dry runs. After a
  minute no further one is begun, and the best so far counts.
- Without EMHASS there is no choice to make: `programs` still says until when each one is possible.

## One after the other

The dryer needs the washing first. Announce both, the dryer with the device it waits for:

```json
{"source": "agent", "after": "washer", "transfer_min": 15}
```

`transfer_min` is the time to move the load over, 15 minutes when left out. Without a `ready_by` the dryer's rule for the
hour counts, and when the washing is over too late for that, the rule for the hour at which the dryer is loaded. flexd places both together: the
cheapest hour for the washer is no use when it makes the dryer late. When there is no room for both, the washer runs
and the dryer gets a `reason`.

- While `waits_for` names a device, the time of the dryer is a condition: the washer has to be done by then and the
  dryer loaded. Report the washer as `done` and `waits_for` is `null`.
- The washer takes longer? Report `done` when it is, also after its time was up. The dryer moves.
- `latest_start` of the washer is the last one that also leaves the dryer its time, for as long as there is one.
- When the washer is cancelled or missed, the dryer has no time until it is announced again.
- `set` and `running` on the dryer always count, whatever the washer does.
- A chain is planned in whole steps. One that fits only between two of them gets no time.
- Only a need that exists can be waited for: announce the washer first. Chains can be longer than two.

## How the times come about

Announcing a machine starts a new plan, about ten seconds later. Until it is there, `reason` is `planning`.
flexd asks EMHASS where each program costs least, with all machines, demands and forecasts in one
calculation, so two machines do not both get the same cheap hour unless the house can take it. This needs
EMHASS `v0.18.7` or later, because flexd tries plans out with a dry run.

- **All times belong together.** They come from one plan. When you take another time than the suggested one,
  the others disappear until the next plan has taken that into account. A shift within the same step
  (`timestep_min`) only hides those that would now pass a power limit.
- **Times stay calm.** flexd keeps the ones it has shown unless others save the house more than
  `min_saving` (default 0.02, in the currency of your prices).
- **When not everything fits**, flexd looks for the choice with the most machines, then the earlier deadlines.
  The machine that is left out gets a `reason` that names the others. A machine that is `set` or `running`
  is never moved.
- A suggestion whose step has begun means "now". When that step is over and nobody has started, the next plan
  names another time.
- EMHASS plans `horizon_steps` ahead. A machine that cannot start within that time gets its suggestion later.
- When EMHASS is down or takes too long, the last times stay as long as they are still possible.
  `planning_budget_s` (default 300) limits one cycle, all its calculations together.

A program without a profile is planned with its mean power. Its cost is an estimate, and so is what it adds
to a power limit.

## Power limits

```yaml
power_groups:
  - {id: cellar, max_power_w: 3500, members: [washer, dryer, pool-pump]}   # devices or demands
```

flexd plans the members so that together they stay below the limit. A member can be in several groups. **This
is planning and protects no circuit.** The limit holds for the average of a step: two heating elements of 2 kW
that are each on for half of a quarter of an hour count as 2 kW, although for minutes they draw 4 kW.
Fuses and breakers have to cope without flexd. When what you have set or started yourself is above the limit,
flexd adds nothing to it and leaves it alone.

## One at a time

```yaml
power_groups:
  - {id: one-tap, one_at_a_time: true, members: [washer, dishwasher]}   # devices
```

Of these machines only one runs at a time, from its start to its end, to the minute. A phase without power counts too. Together with
`max_power_w` both rules hold. What you start yourself is never moved; the others keep clear of it.

## MQTT

| Topic | Payload |
|---|---|
| `flexd/devices/<source>/dishwasher/announce` | empty, or JSON with `program`, `ready_by`, `not_before`, `after`, `transfer_min`, `load`, `another`, `loaded` |
| `flexd/devices/<source>/dishwasher/set` | the time: `02:15`, ISO 8601 or `now`; or `{"start": "02:15", "program": "eco"}` |
| `flexd/devices/<source>/dishwasher/running` | empty, or JSON with `started_at`, `program` |
| `flexd/devices/<source>/dishwasher/done`, `.../cancel` | empty. `{"if_running": true}` with `done`, when all you know is that the machine rests: a load that waits is left alone |
| `flexd/devices/<source>/dishwasher/error` | from flexd: why it refused |
| `flexd/plan/devices/dishwasher/phase`, `.../program`, `.../start_at`, `.../latest_start`, `.../waits_for` | from flexd, retained. `phase` is `none` without a need |
| `flexd/plan/devices/dishwasher/start_now`, `.../start_now_until` | from flexd, retained: `1` while it recommends to start the loaded machine at once, else `0`, and until when that holds. Not later, and only while `flexd/availability` says `online` |
| `flexd/devices/<source>/dishwasher/program` | the program of the load that waits, and of those that are announced without one |
| `flexd/messages/<client>/all/news` | empty or `{"starts": true}`: from now on this client gets `flexd/plan/news/<client>`, not retained, with what is `new`, `changed` and `gone`; with `starts` also that the best start of a machine has come. Send it whenever `flexd/availability` says `online` |
| `flexd/messages/<client>/<message>/answer` | one of the message's answers, such as `taken-out` |
| `homeassistant/device/flexd_<device>/config`, `flexd/plan/devices/<device>/panel` | from flexd, retained: [the machine in Home Assistant](clients/home-assistant.md#machines-by-themselves) |
| `flexd/plan/messages` | from flexd, retained: [what somebody has to do](#messages), as a JSON list |
| `flexd/devices/<source>/washer/taken-out`, `.../remind` | empty; for `remind` the minutes, 20 when empty |
| `flexd/plan/devices/washer/queue` | from flexd, retained: the loads that wait, as a JSON list |
| `flexd/devices/<source>/<need>/loaded` | empty or `{"moved_over": true}`: a load that waited is in, by the id of its need |
| `flexd/devices/<source>/<need>/first` | empty: this load before the others that wait, by the id of its need |
| `flexd/plan/devices/dishwasher/event` | from flexd, not retained: `{"event": "done", ...}` once, when it is known that a run has finished |
| `flexd/plan/devices/dishwasher/need` | from flexd, retained: the newest need as JSON, as in REST |

Send the commands without `retain`. The broker repeats retained ones at every connect, and flexd ignores what is
repeated.

## One value per URL

For clients such as Loxone, always about the newest need of the device:

| Call | Answer |
|---|---|
| `POST /simple/devices/dishwasher/announce?source=loxone`, for the dryer with `&after=washer`, for one more load with `&another=true&load=towels` | `1` |
| `POST /simple/needs/<need>/first`: this load before the others that wait; `POST /simple/needs/<need>/loaded?moved_over=true`: it is in | `1` |
| `.../announce` with `&take=true` or `&then=dryer`, `POST .../taken-out`, `POST .../remind?in_min=20` | `1` |
| `GET .../to_empty` | `1` while the load is still in the machine, else `0` |
| `POST /simple/exceptions/away?until=2026-07-10`: `quiet`, `away` or `holidays`; without `until` it is over | `1` |
| `POST .../set?start=02:15` or `?start=suggested`, `POST .../done`, `POST .../cancel` | `1` |
| `POST .../running?source=loxone` | `1`, or `late` when it will not be ready in time |
| `GET .../recommendation/<value>`: one of the values below, for the load that is announced or, when there is none, for one that would be announced now | as below |
| `GET .../start_now` | `1` while flexd recommends to start the loaded machine at once, else `0` |
| `GET .../state` | a state from above, or `none` |
| `GET .../latest_start`, `.../start_at`, `.../ready_at` | time with date and offset, `-` for none |
| `GET .../latest_start_in_min`, `.../start_at_in_min`, `.../ready_at_in_min` | whole minutes until then, `-1` for none or passed |
| `GET .../values`: all that is a number, one per line, `start_now=0`; off for a machine flexd does not know | for [Loxone](clients/loxone.md) |
| `POST .../program?number=2` or `?program=eco`: the program of the load that waits and of the next one | `1` |
| `POST .../power?watts=1500` or `?kw=1.5` | `1` |
| `GET .../reason`, `GET .../waits_for` | text, `-` for none |

## Templates

`templates` are the way before devices, still supported and not developed further. A template registers a
demand with a deadline from rules like those above; flexd may split it, and does not know that it runs.

```yaml
templates:
  - id: dishwasher
    nominal_power_w: 2000
    energy_wh: 1400
    interruptible: false
    default_finish_in_h: 8     # when no rule matches
    deadline_rules: [{if_started_between: "06:00-12:00", finish_by: "15:00"}]
```

`POST /simple/templates/dishwasher/start?source=loxone`, `POST /api/v1/templates/dishwasher/start` or the topic
`flexd/templates/ha/dishwasher/start` start it. While it is pending, starting again only keeps it alive.
