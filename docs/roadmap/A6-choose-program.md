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
