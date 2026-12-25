# A6: flexd suggests the program as well as the time

Branch `feat/choose-program` in this repo. Needs R1. Card FLEXD-1. Size M. Ships as flexd 0.3.0.

## Why

Loaded at 22:00, ready by 06:00, *eco* takes 5 hours: flexd finds the cheapest start until 01:00. Loaded at 08:00, ready
by 13:00, the same machine could run *eco* (5 h, 0.9 kWh) at once or *classic* (1.5 h, 1.4 kWh) at any time until 11:30.
With sun at noon *classic* is the cheaper one, although it needs more. Today flexd plans only the program it was told, or
the default. One minute after eight it says "missed" and does not mention that *classic* still fits. Tried in the demo on
2026-12-25; the owner wants flexd to choose.

## The behaviour

- **"Any program."** A need can be announced with `program: any`. flexd answers with a program and a time together, and
  with the best time and cost of each other program that fits: "classic at 11:00, 0.11; eco would have to start now, 0.27".
- **Only what the household allows.** A device lists the programs that "any" may use. A quick program is no replacement
  for a full load. For the ready device types choose a sensible list and say which.
- **The default stays.** Without `any` nothing changes, except for the next point.
- **A way out instead of a dead end.** When the named or default program no longer fits, the reason names the allowed
  programs that do, with their latest start. The need itself is not changed.
- **`latest_start`** for "any" is the latest one of all allowed programs, and the answer says per program until when it is possible.
- **The household decides.** Taking a time, or reporting a start, fixes the program. When a client names another one, that one
  counts. The program has to be chosen at the machine before its delay is set, so every answer puts it first.
- **Calm.** Program and time are one suggestion. It changes only under the rule of A4 for the whole schedule.

## Steps

1. The user's two cases as failing tests, with a price curve and with sun at noon.
2. Joint planning with a choice per need. Trying every combination grows too fast. Find a bounded way, for example improving
   one need at a time from the best schedule so far, inside `planning_budget_s`. Compare it with trying everything for
   up to three machines and write down how far it is off.
3. Cost is that of the whole house, as in `explain`. Reuse F3's questions and A4's planner; no second cost rule.
4. REST, simple API, MQTT, MCP and the page through the one action. On the page: "Any program" in the list, the
   program in the headline ("Best: classic at 11:00"), the others under "Other times". German and English.
5. Home Assistant and Node-RED files send the program that was suggested. Home Connect needs the program's key for that; a device
   without keys gets the message to the phone instead.
6. Learned programs (A3) count as soon as they have a name.

## Done when

- Tests: both cases above; eco one minute too late with `any` and without; two machines with `any` at once; `set` and
  `running` with another program than suggested; restart; EMHASS down (latest starts per program are still there); a noisy
  forecast does not make the program swing.
- `python -m pytest -q`, the compose smoke test, `check_day.py` and the browser tests pass. Needs without `any` send the
  same payload as before.
- "Keep it small" holds: `simplify`, lines added and removed, review with `gpt-6.3-astra`.
- The demo shows it: the dishwasher announced with "any program".
- Changelog, version 0.3.0, tag, CI green.

## Outcome

2026-12-25, branch `feat/choose-program`, on top of M3, for flexd 0.3.0. The tag comes with A7 and B1.

Loaded at 08:00, ready by 13:00, announced with `program: any`: "Best: classic at 11:00", and *eco* at 08:00 would cost 0.16
more. At 08:02 a plain *eco* is still missed, but the answer names *classic* until 11:30, and the page has a button for it.

- The need keeps the programs that will do, the schedule says which one is meant, and whoever reads the need gets both
  together. Taking a time or reporting a start fixes the program, or the one that was named.
- **The search.** The best plan so far is asked again with one machine on another program, until nothing saves any more or a
  minute is over. On 150 made-up days with three machines that found the same as trying every combination on 148; the other
  two were 0.022 and 0.035 dearer. It took up to 7 dry runs, mostly 4.
- **What "any" may use**: every program that has a name, except one called `quick`; `any_programs` at the device says
  otherwise. Dishwasher: eco, auto. Washing machine: eco, cotton. Dryer: cupboard.
- `extra_cost` is the difference of the whole house between two dry runs, the same number as in `choices`. No second rule for
  costs.
- `set` and `running` take a `program` on every way in. Home Assistant and Node-RED send the program that was suggested; a Home
  Connect machine gets it when the automation knows its key, else the phone says what to choose.

Checks:

- `python -m pytest -q`: `1465 passed, 1 skipped`; `tests/test_any_program.py` has a test for every line of "Done when" and one for each
  finding of the review that could be reproduced.
- Without `any`, 25 made-up households with chains, limits, set times and noise gave byte for byte the same requests and
  starts as `main` before.
- `bash tests/e2e/test_compose_smoke.sh` against EMHASS `v0.21.0`: `demo: start the dishwasher at ... with eco`, `E2E OK`.
- `tests/e2e/check_day.py`, with one machine on `any`: `DAY OK`.
- `run_home_assistant.py` and `run_node_red.py`: `flexd-stand-ha OK`, `flexd-stand-node-red OK`; the dishwasher got the program
  flexd had chosen and not the default.
- `simplify` with four readers: a second copy of three rules removed, no combination of programs asked twice. Review with
  `gpt-6.3-astra`: 20 findings, all confirmed. The main one: program, start and price could come from different plans, or belong
  to another program. Fixed, two of them by saying it in the guide (`choices` has up to three other programs; a dry run that has
  begun is not cut off after the minute). Two more looks at the fixes found 10 and 3, all fixed; one of them concerned needs
  without `any` (a run reported done came back to life when its program was corrected).
- Source: +730/-159 lines. One new setting, `any_programs` per device, with a default: flexd cannot know which program
  suits a full load.

Not checked: a real machine; the real `home_connect` integration and the real Node-RED package (both stand-ins; the action
`home_connect.set_program_and_options` is from Home Assistant's documentation); more than three machines with `any` at once; solve
times on a Raspberry Pi.
