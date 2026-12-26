# C3: one plan for the whole house, by changing one address

Branch `feat/emhass-door` in this repo. Needs C1. Card FLEXD-1. Size L. flexd 0.6.0.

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
