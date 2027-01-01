# EMHASS beside flexd

flexd needs an EMHASS it can ask, `v0.18.7` or later, and to be the only one that asks it. Tested against `v0.21.0`.

## Which EMHASS does flexd talk to

**An instance that an automation of yours asks.** The easiest way: it asks through flexd, by [one changed address](one-address.md), and flexd adds the machines. Nothing of what follows is needed then. The rest of this section is for a house in which flexd does the asking.

**An instance of its own.** EMHASS has no deferrable loads besides flexd's demands. Nothing to
configure: flexd tells EMHASS how many loads there are and numbers them.

**An instance that already plans loads by its settings**, such as a heat pump or hot water. Tell flexd about them,
or they drop out of the plan: flexd sends the number of loads with every request, and EMHASS then
ignores its own.

```yaml
fixed_loads: 1                 # number_of_deferrable_loads in your EMHASS configuration
fixed_load_names: [Heat pump]  # how the page and agents call them, in the same order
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
that was not solved for its demands. Whoever shares an instance changes [one address](one-address.md), or lets flexd do the calling and moves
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
## Fail-safe contract

For every client that switches something by a demand's values:

- **Follow `on` (or `setpoint`), and only until its `valid_until`.** flexd puts every rule into this one value: it is off when the demand is not in a usable plan, its window is closed or its deadline has passed.
  After a failed cycle the plan before it stays in force for a while ([why](#what-a-setpoint-promises)). You need no check of the state word.
- **Switch off by yourself** when `valid_until` has passed without a newer value, when a request fails or times out, or when `flexd/availability` says `offline`. Then flexd, the broker or the network is gone, and nobody will send
  the OFF. For an EV charger "off" can also mean its own mode, such as evcc's `pv`.
- The state word is for people and alarms: `ok`, `skipped` (nothing to solve), `rejected` (EMHASS found no plan or refused the request), `down` (EMHASS unreachable), `stale_inputs` (the forecast document was unusable), `stale` (no
  plan young enough), `no-run` (none yet).
- Everybody who reaches flexd's port can use it unless you set `FLEXD_API_TOKEN`; `source` is a name and no proof. Never open flexd, EMHASS or the broker to the internet. [Who can reach what](exposure.md) has the settings.
- In the simple API the values one polls (`setpoint`, `on`, `status`) answer an unknown or expired demand with a value (`0`), never with an HTTP error; only a missing token is one. What changes something (`register`, `done`, `refresh`) fails loudly, with a status that is not 2xx.
