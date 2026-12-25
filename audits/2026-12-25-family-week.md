# flexd 0.2.0 in a family with three children

Two tests on 2026-12-25: a simulated week with 55 loads and people who behave like people (against EMHASS `v0.21.0`), and a
walk through everyday situations by a reviewer (`gpt-6.3-astra`). The family is made up. Findings used here were reproduced or read
in the source a second time.

**Verdict.** As a planner flexd holds: no crash, no wrong plan after 30 presses at once, a restart, a power cut, an outage, a clock
change. As a help for a family it fails: **whoever follows it does not get the washing done.**

## The week

| Two seeds | Does what flexd says | Behaves like people | Without flexd |
|---|---|---|---|
| Loads run, of 55 | 42 and 38 | 46 and 49 | 55 and 55 |
| Of the loads put in, ready in time | 39 of 42, 32 of 37 | 41 of 43, 38 of 47 | 53 of 55, 54 of 55 |
| Hours from wish to start | 26 and 37 | 22 and 22 | 1.4 and 1.9 |
| Presses per day | 15 and 13 | 11 and 11 | 0 |
| Cost of the runs | 7.55 and 7.97 | 8.02 and 10.57 | |
| The same runs started at once | 10.33 and 10.57 | 10.81 and 13.21 | |

So following every suggestion saves 2.60 to 2.80 a week, made-up prices, for 13 to 17 loads that never ran and about 100 presses. The
mix of behaviour is invented; the order of magnitude is the point.

## Why

1. **The cheapest hour blocks the machine.** Washing announced at 15:40 is sent to 01:30. Until then nothing else can be put in, and a
   second load cannot be announced at all: the first need comes back.
2. **The plan ends when the program ends.** Nobody is at home at noon to unload; wet washing lies until the evening. A third of the
   first suggestions are for the night.
3. **Too much book-keeping by people**, and it is wrong as soon as somebody forgets it.

## Defects

| What happens | How it was checked |
|---|---|
| Taken time, machine never started: shown as "done" | `needs.py`, and the week |
| Own ready-by rules on a dryer drop its quiet night without a word | tried in the demo |
| An aborted or a different run rewrites the announced program: *eco* becomes 45 or 15 minutes, and the next `latest_start` is hours too late | reproduced |
| Two loads close together are learned as one program of 265 minutes | reproduced |
| 30 W of idle draw counts as running all day | reproduced by the simulation |
| A page without connection turns an old suggestion into "Best start: now" | `page.js` |
| Announcing a machine that has a need ignores another ready-by time, even `25:00`, and answers 200 | reproduced |
| Two people edit a machine: the last one undoes the other's quiet hours | reproduced |
| Washer at 16:30 is moved to 03:00 although the dryer waits for it today | reproduced |
| A failed plan for a car does not show when the house has one | `evcc_optimizer.py` and its test |
| The guides show a dryer that starts at 01:15 | `docs/clients/` |

## What it means

Saving a few cents must not cost a family its evening. The packages W1 to W3 turn the order round: first the washing gets done with as
little thinking as possible, then flexd saves what is left to save.
