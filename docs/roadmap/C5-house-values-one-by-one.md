# C5: what the plan says for the house now, value by value

Branch `feat/house-values` in this repo. Needs S2. Card FLEXD-1. Size S. Next minor version of flexd.

**The owner starts this package.** Do not begin on your own.

## Why

Machines and demands reach any home automation as single values: MQTT topics under `plan/devices/` and `plan/demands/`, lines under `/simple/devices/<id>/values`, and for
Loxone a file to import. Battery, sun, house, grid and the loads EMHASS plans without flexd (heat pump, hot water) do not. They are in `plan/full`, one JSON with the whole plan, in
`GET /api/v1/status` and on the page. A Loxone Miniserver would have to find the current step in that JSON by itself.

The question on 2027-01-01 was whether EMHASS needs a LoxBerry plugin of its own. It does not, when flexd closes this gap.

## Start here

Read on `main` at `68d7180`.

- `src/flexd/overview.py`: `FLOWS`, `_flows()`, `at_the_moment()`. They have the values for this moment already, and `GET /api/v1/status` (`house`) is where they come out.
  Take them from there; do not read the plan a second time. `at_the_moment()` lacks the loads EMHASS plans without flexd (rows of kind `fixed` in the timeline).
- `src/flexd/plan_view.py`: `usable()`, `usable_until`, `column()`. A plan that is no longer in force gives no value.
- `src/flexd/transports/mqtt_bridge.py`: `publish_plan()`, `_publish()` (retained, with an expiry under MQTT 5), and `_send_demands()`, whose timer sends again at the next change the plan holds.
- `src/flexd/transports/simple_api.py` (`/devices/{device}/values`) and `src/flexd/transports/loxone.py` (`VALUES`, `inputs()`, `address_of()`).
- `docs/clients/loxone.md`, `docs/exposure.md` (the read-only user of the broker, tokens for reading).

## The behaviour

1. **One source.** Status, MQTT and HTTP say the same numbers for the same moment.
2. **MQTT**, retained, one topic for each value under `<base>/plan/house/`:

   | Topic | Meaning |
   |---|---|
   | `valid` | `1` while the plan is in force, else `0` |
   | `valid_until` | until when, as at the demands |
   | `battery_w`, `sun_w`, `house_w`, `grid_w` | mean power of this step |
   | `charge_pct` | where the battery shall be at the end of this step |
   | `load_0_w`, `load_1_w`, ... | the loads EMHASS plans without flexd, by EMHASS's own number (`P_deferrable0`, ...) |

3. **HTTP:** `GET /simple/house/values`, one line for each value as at the machines, with `valid_for_s` in the place of `valid_until`.
4. **Loxone:** a file "House" to import, a virtual HTTP input that only reads. It contains what this house has: no battery, no line for a battery.
5. **It follows the step.** The values change when the step of the plan changes, not with the next plan. HTTP computes at each call; over MQTT the timer that exists gets the next step at which a value
   changes as one more time to wake up.

## Limits

- flexd switches nothing. No modes such as charge, hold or discharge, no registers, no rules that protect one make of battery. They stay in the home automation.
- **Say the signs** wherever the values are documented: `battery_w` and `grid_w` are positive when the battery or the grid gives, as in EMHASS.
- **0 W is a value.** That nothing is known is said by `valid` alone. When the plan ends, `valid` goes to `0` first and then the other topics are emptied; over HTTP the values stay in the answer as `0`, because a
  Loxone input keeps its last number when a line is missing. The guide puts `valid` in front of every use, and says what the automation does without a plan.
- flexd gone: the will on `available` exists. MQTT 5 drops the values by expiry; for brokers and clients that do not, the guide compares `valid_until` or `valid_for_s`.
- No new setting, except what "Names" below changes about one that exists.
- The values tell when a house is empty. They are for whoever may read the plan: not for a wall or family link.

## Decided, with the reason

