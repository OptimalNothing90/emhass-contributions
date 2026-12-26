# C4: two calls for any automation

Branch `feat/two-calls` in this repo. Needs C1. Card FLEXD-1. Size S. flexd 0.5.0, before C2, whose files use the same addresses.

## Why

The owner on 2026-12-26: any automation must be able to **ask for the recommendation** and to **report that a consumer has started**, by an HTTP request or MQTT.
This is the base under C1 and C2: Home Assistant and Loxone are two users of it, not the only ones.

Tried on 0.4.0 that day: both work over HTTP. `POST /api/v1/devices/dishwasher/announce` with `wait_s` answers with best and latest start after 0.9 s, and a start that nobody
had announced is accepted. What stands in the way of somebody new:

- The two calls have different roots: `/api/v1/devices/<id>/announce`, but `/api/v1/needs/<id>/running`. `/api/v1/devices/<id>/running` is a 404 without a hint. MQTT and
  the simple API have both under `devices`.
- Asking and announcing are one. Whoever only wants to know registers a need. `what-if` can answer that, but it is made for something else and is hard to find.
- A consumer that flexd does not know has to be created first.
- No guide for "any automation". The two calls stand among twenty others in `docs/devices.md`.

## The behaviour

1. **Ask**: one call per device gives best start, latest start, program, delay and the "start now" signal of C1. It registers nothing. A second one, `announce` as today, also
   registers. Over MQTT the recommendation comes on the topics that exist, for a need that is announced.
2. **Report**: `running` and `done` under `devices` over REST as well. The addresses under `needs` stay.
3. **An unknown consumer** may be reported in one call with a name, its power and how long it runs. flexd takes it into the plan as running and offers on its page to keep it as a machine.
   A mistyped id must not become a machine without anybody noticing: without power and duration the answer is a refusal that lists the known ids.
4. **The same words over every door**: HTTP with JSON, plain addresses, MQTT, MCP. One table in the guide.
5. **The guide**, `docs/clients/any-automation.md`: one page, ask, report, finished, each as `curl`, as a plain address and as `mosquitto_pub`, each with its answer. First in the list of clients.

## Done when

- A test takes the examples out of the guide and runs them, HTTP against flexd and MQTT against a broker.
- Asking twenty times leaves no need behind and does not start twenty solves.
- The rules of "Keep it small": the new addresses call what exists.
