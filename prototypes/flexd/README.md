# flexd

flexd is a small sidecar that sits between EMHASS and everything in your house that has a
flexible load: an EV charger, a dishwasher, a water heater, a pool pump. Consumers (Loxone,
Home Assistant, ioBroker, Node-RED, LLM agents) register demands — how much energy, by when —
over REST, a plain-value Simple-API, MQTT, or MCP for agents. On every cycle flexd folds all currently active
demands into a single EMHASS `naive-mpc-optim` call, so the whole house is optimized together
instead of each device fighting for capacity on its own, then republishes a setpoint per demand.
EMHASS remains the only solver; flexd never optimizes and never actuates. flexd recommends,
consumers actuate — each client guide below documents a fail-safe fallback for when flexd or
EMHASS is unavailable.

**Status:** pre-placement prototype, living here in `emhass-contributions` while its final home
(likely a standalone community-org repo) is decided with EMHASS's maintainer. "flexd" is a
working name, not a final one. Licensed MIT, matching EMHASS itself.

**EMHASS version:** tested against `v0.21.0`. flexd reads every plan schema `1.x` and sends an API
token when one is set (`FLEXD_EMHASS_TOKEN`), which EMHASS `v0.18.10` and later ask for; see step 4
of the quickstart.

- [Quickstart](docs/quickstart.md) — zero to a running system in about 10 minutes.
- [The page](docs/page.md): run flexd by hand, at `http://<flexd-host>:8321/`.
- [Machines with a program](docs/devices.md): dishwasher, washing machine and dryer in one registry,
  with a time to start each one, planned together, and the last moment to do it.
- [Settings](docs/settings.md) and [forecasts from outside](docs/forecasts.md).
- [evcc](docs/evcc.md): flexd plans the car, off by default.
- [Who can reach what](docs/exposure.md): ports, token, broker users.
- Client guides: [Loxone](docs/clients/loxone.md) · [Home Assistant](docs/clients/home-assistant.md) ·
  [Node-RED](docs/clients/node-red.md) · [ioBroker](docs/clients/iobroker.md) ·
  [LLM agents](docs/clients/agents.md)

## Words

| Word | Meaning |
|---|---|
| **device** | a machine that runs programs, such as a dishwasher |
| **need** | what the house wants done by a time: one run of a device, or a demand |
| **demand** | a need for energy that a client sends: so many Wh, at most so many watts, until then |
| **plan** | EMHASS's answer for all needs together, with a setpoint per demand and a start time per device |
| standing demand | a demand that `flexd.yaml` repeats every day |
| fixed load | a load EMHASS plans without flexd |
| template | the way before devices: a demand started by its name |

## Which EMHASS does flexd talk to

**An instance of its own.** EMHASS has no deferrable loads besides flexd's demands. Nothing to
configure: flexd tells EMHASS how many loads there are and numbers them.

**An instance that already plans loads**, such as a heat pump or hot water. Tell flexd about them,
or they drop out of the plan: flexd sends the number of loads with every request, and EMHASS then
ignores its own.

```yaml
fixed_loads: 1                 # number_of_deferrable_loads in your EMHASS configuration
solve_without_demands: true    # keep planning them when nobody needs anything from flexd
extra_runtime_params:          # EMHASS's own names, one entry per fixed load
  nominal_power_of_deferrable_loads: [3000]
  operating_hours_of_each_deferrable_load: [0]
  treat_deferrable_load_as_semi_cont: [false]
  start_timesteps_of_each_deferrable_load: [0]
  end_timesteps_of_each_deferrable_load: [0]
  def_load_config:
    - thermal_config: {heating_rate: 5.0, cooling_constant: 0.1, start_temperature: 20, ...}
```

- The five lists above are required, because flexd sends them for its own demands and EMHASS then
  no longer reads its saved values.
- Copy every other per-load setting that differs from EMHASS's default as well, such as
  `def_minimum_on_time` or `def_load_config`. While `fixed_loads` is set, flexd describes all loads in
  each request, and EMHASS's saved per-load lists no longer count. flexd logs at start which lists it
  fills with defaults.
- Values that change (temperatures, windows, remaining hours) go into the document of
  `runtime_params_provider`, under the same names. It wins over `extra_runtime_params`.
- A list with another length than `fixed_loads` stops flexd at start, or, when it comes from the
  document, skips the cycle as `stale_inputs` with the reason. EMHASS itself would fill it up with
  defaults.
