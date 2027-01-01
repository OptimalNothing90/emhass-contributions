# One plan for the whole house: change one address

Your automation asks EMHASS already, every few minutes, with prices, forecasts, the battery and your heat pump. Let it ask **flexd** instead. flexd puts washing machine, dishwasher and car behind your loads,
gets one plan from EMHASS and gives you EMHASS's answer. Everything comes out of one plan.

| | Before | After |
|---|---|---|
| Address | `http://<emhass-host>:5000` | `http://<flexd-host>:8321/emhass` |
| Token | EMHASS's | flexd's, when it has one; EMHASS's still works ([details](exposure.md#emhass-behind-flexd)) |
| What you send | | the same |
| What you read | `/api/v1/plan`, your sensors | the same, `/emhass/api/v1/plan` |

One real house has run through it since 2026-12-30, in front of the EMHASS 0.21.0 that controls it. With nothing waiting, EMHASS got the same request as before; with flexd stopped, the automation asked EMHASS itself and had its plan.
Not seen in that house yet: a machine that waits while the live EMHASS plans, and a car. Those were tried in a simulated day with a heat pump, hot water, a battery, a car over evcc and two machines.

## Before you begin

- flexd knows [your EMHASS](emhass.md). With Compose set `FLEXD_EMHASS_URL` and `EMHASS_API_TOKEN` in `.env`.
  Check **Is it working?** for connection and token errors. Keep the house empty in flexd until the first call arrives.
- `runtime_params_provider`, `fixed_loads` and `extra_runtime_params` are not set in `flexd.yaml`. They are for a house in which flexd does the asking; then this address answers `409`.
- Your automation asks `naive-mpc-optim`, at least every two steps (`optimization_time_step`). `dayahead-optim` goes on to EMHASS as it is, without the machines.
- **It waits 180 seconds for the answer**, whatever it is written in. When a machine has no time yet, flexd tries some starts first. After a minute and a half at most it stops and sends your request as it came; what EMHASS needs for that comes on top.
  180 seconds are enough for an EMHASS that needs up to a minute for a plan, 120 seconds as a rule for one that needs less than half a minute. When it was not enough after all: [no answer in time](#when-no-answer-comes).
- **It does not send the car when evcc asks flexd for it.** The car would be planned twice, and EMHASS would keep room for both. This is so from the moment evcc has `OPTIMIZER_URI`, also while it only watches.
  Take the car out of your automation then: set its `operating_hours_of_each_deferrable_load` to 0, and `operating_timesteps_of_each_deferrable_load` too if you send that one. Your other loads keep their numbers. Or leave it there, and evcc without `OPTIMIZER_URI`.

## Change the address

Everywhere the automation names EMHASS, for example in Home Assistant:

```yaml
rest_command:
  emhass_mpc:
    url: http://<flexd-host>:8321/emhass/action/naive-mpc-optim   # was http://<emhass-host>:5000/action/naive-mpc-optim
    method: post
    timeout: 180
    headers: {authorization: "Bearer <the token>"}
    content_type: application/json
    payload: "{{ payload }}"
  emhass_publish:
    url: http://<flexd-host>:8321/emhass/action/publish-data
    method: post
    headers: {authorization: "Bearer <the token>"}
    content_type: application/json
    payload: "{}"
```

`/emhass/action/...`, `/emhass/api/v1/...` and `/emhass/get-config` go on to EMHASS. With an API token set in flexd, flexd checks the token and goes on with its own of EMHASS; without one your token goes on as it is. EMHASS's pages and its settings stay at EMHASS.

## How to see that it works

1. After the next call, **Is it working?** on flexd's page has the line "Your automation asks EMHASS through flexd, last 14:05".
2. Your sensors are as before.
3. Announce a machine. After the next call it has a start, and `/emhass/api/v1/plan` has one more column, `P_deferrable<n>`, behind yours.

**To act on the plan without searching it**, read battery, sun, grid and your own loads [one by one](emhass.md#what-the-plan-says-for-the-house), from MQTT or one plain address. Give your loads names with `fixed_load_names` in `flexd.yaml`; that is the only one of
the settings for loads that goes together with this address.

## What flexd promises

- **Nothing waits: nothing changes.** The request goes on as it came.
- **Your loads keep their numbers.** flexd's come behind. `publish-data` publishes as many loads as EMHASS's settings have, so your sensors do not see flexd's. Only if you send fewer loads than EMHASS has saved, send `number_of_deferrable_loads` with `publish-data`, too.
- **What you leave out** comes from EMHASS's settings, as always. What you send counts for more, `method_ts_round` too: flexd takes it from each request. Send the same one with `publish-data`; EMHASS goes by its saved one there otherwise, with or without flexd.
- **The house never goes without a plan because of a machine.** When there is no plan with the machines, or flexd cannot add to your request (`heat_topology`, a shortened first step, another step length, numbers sent as text), your request
  goes on as it came. The machines get the reason, and it stands on flexd's page. Until your next call nothing of flexd's starts by the plan before: what EMHASS has planned now does not count with it.
- **flexd asks no longer by itself.** Between two calls it asks again only when something new is announced in the same step, because your lists begin at that step. Otherwise a machine gets its time with your next call. This
  stays so after a restart.

## When no answer comes

| What the automation sees | What it means | What to do |
|---|---|---|
| Connection refused, or `502` or `503` | flexd is away, or does not reach EMHASS | Ask EMHASS directly: the same request to the old address, with EMHASS's token. The machines are missing in that plan, and nothing else |
| No answer in time, connection broken off, or `504` from a proxy | flexd is most likely still planning, or its computer is off | Ask `http://<flexd-host>:8321/healthz`; it needs no token. **It answers: do nothing.** No answer within 10 seconds: ask EMHASS directly |

Why nothing: flexd finishes the plan although nobody waits for it any more, and EMHASS has it a little later. Until then the plan before is in force, and your next call is at most a step or two away.
If you publish after each call (`publish-data`), do it a minute later or with the next call.

Asking EMHASS directly while flexd still plans makes a second caller. EMHASS refuses one of the two (`429`), or the plan that comes last counts. If that is yours, flexd does not see it, and goes on naming times for machines that EMHASS has not planned.
Your next call through flexd puts that right.

## How to go back

Stop flexd and restore the old address in the automation. Verify the next plan and your sensors.
Leave flexd stopped while your automation calls EMHASS directly.

Only if the automation has stopped asking and you have [moved its inputs](emhass.md#which-emhass-does-flexd-talk-to)
to flexd, use **It does not ask any more: flexd shall ask by itself** under *Is it working?* or `DELETE /api/v1/caller`.
That makes flexd the sole caller.
