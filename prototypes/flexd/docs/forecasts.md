# Forecasts from outside

flexd runs against a stateless EMHASS. With forecasts configured in EMHASS itself there is nothing to do here.
If something of yours computes them (prices, sun, load, the battery's charge), let it write **one JSON
document**, and flexd reads it before every plan.

```yaml
runtime_params_provider:
  path: runtime-params.json     # a file under data_dir, or an absolute path
  # url: http://relay:8080/runtime-params.json     instead of path: an HTTP GET
  max_age_s: 900
```

With the Compose bundle, `data_dir` is flexd's volume: `docker compose cp runtime-params.json flexd:/data/` puts a file
there. A program that writes it again and again is better reached by `url`. After changing `flexd.yaml`, restart with
`docker compose restart flexd`.

The document holds EMHASS's own runtime parameters: `pv_power_forecast`, `load_power_forecast`,
`load_cost_forecast`, `prod_price_forecast`, `soc_init`, anything `naive-mpc-optim` accepts. Example:
[`tests/fixtures/runtime_params_provider.json`](../tests/fixtures/runtime_params_provider.json). It wins over
`extra_runtime_params`. Keys flexd sets itself (the deferrable lists, `prediction_horizon`) are dropped with a
warning, unless `fixed_loads` says that the per-load lists describe loads of yours.

**flexd never plans on old or misplaced data.** When a check fails, the cycle ends as `stale_inputs`, the plan
before it stays, and the reason is on `flexd/plan/state` and in `last_cycle.json`.

| Check | Why |
|---|---|
| `generated_at` (ISO 8601 with offset) is younger than `max_age_s` | an outage of your relay must not go unnoticed |
| `first_step_start` equals the first step of the plan about to be made. Required as soon as there is a list over time | entry *i* of a list means step *i*. With 30-minute steps and `ts_round: nearest`, a change at 12:20 starts a plan that begins at **12:30**; a document made for 12:00 would be read one step shifted |
| every list over time has exactly `horizon_steps` entries, lists per battery one per battery, lists per load one per fixed load; a series inside such a list again has `horizon_steps` entries | EMHASS would fill up or cut silently |

Lists that are none of these (per-plant PV settings such as `surface_tilt`) belong in `extra_runtime_params`, which
is not checked.

Mind the order at a boundary. flexd plans `cycle_offset_s` (5 s) after it. Write the document for the coming step
shortly before, or raise `cycle_offset_s` above the time your relay needs. Stamp the boundary it was built for, and use
the same rounding as EMHASS.