- **How many loads, and which names, when the automation asks through `/emhass`.** The number is known: `scheduler.loads`, from the request or from EMHASS's settings. A name is not, because EMHASS has none for a
  load, and `fixed_load_names` is refused today without `fixed_loads` (`config.py`, "fixed_load_names has ... names"), which must not be set there. So the topics go by EMHASS's number, which does not change
  when somebody renames a load. For reading, let `fixed_load_names` stand without `fixed_loads`: more names than loads in the plan are ignored. The page then names them, too; today it says "fixed load 1".
  Mind that the page counts from 1 and EMHASS from 0. The Loxone file says both, for example "Load 0: Heat pump".
- **Several batteries.** EMHASS writes `P_batt_0`, `SOC_opt_0`, ... and `P_batt` for all together, and no `SOC_opt` (`upstream/src/emhass/optimization.py`, from `P_batt_{k}`). `battery_w` is always the sum. With one battery
  the charge is `charge_pct`, with several it is `charge_0_pct`, `charge_1_pct`, and so on. `at_the_moment()` has them as a list in `charge` already.
- **Home Assistant discovery: no.** EMHASS publishes battery, sun, grid and its loads to Home Assistant itself (`publish-data`). The same values from two sources would only raise the question which one counts.

## Done when

- A test reads status, `/simple/house/values` and the MQTT topics at the same moment and finds the same numbers: with one battery, with two, without sun and battery, and with loads of the automation while
  it asks through `/emhass`.
- A test moves the clock over the end of a step without a new plan: MQTT and HTTP have the values of the next one.
- A test lets the plan grow old: `valid` is `0` before any other value changes, nothing of the old plan stays retained, and a 0 W of a valid plan differs from it.
- After a restart of flexd and of the broker the topics are those of the plan in force, or `valid` is `0`.
- The Loxone file parses, and its lines match the answer of `/simple/house/values`, for each of the houses above.
- `docs/clients/loxone.md` has both ways: a subscription in the MQTT gateway of a LoxBerry, and the file without one. How that gateway passes on an emptied topic is tried or written down as not tried.
- The rules of "Keep it small". The existing stands pass.
- **Gate `owner`:** the file imported into a real Loxone Config, and the values seen in the Miniserver.

## Outcome (2027-01-01)

flexd 0.11.0. One function, `overview.house_values()`, takes the values where the page and status take theirs; MQTT, `GET /simple/house/values` and the Loxone file only give them names.

- **How many loads** EMHASS plans by itself is saved with the plan now. Before, a flexd that was started again did not know it until the next call of the automation.
- **`valid_until`** is the end of the plan in force, not that of the running step. With the end of the step every consumer with a countdown would fall back to its own control for some seconds at each step. So a flexd that is gone leaves the last
  step standing until then, and `flexd/availability` is what tells at once.
- **At a change of the step the values follow one after the other**, within milliseconds, and `valid` stays `1`, for the same reason.
- **What the running plan does not have** (sun in a short plan at night, a load less) is `0`, once it has been seen: an input keeps its last number when a line or a topic goes.
- **Without a plan of flexd's** after a request of the automation that it could not add to, `valid` is `0` until the next one, although EMHASS has a plan. The guide says it.
- On the way: a failed send over MQTT is tried again after 10 seconds also when it was the first one of a plan, for demands and machines too; status takes its time after it has asked EMHASS.

**Checked**: `tests/test_house_values.py` for the five houses of "Done when". In the simulated day of a house with two loads, a battery, the sun and steps of 15 minutes the values are the first row of EMHASS's own plan at each of 96 steps. In real time
(`tests/e2e/check_house_values.py`, steps of 5 minutes, EMHASS 0.21.0, Mosquitto, MQTT 3.1.1 and 5): a broker that is gone for seconds twice, one that is gone while a step ends, a flexd that is killed and comes back, the end of a step
without a new plan, the end of the plan.

**In a real house** since 2027-01-01: MQTT, HTTP and the first row of EMHASS's plan had the same numbers. On 2027-01-02 the owner imported the file into Loxone Config 17.2, and the Miniserver asks for
`/simple/house/values` every 30 seconds. The owner sees `valid` as 1 in the live view of Loxone Config; the other
values were not looked at one by one.

**Not tried**: the MQTT gateway of a LoxBerry, two batteries with a real EMHASS.