- Fixed loads keep their numbers (`sensor.p_deferrable0` stays the heat pump). flexd's demands
  follow behind and move when one comes or goes, so read them from flexd, not from EMHASS's
  sensors. flexd never publishes a setpoint for a fixed load.
- `deferrable_load_groups` may name fixed loads and batteries only, because the numbers of flexd's
  demands move. Groups saved in EMHASS do not count either; copy them.
- A `heat_topology` is not supported: EMHASS adds or replaces loads itself in that mode, flexd's
  demands included. flexd refuses one in its own inputs and switches a saved one off in its
  requests. Describe those loads with `def_load_config` instead.

**One caller per EMHASS instance.** EMHASS keeps one latest plan. If an automation of yours also
calls `naive-mpc-optim`, each caller overwrites the plan of the other, and flexd may adopt a plan
that was not solved for its demands. Whoever shares an instance lets flexd do the calling and moves
the inputs of the old automation into the provider document. EMHASS's planned scheduler of its own
(davidusb-geek/emhass#1493) would be such a second caller too.

## What a setpoint promises

- flexd adopts a plan only when it is EMHASS's answer to flexd's own request, begins at the step the
  request was built for and has a value for every demand.
- **The plan stays in force for `stale_after_cycles` steps (default 2) after it was adopted**, also
  when the next cycle fails (`rejected`, `down`, `stale_inputs`). It was checked for exactly the
  demands it contains and covers these hours. A failed cycle says nothing against it, and switching
  every device off whenever EMHASS restarts would do more harm. After that time every setpoint is 0.
- A demand registered since then is not in that plan. It reads as `pending` and off, never as planned.
- The state word says how the last cycle went: `ok`, `skipped` (nothing to solve), `rejected`, `down`,
  `stale_inputs`, and `stale` or `no-run` when there is no usable plan. REST, simple API and MQTT use
  the same word and the same setpoint. evcc gets the plan or an error, on which it plans by itself.
- **Every setpoint carries its end** (`valid_until`, or `valid_for_s` for clients that count seconds): the
  end of the running block, the deadline or the end of the plan, whichever comes first. A client
  switches off at that time unless it has heard a newer value. That covers a flexd, broker or network
  that died in between.

## Architecture

```
Consumers                          flexd (one container)                    EMHASS (unchanged, the solver)
─────────                          ────────────────────────────            ────────────────────────────────
Loxone ── HTTP simple ──┐          ┌──────────────────────────┐
HA/ioBroker ── MQTT ────┼──▶ intake│ transports               │
Node-RED ── REST JSON ──┘          │  ├─ rest_api   (FastAPI) │
LLM agent ── REST/OpenAPI ─▶       │  ├─ simple_api (plain)   │
                                   │  └─ mqtt_bridge (aiomqtt)│
                                   ├──────────────────────────┤
                                   │ registry  (JSON, atomic) │
                                   ├──────────────────────────┤
                                   │ scheduler (MPC cycle)    │
                                   │   └─ aggregator          │──POST /action/naive-mpc-optim──▶ MILP
                                   │   └─ emhass_driver       │◀─GET /api/v1/plan────────────────┘
                                   ├──────────────────────────┤
                                   │ plan_view (per-demand    │──publish──▶ MQTT topics
                                   │  setpoints from plan)    │◀──poll──── Loxone / anyone
                                   └──────────────────────────┘
```

Each demand carries an energy target, a nominal power, a deadline, and a mandatory expiry —
a demand a consumer forgets to withdraw simply ages out. flexd persists its own state
(registry, standing-load ledger, last adopted plan) as JSON on a volume; there is no database.

## Changelog

### 2026-12-25

Behaviour that changes for existing installations:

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
  14:00 the next day ([why](docs/clients/home-assistant.md#the-dryer-at-night-and-when-nobody-is-home)). `quiet: []` keeps it as
  it was. `GET /api/v1/device-types` answers with whole definitions.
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
- Readings of a power meter per machine ([guide](docs/devices.md#let-a-power-meter-find-the-programs)). A device in
  `GET /api/v1/devices` also has `learned`. The bundled broker lets clients write `flexd/devices/+/+/power`.

New, and nothing changes until you use it: `fixed_loads`, `solve_without_demands`, `evcc_optimizer`,
`devices`, `power_groups`, `api_token`. Every setting that is a single value has an environment name now.
