# Settings

<!-- written by `python -m flexd.config`; change src/flexd/config.py instead -->

flexd needs none of these in a normal house except where EMHASS is, its token and
your time zone. Put them into `flexd.yaml` or into the environment, which wins.
`GET /api/v1/settings` shows what a running flexd uses and where it comes from.

| Setting | Default | What it is for | Environment |
|---|---|---|---|
| `emhass_url` | `http://localhost:5000` | Where EMHASS answers | `FLEXD_EMHASS_URL` |
| `emhass_token` | - | EMHASS's API token, the value of `EMHASS_API_TOKEN` there | `FLEXD_EMHASS_TOKEN` |
| `timezone` | `UTC` | The house's clock, an IANA name such as `Europe/Berlin` | `FLEXD_TIMEZONE` |
| `language` | `en` | Of the messages for the household and for whoever looks after flexd: `en` or `de` | `FLEXD_LANGUAGE` |
| `currency` | - | Of the prices, such as `EUR`, for the page. When not given: the one evcc names, else amounts have no sign | `FLEXD_CURRENCY` |
| `timestep_min` | as EMHASS | Length of a step, `optimization_time_step` in EMHASS | `FLEXD_TIMESTEP_MIN` |
| `ts_round` | as EMHASS | How a plan's first step is rounded, `method_ts_round` in EMHASS | `FLEXD_TS_ROUND` |
| `horizon_steps` | - | How far ahead to plan; 24 hours when not given | `FLEXD_HORIZON_STEPS` |
| `data_dir` | `/data` | Where flexd keeps its files | `FLEXD_DATA_DIR` |
| `port` | `8321` | Port of REST and the simple API | `FLEXD_PORT` |
| `log_level` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` | `FLEXD_LOG_LEVEL` |
| `api_token` | - | Changes over HTTP need this token; at least 16 characters | `FLEXD_API_TOKEN` |
| `api_token_for_reads` | `false` | Reading needs the token too | `FLEXD_API_TOKEN_FOR_READS` |
| `allowed_hosts` | - | Public names flexd is reached by; addresses and local names need no entry | `FLEXD_ALLOWED_HOSTS` |
| `mqtt.enabled` | `false` | Publish the plan and take demands over MQTT | `FLEXD_MQTT_ENABLED` |
| `mqtt.host` | `localhost` | The broker | `FLEXD_MQTT_HOST` |
| `mqtt.port` | `1883` | Its port | `FLEXD_MQTT_PORT` |
| `mqtt.base_topic` | `flexd` | First part of every topic | `FLEXD_MQTT_BASE_TOPIC` |
| `mqtt.discovery_prefix` | `homeassistant` | Every machine appears in Home Assistant by itself, through MQTT discovery under this topic; empty switches it off | `FLEXD_MQTT_DISCOVERY_PREFIX` |
| `mqtt.username` | - | User at the broker; `flexd` when only a password is given | `FLEXD_MQTT_USERNAME` |
| `mqtt.password` | - | Password at the broker | `FLEXD_MQTT_PASSWORD` |
| `mqtt.protocol` | `3.1.1` | `5` lets the broker drop a retained setpoint when its time is over; needs Mosquitto 1.6 or later | `FLEXD_MQTT_PROTOCOL` |
| `deadline_rules` | 05:00-14:00 by 18:00; 14:00-05:00 by 06:30 | Ready by when, for machines without rules of their own. `finish_by` may name the days on which it holds, like `sat-sun 07:00`; a holiday is a Sunday | - |
| `min_saving` | `0.02` currency of the prices | Shown start times stay until others save the house more than this | `FLEXD_MIN_SAVING` |
| `worth_waiting` | `0.05` currency of the prices | A machine is suggested to start at once unless waiting saves the house this much | `FLEXD_WORTH_WAITING` |
| `at_home` | - | When somebody is usually at home and awake, like `06:30-22:00` or `mon-fri 16:00-22:00`: washing ends then, a dryer runs only then. When empty, washing ends between 05:15 and 22:00, and a dryer keeps to its quiet times | - |
| `cycle_offset_s` | `5.0` s | flexd plans this long after each step begins | `FLEXD_CYCLE_OFFSET_S` |
| `planning_budget_s` | `300.0` s | What one cycle may take, all its calculations | `FLEXD_PLANNING_BUDGET_S` |
| `stale_after_cycles` | `2` steps | A plan may be used for this long when no newer one comes | `FLEXD_STALE_AFTER_CYCLES` |
| `default_ttl_s` | `3600` s | How long a simple-API demand outlives its deadline | `FLEXD_DEFAULT_TTL_S` |
| `max_demands` | `32` | More needs at a time are refused, so that EMHASS can cope | `FLEXD_MAX_DEMANDS` |
| `save_debounce_s` | `5.0` s | Refreshes within this time share one write to the disk | `FLEXD_SAVE_DEBOUNCE_S` |
| `runtime_params_provider.path` | - | A file; relative means under `data_dir`. Either this or `url` | `FLEXD_RUNTIME_PARAMS_PATH` |
| `runtime_params_provider.url` | - | An address to GET it from | `FLEXD_RUNTIME_PARAMS_URL` |
| `runtime_params_provider.max_age_s` | `900.0` s | How old the document may be when flexd plans | `FLEXD_RUNTIME_PARAMS_MAX_AGE_S` |
| `extra_runtime_params` | - | Sent to EMHASS with every request, for values that never change | - |
| `fixed_loads` | `0` | How many loads EMHASS plans without flexd; they keep the first numbers | `FLEXD_FIXED_LOADS` |
| `fixed_load_names` | - | What the page and agents call them, in their order; also those of an automation that asks through flexd | - |
| `solve_without_demands` | `false` | Plan also while nothing is needed, for fixed loads and a battery | `FLEXD_SOLVE_WITHOUT_DEMANDS` |
| `evcc_optimizer.enabled` | `false` | Plan evcc's cars: be the server in its `OPTIMIZER_URI`. Read docs/evcc.md first | `FLEXD_EVCC_OPTIMIZER_ENABLED` |
| `evcc_optimizer.evcc_url` | - | Where evcc answers, to see which batteries it controls, what its cars are called and where its page is; when not given, port 7070 of the caller, without names | `FLEXD_EVCC_OPTIMIZER_EVCC_URL` |
| `devices` | - | Machines with a program | - |
| `power_groups` | - | Loads that together stay below a power | - |
| `standing_demands` | - | Needs that return daily | - |

Device types with programs of their own: `dishwasher`, `washing-machine`, `dryer`. What goes into the lists is in
[devices](devices.md) and in `flexd.yaml.example`.

`FLEXD_CONFIG` names the file (`/config/flexd.yaml`). Without a file the defaults
and the environment count.
