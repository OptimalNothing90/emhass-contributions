# M1: agents use flexd through MCP

Branch `feat/flexd-mcp` in this repo. Needs Q1. Card FLEXD-1. Size M.

## Why

"The dishwasher is loaded, ready for breakfast" should be one call for an assistant. Today an agent has to read an
OpenAPI file with about thirty routes and learn flexd's rules from a guide.

## Start here

- Q1's actions module; `transports/`, `access.py`, `docs/clients/agents.md`.
- The MCP Python SDK. Look its current documentation up before writing: names have changed between major versions.
  Known on 2026-12-25: a mounted app's lifespan never runs, so flexd's own app has to enter
  `session_manager.run()`; `transport_security` holds the allowed hosts and origins; `stateless_http` exists.

## Steps

1. The household's side first: devices can be created, changed and removed through an action. Devices from
   `flexd.yaml` are read-only there and marked as such; all others are stored in the data folder. One owner per
   device, no merging of the two.
2. MCP over streamable HTTP at `/mcp`, inside flexd, on by default. Same token, host and origin checks as the
   REST API; no second set of rules. A small stdio entry point for clients that need one.
3. Few tools, named after what a person wants: overview (devices, needs, times, state of the plan), announce a
   need, take a time, report running or done, cancel, manage a device, explain a time. F3 adds what-if. Each tool
   calls one action from Q1.
4. Answers an agent can act on: short, times with offset and in words ("in 3 h 10 min"), a `next` hint, and
   errors that name the fix and the valid values.
5. Mark which tools change something, so that a client can ask its user first. No tool switches a device.
6. Resources: vocabulary and rules on one page. The same text is the start of `docs/clients/agents.md`; do not
   write it twice.

## Done when

- `python -m pytest -q` passes, with tests through the SDK's own client: every tool, token missing and wrong,
  foreign origin, unknown device, too late to be ready.
- The descriptions of all tools together are under 1,500 tokens (measured, in `## Outcome`).
- An agent that knows nothing about flexd, given only the MCP address, does this without help: add a dryer, announce
  dishwasher and dryer for 06:30, say when to start them, move one, explain why. The transcript is in `audits/`
  or summarised in `## Outcome`, with every wrong turn and what was changed because of it.

## Outcome

2026-12-25, branch `feat/flexd-mcp`.

- `python -m pytest -q`: `918 passed, 1 skipped`. `tests/test_mcp.py` asks flexd with the SDK's own client: every
  tool, over HTTP with the token, without it and with a wrong one, a foreign origin and host, over stdio, an
  unknown device, too late to be ready.
- `bash tests/e2e/test_compose_smoke.sh` against EMHASS `v0.21.0`: `E2E OK`; an MCP call explains the washer's
  time from inside the image.
- **Eight tools, 1,321 tokens in all** (o200k_base, names, descriptions and argument schemas together; the
  descriptions alone 176).
- **A newcomer agent, twice.** It got the MCP address and this request: add a dryer, dishwasher and dryer ready by 06:30,
  when to start; I would rather start the dryer at 23:00, does the dishwasher stay, and why that time.
  - First run: done without help, in 24 calls, 12 of them the same question while it waited. Wrong turns and what
    changed: `take_time` did not say what became of the dishwasher (it now waits for the plan and answers
    with the other machines' times and whether they moved); "ok" stood beside "planning" (`overview` now says that a plan is on its way);
    `explain` had one cost and no reason (now hour by hour, with the price of a kWh then and on average); whole profiles in
    the answer of `save_device` (now length and energy); a start at midnight without a word about the machine's own timer (now
    in the hint).
  - Second run: 8 calls, every question answered. It had taken the default program without noticing; `announce` now names
    it and the others there are.
- `simplify` with four readers: 15 items taken. Source: 957 lines added, 55 removed; flexd has 7,532.
- Review with `gpt-6.3-astra`: 18 findings, all fixed. The worst: a planning cycle could outlive flexd's own new start
  and write beside the next one; a removed machine's run could come back to life; one id could mean a device
  and a demand; costs were wrong after somebody had chosen another time; a token in the address of the forecast
  document reached agents through an error text; the SDK drops arguments it does not know, so a mistyped
  `not_before` was lost.

Decisions:

- A device from `flexd.yaml` is read-only over the API; saved ones are in `devices.json`. When both describe an id, the
  file counts. No merging.
- `PUT /api/v1/devices/{id}` replaces the whole definition. The tool `save_device` keeps what is left out, because an agent
  names what it wants to change.
- `announce` and `take_time` wait for the plan, at most 45 seconds. Callers that come together share one solve.
- `explain` waits for a plan that is coming anyway and starts none: it is marked as reading.
- MCP has no switch to turn it off. It opens nothing that REST does not open, and passes the same guard.

Not checked: clients other than the SDK's and the script used for the newcomer; the memory `mcp` takes on a small computer.
