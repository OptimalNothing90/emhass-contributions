# flexd

flexd is a small sidecar that sits between EMHASS and everything in your house that has a
flexible load: an EV charger, a dishwasher, a water heater, a pool pump. Consumers (Loxone,
Home Assistant, ioBroker, Node-RED, LLM agents) register demands — how much energy, by when —
over REST, a plain-value Simple-API, or MQTT. On every cycle flexd folds all currently active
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
- Client guides: [Loxone](docs/clients/loxone.md) · [Home Assistant](docs/clients/home-assistant.md) ·
  [Node-RED](docs/clients/node-red.md) · [ioBroker](docs/clients/iobroker.md) ·
  [LLM agents](docs/clients/agents.md)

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
  no longer reads its saved values. With `evcc_optimizer` on, `minimum_power_of_deferrable_loads`
  is required too.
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
  demands move.
- A `heat_topology` is not supported: EMHASS adds or replaces loads itself in that mode, flexd's
  demands included. flexd refuses one in its own inputs and switches a saved one off in its
  requests. Describe those loads with `def_load_config` instead.

**One caller per EMHASS instance.** EMHASS keeps one latest plan. If an automation of yours also
calls `naive-mpc-optim`, each caller overwrites the plan of the other, and flexd may adopt a plan
that was not solved for its demands. Whoever shares an instance lets flexd do the calling and moves
the inputs of the old automation into the provider document. EMHASS's planned scheduler of its own
(davidusb-geek/emhass#1493) would be such a second caller too.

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
