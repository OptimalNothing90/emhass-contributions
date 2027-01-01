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
