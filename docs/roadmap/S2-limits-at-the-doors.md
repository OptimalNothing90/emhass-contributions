# S2: limits at the doors

Branch `feat/safer-doors` in this repo. Needs Q4. Card FLEXD-1. Size M. flexd 0.10.0.

## Why

Before flexd is announced, the owner had the ways into it looked at. No token and no right of a link could be got around. What comes in from outside had too few limits in some places.

## The work

- One token: whoever has flexd's may use `/emhass/`, and flexd goes on with its own token of EMHASS.
- Limits for times, sizes, numbers and words, each at one place in the code.
- A demand that cannot be met does not cost the house its plan.
- evcc's name and address only from the evcc that somebody has named.
- [Who can reach what](../../prototypes/flexd/docs/exposure.md) says all of it.

It stays a simple service for a home network: no accounts for each device, no TLS in flexd, no rate limits.

## Done when

- A test for each limit, and a run of odd values against every door with no error 500 and every page still answering.
- A fresh look by somebody who sees only the new code and the guide.
- Suite, compose run, and the stands of Home Assistant and Node-RED with their files unchanged.

## Outcome (2026-12-30)

- **One token.** With an API token in flexd, `/emhass/` takes that one for every request, and flexd goes on with its own token of EMHASS. EMHASS's own still works there when flexd has it. Without an API token nothing changes.
- **Limits, each at one place:** times (`models.Instant`), words (`models.Text`), a request (`BodyLimitMiddleware`), room for machines (`Registry._leave_room`), one machine's programs and windows (`config.MOST`), evcc's request and state. A saved file with an entry outside them loses that entry and nothing else.
- **A demand that cannot be met.** When EMHASS finds no plan, dry runs beside the machines that run tell which demands fit together, the smallest first. The plan is made with those, and the page names the rest. With EMHASS 0.21.0 and three
  impossible demands beside two possible ones and a machine: exactly the three are left out, in 2 seconds.
- **Links.** One to the house counts only when it was made with the token that is set now, and no link makes other links.
- **evcc.** Name, link and currency only from the evcc that `evcc_url` names. flexd does not go by the sender's address: behind Docker's networks that is often the gateway's. The API token in `OPTIMIZER_URI` decides who may ask.
- **Values for Loxone:** `start_at_in_min` is 0 only while flexd recommends the start.

**Checked**: a test for each limit (`tests/test_safer_doors.py`); a run of odd values against every door of a real server with EMHASS 0.21.0, no error 500 and every address still answering; two looks by somebody who had only the code and the guide, 18 findings; two rounds
of review by Astra, 15 findings. What was real is mended, the rest stands below. Suite; image, compose run and the simulated day; the stands of Home Assistant, with machines that appear by themselves, and Node-RED, with their files as before.

### Left, for the owner to decide

| | What it is | Recommendation |
|---|---|---|
| Agents that may only read | Over MCP a client may do everything or nothing. A second address with only the reading tools, and a kind of link for it, is about 40 lines and one more door to keep | Do it when somebody lets an agent work without asking. Until then the agent's own program asks before each tool that changes something |
| More loads than EMHASS takes | With about 100 machines running at once there is no plan. No house has that | Leave it |
| `demands.json` with long profiles | Some MB after hundreds of runs with a value for each minute; it stays within `MAX_ENDED` runs | Leave it |
| `evcc-0` as the name of a demand | While evcc's cars are not planned, a client can take it. Switching evcc on later needs that demand gone | Leave it; the message names the owner |
