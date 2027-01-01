# R4: what the first reader from outside found

Branch `fix/first-reader` in this repo. Needs S2. Card FLEXD-1. Size S. flexd 0.10.1.

## Why

LesIT1, who runs EMHASS as a Home Assistant add-on with a script of their own, read the README and the guide for one address on 2026-12-30
([comment](https://github.com/OptimalNothing90/emhass-contributions/issues/1)). Four points, each of which the next reader will meet as well.

## The points

1. **A timeout is not "flexd is away".** `docs/one-address.md` tells the automation to ask EMHASS directly after a connection error and says nothing about a timeout. flexd may still be planning then. A second
   request to EMHASS is refused with 429 or replaces the plan with the machines by one without them, which flexd does not see. Their script stops at 120 s; the guide gives 180 s for `rest_command` only.
   - Say what to do: refused connection or 502 to 504: ask EMHASS directly. Timeout: do not; the plan before is still in force, and the next call is a step away. Give the time to wait for any automation, and what follows from a shorter one.
   - Look at the code first (`scheduler.run_for`, `CALLER_WAITS_S`, `SHARE_WITH_MACHINES`): can flexd keep to less when the caller waits for less? It sees when the caller has hung up. If a few lines make it give up its
     search then, and the house keeps one plan that flexd knows, do that; otherwise only the guide.
2. **The car twice.** An automation that sends the car as a load of its own, and evcc that asks flexd: the car is planned twice. Say in `docs/one-address.md` and `docs/evcc.md` to take it out of one of them, and which.
3. **The add-on.** The README's row for people who have EMHASS does not say that the add-on stays where it is and flexd runs beside it. The guide for Home Assistant does. One half-sentence and the link.
4. **`method_ts_round` in the request.** flexd goes by what EMHASS has saved, or by `ts_round` in `flexd.yaml`. A request that names another one reaches EMHASS with it, the plan then begins at another step than flexd
   reckoned with, and is refused (`plan_check`, `PlanStartMoved`): the house gets a plan, the machines never do. `caller.understood()` compares the step length of a request in the same way and refuses with a reason. Take
   the rounding of the request where that is as short, else refuse with a reason that says what to change.

Also read `docs/` once as somebody with the add-on and a script of their own, and fix what else such a reader would stumble over.

## Done when

- A test for 4: a request with `method_ts_round` `first` at an EMHASS that has saved `nearest`, in the second half of a step; the machine is in the plan, or the reason is on the page.
- A test for 1, if code changes: the caller hangs up while flexd searches for a start.
- The guide answers each of the four questions in the words of somebody who has not read the code.
- The rules of "Keep it small". The existing stands pass.
- **Gate `post`:** an answer to LesIT1 with what has changed.

## Outcome (2027-01-01)

1. **Timeout.** flexd does not give up when the caller hangs up, on purpose: it finishes the plan, EMHASS has it, and flexd knows it. Giving up would leave the house without the plan it asked for. What was wrong is the time: a cycle of flexd's
   own could keep the caller waiting for up to five minutes. Now it has one minute, and what the caller has waited comes off the minute and a half for the machines. The guide gives 180 seconds for any automation and says what to do:
   refused, or 502 or 503: ask EMHASS directly; no answer: ask flexd's `/healthz`, and when that answers, do nothing.
2. **The car twice.** Both guides say to take it out of the automation, by hours (and time steps) of 0, or to leave evcc without `OPTIMIZER_URI`. Also while evcc only watches.
3. **The add-on.** Half a sentence and the link in the README.
4. **`method_ts_round`.** Taken from the request. A value EMHASS does not know is refused with the reason, and the request goes on as it came.

Also found while reading: the guide for an EMHASS that exists began with the settings for a house in which flexd asks, which an automation's owner does not need; it begins with one address now. `publish-data` needs the same
`method_ts_round` as the request, and `number_of_deferrable_loads` when it is smaller than the saved one; that is so in EMHASS, and the guide says it.

**Checked** with EMHASS 0.21.0 that has `nearest` saved and a request with `last`: 0.10.0 refuses the plan and two machines have no time, 0.10.1 gives both one. A caller that hangs up after a quarter of a second and asks EMHASS directly:
its plan is there first, flexd's with the machines comes after it and stays. Not tried: a caller whose direct request lands just after flexd's; flexd does not see that, and the guide says so.
