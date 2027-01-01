# Changes

How to update: [Update](docs/install.md#update). Files of the version before are read.
Going back to 0.1.0 keeps the demands of your clients. Machines, their runs and evcc's cars are unknown there and gone as
soon as 0.1.0 writes its files. Going back from 0.3.0 to 0.2.0 loses demands with a `name`, which are the cars entered on
the page or by an agent; enter them again. The same goes for machines that wait
or run; announce them again. Remove `any_programs` from saved devices first: 0.2.0 skips such a device, and forgets it as soon as it saves
another one.
Going back from 0.4.0 to 0.3.0 loses machines that wait or run, and saved machines with `attended`; take `at_home` and
`worth_waiting` out of `flexd.yaml`.

## 0.11.0 (2027-01-01)

**What the plan says for the house, value by value** ([which ones](docs/emhass.md#what-the-plan-says-for-the-house)): battery, sun, house, grid, the battery's charge and the loads EMHASS plans without flexd, for the step that runs now.

- Over MQTT, retained, `flexd/plan/house/battery_w` and so on; as plain lines at `GET /simple/house/values`; and in `house.loads` of `GET /api/v1/status` and `flows.loads` of the timeline.
- **A file for Loxone Config** reads them, on the page under *Machines* or at `GET /api/v1/house/loxone/read.xml`. With a LoxBerry its MQTT gateway does the same without a file.
- `valid` says whether there is a plan. The values follow the steps of the plan, not only new plans.
- `fixed_load_names` may stand without `fixed_loads`: names for the loads of an automation that asks through flexd.

Over MQTT this is new without a setting: some more topics, and nothing else changes.

## 0.10.1 (2027-01-01)

What the first reader from outside asked. All of it is about [one address](docs/one-address.md).

- **`method_ts_round` in a request counts.** flexd went by what EMHASS has saved. When the two differ, EMHASS's plan began at another step than flexd had reckoned with, so the house had its plan and the machines never had a time.
- **Your automation has its answer after a minute and a half at most, plus EMHASS's own time**, also when flexd is planning something else at that moment. Until now it waited for that first, in the worst case for five minutes.
- **No answer in time is not "flexd is away".** The guide says [what to do then](docs/one-address.md#when-no-answer-comes): ask flexd's `/healthz`, and when it answers, nothing.
- The guide says how long any automation has to wait, and to take the car out of it when evcc asks flexd.
- The README says that EMHASS as a Home Assistant add-on stays where it is.

## 0.10.0 (2026-12-30)

What flexd takes from outside has limits now, and one token is enough ([who can reach what](docs/exposure.md)).

**Look at these before you update:**

- **With an API token set, `/emhass/` needs it, for reading too.** flexd goes on with its own token of EMHASS, so your automation needs only one. EMHASS's token, when flexd has it (`FLEXD_EMHASS_TOKEN`), still works there; links do not. Without an API token nothing changes.
- **evcc: set `evcc_optimizer.evcc_url`** if you have not. Without it the page shows "evcc 1" instead of the car's name, and no link to evcc.
- `start_at_in_min` (Loxone, simple API) is `0` only while `start_now` is `1`, else `-1` when the time has come. Go by `start_now`.
- A link to the house makes no other links any more; make them with the token.
- **A link to the house counts only when it was made with the token that is set now.** Make yours anew after this update, and after each change of the token; links for the wall and the family go on.
- A demand cannot have the source `config` any more, which is flexd.yaml's; correcting a standing demand goes on as before. With evcc's cars planned, `evcc-0`, `evcc-1` and so on are theirs alone.
- **Take the new `docker-compose.yml` with the update** (`docker compose up -d` renews the broker, too): flexd's container has a read-only root, no capabilities and no-new-privileges, the bundled broker no-new-privileges.
- `/docs` and `/redoc` are gone; `/openapi.json` stays.

Limits:

- A demand that cannot be met no longer costs the house its plan: EMHASS plans without it, and the page says which one it was. Dry runs find out which one it is.
- Times lie between 2000 and 2100, those of a demand at most a year ahead. A saved entry with another one is skipped at the start.
- Of `max_demands` 8 places stay for machines. At most 5 machines are known by a report alone.
- A machine has at most 30 programs, 30 rules and 30 quiet hours (a saved one with more is skipped); a demand has at least 1 W.
- A call under `/emhass/` that EMHASS refuses no longer makes flexd leave the asking to an automation.
- Every request has a length and at most 64 kB (1 MB under `/emhass/`). One of evcc has at most 1,000 slots, 14 days and 20 batteries.
- `GET /api/v1/messages/news` is for programs; a browser is refused. A client that asks at least once an hour keeps its place.
- Names and what is in a load are one line without control characters. A Loxone file with the token is only made for an address in your network.

Installing:

- The [quickstart](docs/quickstart.md) is one short path with three connections: automation, evcc, machines. It takes its files from the newest release. Demo, own EMHASS, MQTT, update and removal are in [install](docs/install.md).
- The demo keeps its data in a volume. The image has no pip; `constraints.txt` holds the versions that the image and the tests use.

## 0.9.3 (2026-12-30)

- **When EMHASS refuses, the page says at once why and what helps**, and the card of the machine points to it.
- The message after a press lies over the foot of the screen, so that no button moves. The warning about a missing token no longer claims anything about your network.
- **A full disk is said on the page**, among what needs attention, and as `problem.code` `disk` in `GET /api/v1/status`. Before, only the log knew until somebody wanted to save something.
- The limit of a power group is checked in every plan. Before, flexd relied on EMHASS when no machine was in the plan.
- For whoever reads the code: `devices.py` is four files now, by what they answer ([where is what](docs/developers.md#where-is-what)). Nothing works differently.

## 0.9.2 (2026-12-30)

*Today* is short enough for a phone: three machines with nothing to do fit on the screen.

- A machine shows the program and the time it takes when nobody says another, and one button, **Loaded, use flexd's time**.
  Program, time, the dryer afterwards, choosing the start yourself and **It runs already, I started it** are behind **Something else**.
  So are, at a machine that waits, the other ways to go on.
- What you choose there counts only while it is open. Folded away, a press sends what the line above the button says.
- The keyboard stays at the card after a press, also when the pressed button is gone.

## 0.9.1 (2026-12-30)

For months of running, without a new setting.

- **MQTT.** The warning `mqtt publish at a change of the plan failed` after a reconnect is gone; it came from the old connection, and nothing was missing. A plan that is ready while flexd reconnects reaches `plan/state` and `plan/full` at once,
  a publish that failed is tried again after ten seconds, `plan/full` is empty when there is no plan, and the end of a run is told although the broker was away.
- **Retained commands are ignored**, now also `demands/.../delete`, `demands/.../refresh` and answers to messages: the broker repeats them at every connect. `demands/.../set` and `messages/.../news` may be retained as before.
- **A full disk** ends nothing: flexd starts, plans and publishes. What it cannot save for you it refuses with HTTP 507 and the reason; before, that was a bare error 500.
- **EMHASS's step length and rounding** are read again every ten minutes; before, flexd refused every plan after a change until somebody restarted it.
- flexd waits for a clock that has not been set yet, and a clock that was put back costs no plan any more.
- Fixed: a car planned just below its least power was not let go.
- Fixed: the EMHASS of the bundle made no plan without Home Assistant, because it asked one that was not there. Fetch `docker-compose.yml` again.
- **An image to download**, `ghcr.io/optimalnothing90/flexd`, for amd64 and arm64: nothing to clone or build any more ([quickstart](docs/quickstart.md), [update and remove](docs/install.md)).
  Installed from a clone? Stay in its folder, so that your data is found; [Update](docs/install.md#update) says how.

## 0.9.0 (2026-12-30)

The page has a new look. Words, addresses and what it can do are the same, and so is every file flexd reads or writes.

- **Read at a glance**, like a timetable: ruled rows instead of boxes, and the times in large figures.
- **Yellow means your turn**: something to take out, a timer to set, a start by hand that is due, a load to put in, a run flexd cannot account for, a load that is too late. Those machines come first, then the ones with a time
  or running, and last those with nothing to do.
- On the day ahead the price stands on top, and the dearer hours are darker behind everything below it.
- Fixed: a long name no longer makes the page wider than a phone, and the focus on *Undo* is visible.

## 0.8.1 (2026-12-30)

- **Late is better than tomorrow.** When only the rule of the house sets the time and the usual program does not fit any more, flexd takes a shorter one that it may choose. When none fits, it says "start now" with the one
  that is ready first, and that it will be later than usual. Before, such a load was "too late" and waited for somebody to announce it again. The same goes for a load that nobody has started in time, for a day.
- A `ready_by` or a program that somebody has said stays, and so do quiet hours, a dryer at night, `at_home` and power limits.
- **A rule can name days**: `finish_by: "sat-sun 07:00"`, on the page beside the time. They are those on which it is to be ready; a holiday is a Sunday.
- **evcc may only watch.** With *Automatic control* off, flexd answers although evcc could command the house battery; before, it refused every request. `only_watches` in `GET /api/v1/evcc`, and a line on the page. With it on,
  flexd refuses as before ([guide](docs/evcc.md)).
- `latest_start` is empty for a load that is late, and `misses_ready_by` is true before it starts. **Import the files for Home Assistant and Node-RED again**: the old ones expect a latest start.
- Going back to 0.8.0 forgets a load that is late at that moment; announce it again. Rules with days have to be taken out first.

## 0.8.0 (2026-12-27)

For whoever sees flexd for the first time.

- **Before you update a bundle with its own EMHASS**: its settings move into a volume, [once, in a few commands](docs/install.md#once-from-a-version-before-080-with-the-emhass-of-the-bundle). Until that is done Docker refuses to
  start, and the old EMHASS keeps running with its settings. With an EMHASS of your own there is nothing to do.
- The services of the bundle start again after the computer does, unless you have stopped them.
- The demo needs one port only, 8322 (`FLEXD_DEMO_PORT`), and its times leave room for both programs at any hour.
- `flexd.yaml.example` brings no dishwasher any more. The first machine is added on the page, with a button on *Today*. Machines in your `flexd.yaml` stay.
- When EMHASS refuses flexd's token, the page says so at once, and not only after the first load.
- A machine whose load is still inside says when the next reminder comes. In the evening it waits until somebody is awake: `at_home`, or 06:00 when that is empty. New field `reminds_at` in `to_empty`.
- Fixed: `docker stop` ends flexd properly. Before, its web server ended and the rest was killed, and what it was about to save was lost.
- New [quickstart](docs/quickstart.md): who asks EMHASS, a first week by hand, and how to go back.

## 0.7.1 (2026-12-26)

- Fixed: the delay to set at a machine could belong to another plan than the start beside it, when flexd planned just while it answered. With a power limit or "one at a time" the machine could then begin while the other
  one still ran.
- The deadline of a load that is late is renewed once per load, those it waits for first. Before, flexd went through the whole chain again for each. Nothing changes in the results.

## 0.7.0 (2026-12-26)

Less to maintain, before anybody else begins with it. Addresses, topics and files of 0.6.0 work as before, except for what is removed.

### Removed

- **`templates`** in `flexd.yaml`, its `templates/<id>/start` over REST and the simple API and `templates/<source>/<id>/start` over MQTT. Make a [device](docs/devices.md) of each, or register a demand with its deadline. A file that still has them gets a message at the
  start, and flexd starts.
- **Trying out other plans**: "Other times" on the page, `GET /api/v1/devices/<id>/choices`, `POST /api/v1/what-if` and the tools `choices` and `what_if` for agents. *Why then?* compares what a run costs then, now and at the
  last moment, `explain` also at the full hours the plan covers. Another time goes into the field on the card. For other wishes ask `/api/v1/devices/<id>/recommendation`, or the tool `recommend`.

## 0.6.0 (2026-12-26)

- **One plan for the whole house, by changing one address** ([guide](docs/one-address.md)): the automation that asks EMHASS asks `http://<flexd>:8321/emhass` instead. flexd adds machines and cars behind its loads and gives it
  EMHASS's answer. With nothing waiting the request goes on as it came. When there is no plan with the machines, the house gets its own.
- From the first such call on flexd plans when the automation asks, and never by itself. `DELETE /api/v1/caller`, or a button under *Is it working?*, ends that. A flexd that nobody asks like this works as before.
- `caller` in the status.
- Fixed: a demand withdrawn while EMHASS was planning left its `0` at the MQTT broker for good.

## 0.5.1 (2026-12-26)

**The page says what flexd knows, and no more** ([review](../../audits/2026-12-26-flexd-size-and-plausibility.md)). The states over REST and MQTT are unchanged. Import the files for Home Assistant and Node-RED again for the new
words and the day beside a time.

- When the time of a program is up, the page asks: "Yes, finished", "Still running", "Finished, still inside". "It did not run" is gone.
- A load that came too late can be cancelled on the page. It was in the way of the next one.
- One card has one start, one timer and one end, those of the step the timer can hit. The end of a run is the same on every view, "at the latest" where the meter sees several programs, and there
  is none where nobody knows it.
- "Quiet" and "away" say that set timers and running machines go on. The wall tells "start it now" from "flexd has found no time".
- Clearer buttons: what a press tells flexd, never what a machine does. Typical programs are marked as estimates.
- Money has its currency: `currency` (`FLEXD_CURRENCY`), or the one evcc names.
- Fixed: `running` by the id of a run whose time is up means this run, also after half an hour; before, it began a new one.
- Fixed: the cost of the latest start is that of the program shown.
- `running` takes `which`: `"this"` load and no other, or a `"new"` one. The files for phones use it, so an old message starts no other load.
- New fields: `latest_end`, `latest_for_next` and `delayed_start_at` at a need, `usual_ready_by` at a device, `currency` in the status, `kind: no-time` on the wall.

## 0.5.0 (2026-12-26)

- **Machines are in Home Assistant by themselves** ([guide](docs/clients/home-assistant.md#machines-by-themselves)), over MQTT discovery: buttons, program, times, state. No YAML, and one blueprint
  for all messages. **On a broker that Home Assistant uses, every machine appears after the update**, as a retained message under `homeassistant/device/`.
  `mqtt.discovery_prefix: ""` switches it off and takes them away. If your broker has rules of its own, copy the new lines of `mosquitto/acl`.
- **Start now**: one signal per machine for whatever can start it, `start_now_until` at a need, `flexd/plan/devices/<id>/start_now` over MQTT. flexd still switches nothing.
- **Started at the machine**: a blueprint that tells flexd from a power sensor or from any state.
- **Files for Loxone Config** ([guide](docs/clients/loxone.md)), for each machine on the page and at `GET /api/v1/devices/<id>/loxone/read.xml` and `press.xml`: values and buttons as templates. Nobody has
  imported them into a Loxone Config yet. For them, `/simple/devices/<id>/values` has all numbers in one answer, programs have numbers that never change, and `power` takes `kw`, too.
- **Two calls for any automation** ([guide](docs/clients/any-automation.md)): `GET /api/v1/devices/<id>/recommendation` says when it is best to start a machine and registers nothing, also as a
  plain address and as a tool for agents; `running`, `done`, `set` and `cancel` are under `devices/`, too. The addresses under `needs/` stay.
- **A machine flexd does not know** can be reported with `power_w` and `duration_min`. flexd counts with it at once, and the page offers to keep it.
- The program of the next load can be chosen before it is announced: `PUT /api/v1/devices/<id>/program`, `next_program` at a device, also on the page.
- Messages over MQTT without REST: `flexd/messages/<client>/all/news` and `.../answer`. `starts=true` at `GET /api/v1/messages/news` adds that the best start of a machine has come.
- Fixed: the broker of the bundle did not come back after a restart of its container or of the machine. Take the new `docker-compose.yml`.
- Fixed: an announcement with `wait_s` came back at once with the reason of the last failed plan, although the next one would have worked.

## 0.4.1 (2026-12-26)

- **Messages in German**: `language: de` (`FLEXD_LANGUAGE`) for the household and whoever looks after flexd, texts and answer buttons, over REST and MQTT
  ([guide](docs/devices.md#messages)). The files for Home Assistant and Node-RED ask for the language of what they say themselves; import them again. Without the
  setting every message is as before.
- The wall says "Next: Dryer" and "Please start it now (eco)", in the words of the messages.

## 0.4.0 (2026-12-26)

First the washing gets done, then flexd saves. In a simulated week with 55 loads, following flexd 0.2.0 left 13 to 17 of them unwashed; now
all of them run.

- **Several loads per machine** ([guide](docs/devices.md#several-loads)): "one more load" on the page, `another` and `load` over REST, MQTT,
  the simple API and for agents. New state `queued`, `queue` at every device, `POST /api/v1/needs/<id>/first`.
- **What behaves differently without any new setting:**
  - Waiting has to save 0.05, else the suggestion is "now". `worth_waiting: 0` brings back the cheapest hour at any price.
  - Washing machines (`type: washing-machine`) end between 05:15 and 22:00, and not in the night when today is possible. `attended: "no"` at the
    device brings the night back.
  - A machine that takes over a load (`after`) starts as soon as that is ready, and not hours later.
- `at_home`: when somebody is there to take the washing out.
- **Fewer presses** ([guide](docs/devices.md#fewer-presses)): "Loaded, I follow flexd" takes the time at once; "then into the dryer" is one press for both; a task
  ends when the drum is empty, and "moved over" says it for both machines.
- **What to set at the machine**: `delay` of a device says what its timer can do, and flexd says "ready in 7 h", or "start it at 16:30" without one.
- **Messages for the household** ([guide](docs/devices.md#messages)): only what somebody has to do, answered once for all; files for Home Assistant and Node-RED.
- A dishwasher whose program was learned from a meter is planned until the dishes are dry, and not half an hour too short.
- **Quiet for longer, away, holidays**, each with an end, and "urgent" once.
- **Three views of the page, without accounts** ([guide](docs/page.md#a-link-for-each-view)): the wall says in large letters what somebody has to do now
  and cannot change anything; the family announces and reports; the house has energy, machines, settings and problems. Links are made on the page and
  can be taken back, and flexd itself checks what each may do. A link limits whoever uses it; a token closes the page for those without one.
- **Undo** for a minute after every press, `Flexd-Press` and `POST /api/v1/undo/<press>` over REST, `undo` for agents.
- **The page has moved**: energy, prices, cars and the next 24 hours are under *House*, and *Today* has the machines alone. `#today` still works.
- **Plain words**: no English on the German page except in folded details, "Dishwasher" for a machine without a name, and "Was that quick?" when a power meter has seen a
  program that fits exactly one you have described.
- New: `GET /api/v1/access`, `/api/v1/wall`, `/api/v1/links`; the file `links.json`. [Fifteen situations](docs/family-scenarios.md) of a family, each with a test.
- **A reserve in the car** (`reserve_wh`) for cars that evcc does not know: a part that is charged first, whatever it costs. For evcc's cars set the minimum charge in evcc.

## 0.3.0 (2026-12-26)

- **The whole house on the page**: every car with its charge, goal, planned times, cost and whether the goal is reached;
  sun, battery and grid at this moment and over the next 24 hours; heating and other fixed loads under names of yours
  (`fixed_load_names`). A house with machines only looks as before ([guide](docs/page.md#cars)).
- **Cars without evcc** can be entered on the page, by an agent (`plan_car`) and with `PUT /api/v1/cars/<id>`.
- `GET /api/v1/status` has `house`, `cars` and `evcc`, `GET /api/v1/timeline` has `flows`. A demand may have a `name`.
  In the timeline one of evcc's cars is one row, also while it charges by force. MCP's `overview` lists cars under `cars` and
  no longer under `energy_needs`.
- **Any program**: announce a machine with `program: any`, and flexd finds the program as well as the time, among those
  the device allows ([guide](docs/devices.md#any-program)). On the page, over REST, MQTT, the simple API, for agents, and in
  the files for Home Assistant and Node-RED. Without `any` everything is planned as before.
- When it is too late for a program, the answer names the ones that still fit.
- `set` and `running` take a `program` when it is another one than flexd knows. Every need has `program` at the top and
  `programs`; MQTT has a topic `program` per device, the simple API a value.
- The demo has sun, a battery and a car.
- **A power meter says which program runs, and until when**, while the machine runs, and how sure that is
  ([guide](docs/devices.md#which-program-runs-and-until-when)). Before, a machine that nobody had announced was taken to run its
  usual program.
- **Machines that are only watched** (`watch_only`): started by hand, no suggestions, only "runs since, ready about".
- A message when a machine is done, for Home Assistant and Node-RED, and as an MQTT event.
- A machine with a power meter runs until the meter knows the end, not until its time is up.

What behaves differently from 0.2.0, found in a simulated family week:
- **One odd run changes no program.** A run that was stopped, or another program than the announced one, is kept without a name. Names
  that 0.2.0 has given wrongly are taken away once at the first start: the page asks again which program that was.
- **Two loads are two runs** when the second is announced after five minutes of rest, or heats up after a whole program that flexd knows.
- **A lamp or a display is no run**, up to 100 W. flexd finds out what each machine draws at rest and keeps it in `meters.json`.
- **A page without connection** greys out, names the time of what it shows, and never turns an old suggestion into "now".
- **`done` means that somebody or a meter has said so.** Else the state is `probably-done` (it was started, its time is up) or
  `unconfirmed` (a time was taken, and nobody has said that it was started). Before, both were `done`. Automations that wait
  for `done` have to decide about these two.
- **A dryer keeps its quiet night** when it gets ready-by rules of its own. Only quiet hours of its own open it. A dryer saved with own rules
  before 0.3.0 has that in its definition: look at `safety` in `GET /api/v1/devices`, or on the page, and add the night again. The other way round,
  one with quiet hours of its own and no rules has a dryer's ready-by rules now, no longer those of the house.
- **Announcing again** changes a need that still waits, or says `unchanged`. A nonsensical `ready_by` is refused in every case.
  Reporting `running` again after the time of the program is up means that it takes longer, and it runs on for 20 minutes.
- `PUT` on a machine with `If-Match` answers `412` when somebody else has changed it.
- A dryer behind a washer gets the ready-by rule of the hour it is loaded, when that of now would leave no time.
- `problem` in `GET /api/v1/status` has the code `car` when evcc gets no plan and the house has one.

## 0.2.0 (2026-12-25)

New. Nothing of this changes an installation until you use it:

- **Machines with a program.** Say that the dishwasher is loaded, and flexd says when to start it, planned together with all
  others and the rest of the house. Power limits, one at a time, the dryer after the washer
  ([guide](docs/devices.md)).
- **A page** at flexd's own address, for a phone or a wall display ([guide](docs/page.md)).
- **Agents** use flexd through MCP at `/mcp` ([guide](docs/clients/agents.md)).
- **evcc's cars** are planned by EMHASS, tried in simulation only ([guide](docs/evcc.md)).
- **Learned programs**: with a power meter at the machine flexd finds out how long its programs take and what they draw
  ([guide](docs/devices.md#let-a-power-meter-find-the-programs)).
- **From the suggested time to a running machine** with Home Assistant, Node-RED, ioBroker or Loxone, tried against
  rebuilt machines ([Home Assistant](docs/clients/home-assistant.md)).
- **Questions** that change nothing: what if we charge the car too, what does another start cost.
- **A shared EMHASS**: loads that flexd does not manage keep their place (`fixed_loads`, `solve_without_demands`,
  [guide](docs/emhass.md)).
- **Access**: `FLEXD_API_TOKEN`, host names, a broker with users ([guide](docs/exposure.md)).
- Almost nothing to set: step length and rounding come from EMHASS, `type: dishwasher` is enough for a machine, and every
  setting that is no list has an environment name ([list](docs/settings.md)). A mistyped one is named in the log.
- A demo in one command, without settings and without a Home Assistant ([quickstart](docs/quickstart.md)).

What behaves differently from 0.1.0:

- `/simple/status` and REST's `state` answer `rejected` and `skipped` too. REST also answers `down`
  and `stale_inputs`. Before, a rejected cycle still read as `ok`.
- After the plan's time is over (`stale_after_cycles`), setpoints are 0 on every transport. Before, the
  old values stayed.
- A plan that begins at another step than the request is solved again, then rejected. Before, one step
  off was accepted. When every cycle ends as `rejected` with "payload was anchored at", `ts_round`
  differs from EMHASS's `method_ts_round`.
- When a new plan begins later than now (`ts_round: nearest` in the second half of a step, `last`
  always), the plan before it is served until then. Before, the first step was served and counted
  early, up to one step too long.
- `p_min_w` reaches EMHASS for modulating demands. `interruptible: false` is planned as one block. A
  `current_power_w` outside the window is left out.
- `priority` and `flexibility` with another value than the default are refused with `422`, and so is
  `interruptible: false` together with `modulating: true`. EMHASS cannot express them, and flexd used
  to ignore them silently. Demands already registered are kept.
- A `runtime_params_provider` document with lists over time needs `first_step_start`. Lists per battery
  are now checked against the number of batteries and no longer refused.
- **Compose bundle:** `FLEXD_BIND_ADDR` opens flexd only. If EMHASS or the broker have to be reachable from
  other machines, set `FLEXD_EMHASS_BIND_ADDR` or `FLEXD_MQTT_BIND_ADDR`.
- **Bundled broker:** no anonymous access any more. Set `FLEXD_MQTT_PASSWORD` and
  `FLEXD_MQTT_CLIENT_PASSWORD`, and let your clients sign in as `client`. Only flexd can write plan topics.
- flexd refuses requests to a host name that is not local (`FLEXD_ALLOWED_HOSTS` adds names), and changes sent
  by a web page of another origin.
- `FLEXD_EMHASS_URL` and `FLEXD_MQTT_HOST` from `.env` now count in the compose bundle, and
  `docker compose up -d flexd` no longer starts the bundled EMHASS.
- MQTT has a new topic per demand, `valid_until`. `mqtt.protocol: "5"` adds message expiry.

- A standing demand is planned one cycle before its window opens and no longer loses the time up to the
  first plan inside it. Before, a 10 h pump in a 10 h window with `cycle_offset_s: 1200` ran 9.67 h.
  Its window may pass midnight. `interruptible: false` keeps a block that has begun in one piece.
- After a start between a grid boundary and its offset the first timed cycle is the one of that boundary,
  not the next.
- A time of day that the spring clock change skips is refused in template rules (`422`), and in autumn
  the next occurrence counts. Before, both moved the finish time by up to a day.

- More than 100 loads, or more than 100,000 load and battery steps, end the cycle as `rejected` with the reason.
  Before, EMHASS refused the request with a text only its log explained.
- A solver's leftover below 1 W no longer counts as `on`.
- A cycle ends after `planning_budget_s` (300), retries included. Before, each request had 300 seconds.

- `timestep_min` and `ts_round` are asked from EMHASS when you leave them out; before, 30 minutes and `nearest`
  were assumed. `horizon_steps` is then 24 hours. What you have in `flexd.yaml` still counts, and flexd names a
  difference to EMHASS at the start.
- The same demand sent again, at most with a later `expires_at`, starts no new plan and is written to the disk
  with the next change. `unknown demand` and similar errors name the id.
- An HTTP redirect from EMHASS's address counts as `down`, as before; a damaged `demands.json` is kept as
  `demands.json.broken` while flexd goes on with its backup.
- Files of versions before 2026-10-17 (`pending_clear.json`) are no longer taken over.

- `GET /api/v1/devices` also has `definition` and `origin`, a need also has `phase`. Errors about an unknown device or
  program name the ones there are.
- flexd shows a page at `/` ([guide](docs/page.md)). Its files need no token; everything on it comes from the REST
  API behind the token and host checks. An energy need in `GET /api/v1/needs` also has `on` and `pending`.
- A start given as `HH:MM` that is the current minute means now. Before, it meant tomorrow.
- **`type: dryer` without `quiet` and `deadline_rules` does not run from 22:00 to 06:00** and is ready by 22:00, or by
  14:00 the next day ([why](docs/clients/home-assistant.md#the-dryer-at-night-and-when-nobody-is-home)). `quiet: []` lets it
  run at night. `GET /api/v1/device-types` answers with whole definitions.
- flexd answers at `/mcp` for agents ([guide](docs/clients/agents.md)), behind the same token and host checks as
  the REST API.

- Machines: `after` lets the dryer wait for the washer, `one_at_a_time` keeps the members of a power group apart, and
  MQTT knows machines ([guide](docs/devices.md)). A need also has `after` and `waits_for`. `done` after the time was up
  now counts as the end.
- Questions that change nothing: `POST /api/v1/what-if` with the body of a demand, and
  `GET /api/v1/devices/<id>/choices` for other starts of a machine ([examples](docs/clients/agents.md)).
- `def_availability` in static or fetched runtime parameters counts for fixed loads only; which demand has which
  position is flexd's business.
- A demand can carry `course_w`, the watts it draws whatever anybody plans, in equal parts from `window_start` to
  `deadline`. `steady: true` is for a client that asks only every few minutes: a new plan does not change the step
  that begins, unless there is no other way. flexd uses both for evcc.

## 0.1.0 (until 2026-12-24)

Demands over REST, the simple API and MQTT, standing demands, templates, forecasts from outside, one plan per cycle from
EMHASS's `naive-mpc-optim`.
