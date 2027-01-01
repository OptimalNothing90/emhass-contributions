# C3: one plan for the whole house, by changing one address

Branch `feat/emhass-door` in this repo. Needs B2. Card FLEXD-1. Size L. flexd 0.6.0.

## Why

The goal, in the owner's words on 2026-12-26: in the end battery, heating, car and machines come out of one plan, and flexd makes that very easy.

Today flexd can lead (`fixed_loads`, `runtime_params_provider`, the evcc backend), but a house that already runs EMHASS has to rebuild its automation for it: copy five or more lists
per load, turn its inputs into a document with the right first step, and stop its own calls ([emhass.md](../../prototypes/flexd/docs/emhass.md)). The first house got a
small program of its own in between, and that had an error at the first step which cost every second request its answer.

## The idea

flexd answers `POST /action/naive-mpc-optim` like EMHASS does. The automation that a house has already (Node-RED, Home Assistant, a script) sends flexd what it used to send EMHASS.
flexd takes these inputs, sets the needs of the house behind the caller's own loads, asks EMHASS once, and gives the answer back. **Moving over is one changed address, and going
back is the same.**

## First, half a day: does it hold?

Write the answers into this file before building more. If one of them is no, stop and say what follows.

1. What do real callers send and read afterwards? Take the recipes in `upstream/docs/cookbook/` and the EMHASS documentation: sensors by `publish-data`, `GET /api/v1/plan`, the
   response body. Which of these keep working when more loads stand behind the caller's?
2. Lists that the caller leaves out come from EMHASS's saved settings. Does EMHASS 0.21.0 give flexd enough (`/get-config` or the like) to fill in exactly these when it raises the number of
   loads? Compare both plans with no need waiting: they have to be equal.
3. What happens between two calls, when somebody announces a machine? flexd may ask again with the caller's last inputs as long as they are young enough. Which first step applies then,
   and what do forecasts look like that have to move by one step?
4. The result is an optimisation with a different number of loads at each call. What do consumers of `sensor.p_deferrable*` see?

### The answers (2026-12-26, measured against EMHASS 0.21.0)

A saved configuration with a heat pump (`thermal_config`), hot water, a car and a battery; the request of the
[Node-RED recipe](https://github.com/davidusb-geek/emhass/blob/v0.21.0/docs/cookbook/transport_nodered_mpc_orchestration.md) with forecasts over 48 steps.

1. **What callers read: it holds.** The answer to `naive-mpc-optim` is one line of text and never the plan. Callers read `GET /api/v1/plan` (`P_deferrable0`, ...) or the sensors of `publish-data`. A load behind theirs
   adds a column and changes none of theirs. **One consequence:** flexd has a `/api/v1/plan` of its own, so the caller's address needs a path: `http://<flexd>:8321/emhass` instead of `http://<emhass>:5000`. Everything a
   caller asks is found under it.
2. **Lists that are left out: it holds.** `GET /get-config` has every list. With one load more and all lists filled in from there, the plan is the same as when EMHASS pads its own; with the load added and nothing to do for
   it, the cost is the same to the last digit (7.6597 with `lp_solver_mip_rel_gap: 0`). It is not always the same plan: among plans of equal cost, or within the solver's gap of 1 %, EMHASS picks another one. So with
   nothing waiting flexd sends the request **as it came**, and does not add an empty load.
3. **Between two calls: within the same step.** Forecasts are lists from the first step on. In the same step they are right as they are, and flexd may ask again. In the next step each list would have to move by one, and
   EMHASS refuses a list that is one short. Making up the last value, or the battery's charge, is not flexd's business. A machine that is announced later gets its time with the next call of the house, a few minutes later
   with the usual rhythm.
4. **Sensors: it holds.** `publish-data` publishes as many loads as EMHASS's configuration has, whatever the last plan contains. Consumers of `sensor.p_deferrable*` see theirs and nothing of flexd's.

## The behaviour

- With no need waiting, the request and the plan are the same as without flexd.
- The caller's loads keep their numbers. flexd's needs follow behind.
- When the plan with the machines fails, the house gets its plan without them, and the machines get the reason. Heating and battery never go without a plan because of a dishwasher.
- flexd gone: the caller gets a connection error as with EMHASS itself. The guide shows the second address to fall back to.
- The EMHASS token of the caller is checked as EMHASS would.
- `runtime_params_provider` and `fixed_loads` stay for houses that want flexd to do the calling.

## Done when

- Simulated house with heat pump, hot water, battery, car over evcc and two machines: the automation of the cookbook, unchanged but for the address. One day, every step: the plan
  covers all of them, equal to EMHASS's own when nothing waits, and nothing the caller sent is lost.
- Failures: EMHASS away, flexd away, a machine without a possible time, a caller with wrong lists.
- A guide of one page: before, change this address, how to see that it works, how to go back.
- Gate `owner`: the first real house. Not before the pilot there has run for some weeks.
- The rules of "Keep it small".

## Outcome (2026-12-26)

- **One address changed**: the automation asks `http://<flexd>:8321/emhass`. A path of its own, since flexd and EMHASS both have a `/api/v1/plan`. [The guide](../../prototypes/flexd/docs/one-address.md) is one page.
- **Nothing waits: the request goes on as it came.** With needs, they come behind the caller's loads, and the caller gets EMHASS's own answer.
- **What flexd is not sure to read as EMHASS does, it does not read.** The request goes on as it came, the machines get the reason, and the plan before is void: EMHASS's new plan does not count with it.
- **flexd follows from the first call on**, also after a restart, until somebody ends it on the page or with `DELETE /api/v1/caller`. Whoever has set `runtime_params_provider`, `fixed_loads` or `extra_runtime_params` leads
  as before and gets `409` at the new address.
- **Two calls at once** are done one after the other. EMHASS has a single place for its result.

**Checked**: a simulated day against EMHASS 0.21.0 (`tests/e2e/check_one_address.py`): heat pump, hot water, battery, a car over evcc, a dishwasher twice and a washing machine. 96 calls; 30 with nothing waiting had the
plan of the unchanged request, 66 had all needs in it and were in time; the automation waited 1.5 s at most. Failures as tests: EMHASS away, a wrong token, a request flexd cannot read, a body that is no JSON, a machine without a
place, a full disk, a solve still under way, a step that ends meanwhile. Suite, compose run. Three rounds of review; the simulated day then found one more: evcc asking between two calls.

**A real house: since 2026-12-30**, first with 0.9.1, then with 0.9.3, in front of the EMHASS 0.21.0 that controls it.

- The night before, a copy of EMHASS got the house's real request every 15 minutes, directly and through flexd. In 28 runs with nothing waiting EMHASS received the same request both times and the
  cost was the same within a cent. Four plans put a hot water or battery step elsewhere: EMHASS solves to a gap of 1 %.
- With a dishwasher and a washing machine waiting, a call took 15 s at most.
- flexd was stopped for one call. The automation asked EMHASS itself, the house had its plan two seconds later, and the next call went through flexd again.
- The automation changed one address and got a fallback. Publishing and reading the plan still go to EMHASS directly.

On 2027-01-01 the first machine stood in that house's live plan: a dryer, recognised from its power meter while it ran, as one more load behind the house's own two. By then 0.10.0 had answered about
230 calls in two and a half days, and the automation had not needed its fallback once. Not seen yet: a machine that waits for its time in the live plan, and a car.

**Known and left**: numbers sent as text (`"48"`) are read by EMHASS and not by flexd. A request that has to wait until the next step has begun is sent on once, as it came, with lists that begin a step too early.
