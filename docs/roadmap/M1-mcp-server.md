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
