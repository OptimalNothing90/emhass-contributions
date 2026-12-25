# F6: flexd uses only the plan it asked for

Branch `fix/flexd-plan-trust` in this repo. Needs F4 (same checks). Card FLEXD-1. Size M.

## Why

flexd's promise is that a consumer never acts on a wrong or outdated plan. A review on 2026-12-25 found
four ways around it, confirmed in the source:

- After a **rejected** cycle, `/simple/status` still answers `ok` while the old plan is young, and MQTT
  repeats the old setpoints. A client that only listens to `on` keeps running, also past its deadline
  when flexd or the broker connection dies.
- On its first start flexd accepts a plan that is up to a step old. EMHASS keeps the last good plan when
  a solve fails, so a plan from another caller or another set of loads can be taken for the answer.
- A plan that starts one step late passes the structure check. A device due by 05:30 can be told to run
  from 05:30. The first slot is also served, and counted, up to a step early.
- `p_min_w`, `interruptible` and a `current_power_w` outside the window are accepted and then lost or
  sent in contradiction to the window.

## Start here

- `prototypes/flexd/src/flexd/emhass_driver.py` (`run_cycle`), `plan_view.py` (`verify_plan_structure`,
  `_record_at`, `on_hours_elapsed`), `aggregator.py` (`grid_anchor`, `def_current_power`), `scheduler.py`,
  `transports/simple_api.py` (`status`), `transports/mqtt_bridge.py` (`publish_plan`).
- Upstream: `src/emhass/command_line.py`, the comment above `plan_store.record`: `/api/v1/last-run` and
  `/api/v1/plan` share one timestamp for a successful run.
- The one-step tolerance has a reason: `ts_round: nearest` and a request that crosses a grid boundary.
  Read the comments in `_record_at` before changing it.

## Steps

1. Tie the plan to the request. Read `last-run` after the POST: right action, successful, and the same
   timestamp as the plan. Note the plan's timestamp before the POST as well, so that an unchanged plan is
   never taken as new, also on the first start.
2. When the plan starts at another step than the payload assumed, rebuild and solve once more instead of
   accepting it. Serve and count the first slot by one rule that covers `nearest` as well.
3. One decision "may a consumer act now", used by every transport. After a rejected cycle: decide how long
   the previous plan may still be used, write the reason down, and answer the same on all transports.
4. Every setpoint carries its end (`valid_until`). MQTT publishes with message expiry where the client
   supports MQTT 5. The client guides switch a pump off on a state change, on `offline` and on timeout.
5. Refuse at registration, or honour, every field of a demand: `p_min_w` through
   `minimum_power_of_deferrable_loads`; `current_power_w` only inside the window; `interruptible` with F2
   and A1. No field may be stored and ignored.
6. The shared dry-run call: same token, same checks, `optim_status` read from the records, one 429 retried
   after `Retry-After`. A4 and F3 use it.
7. Provider documents: check lists per load or battery against their count and the inner series against the
   horizon. Require the first step for series that are positional.

## Done when

- `python -m pytest -q` passes in `prototypes/flexd`, with one test per bullet above that fails on the
  code before this package.
- The four transports (REST, simple, MQTT, evcc) give the same answer in a table-driven test over all
  cycle results.
- The compose smoke test has a phase with an infeasible solve after a good one: nothing reports `ok` as if
  the new demand were planned.
- Behaviour that changes for existing users is listed in the README's changelog section.
