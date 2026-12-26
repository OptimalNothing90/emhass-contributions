# W2: flexd asks for less and says only what matters

Branch `feat/fewer-presses` in this repo. Needs W1. Card FLEXD-1. Size M. Part of flexd 0.4.0.

## Why

13 to 15 presses a day in the family week. Target: at most five on a normal day, ten on a big washing day, and at most two messages.

## The behaviour

- **The task ends when the drum is empty.** "Washing is done since 17:10: taken out / remind me in 20 minutes." With a dryer in the chain,
  "moved over" is one press for both.
- **What the machine can do.** Once per device: start in hours, ready in hours, clock time, no delay at all; and its steps. The page then shows
  only what can be set ("Ready in 7 h", ends 15:17). Without a delay function: "Start it at 16:30", with a reminder. The calculation for steps
  exists (`actions.py`) and is used by the Home Assistant file only.
- **One press where a meter sees the rest.** With A7 nobody reports running or done.
- **Messages** go to the household, not to one person: the first answer settles it for all; one reminder at most; none for changes of price
  or of the plan. A fault goes to whoever looks after flexd.
- **Exceptions that end by themselves:** quiet for longer today; urgent once; holidays until a date; away until a date (no machines, no reminders;
  car and heating stay).
- **A reserve in the car:** for cars without evcc a minimum that is charged at once; for evcc the page names its own setting for that.

## Done when

- Presses and messages per day in `check_family.py`: the targets above, with and without a meter.
- An unanswered message, two answers at once, a late answer to an old message (tests).
- The rules of "Keep it small".

## Outcome (2026-12-26)

**The family week**, `tests/e2e/check_family.py`, seeds 1 and 2, 55 loads each, everybody follows flexd, EMHASS `v0.21.0`:

| | W1 | now, no meter | now, with a power meter |
|---|---|---|---|
| Loads run | 55, 55 | 55, 55 | 55, 55 |
| Ready in time | 54 of 54, 54 of 54 | 54 of 54, 54 of 54 | 52 of 54, 52 of 54 |
| Presses a day, mean | 21, 21 | **11.6, 10.6** | **6.5, 6.0** |
| Presses on the busiest day | | 23 for 11 loads, 20 for 8 | 13 for 11 loads, 10 for 9 |
| Messages a day, most | none existed | 4, 3 | 4, 4 |
| Dryers at night | 0, 1 | 0, 1 | 0, 1 |

**The targets are met in part.**

- *At most five on a normal day*: met for the day in the spec's sense (the dishes, and one washing with the dryer: three presses, no message,
  `test_a_normal_day_takes_five_presses`). This family has five to eleven loads a day. Without a meter that is 7 to 23 presses, about one and a
  half for each load.
- *Ten on a big washing day*: only with a meter, and there not always.
- *At most two messages*: on most days. The days with three or four are the evening on which EMHASS is away (flexd has no time for a load and says
  so) and days on which several machines are forgotten.

With a meter two dishwashers a week ended half an hour late, in both seeds and before this package as well. See "After the merge".

The one dryer at night is the one of W1: EMHASS was away, and somebody started it by hand.

**How it works.** `take` ("I follow flexd") takes the first time flexd finds within 15 minutes, as long as somebody stands at the machine; after
that a message says so. `then` announces the dryer with the washer. A washing machine is `to_empty` until somebody has taken the load out, or the
next one is in. Messages are computed and not stored; only what each client has been handed is remembered. An answer names a message, is read and
carried out under one lock, and the first one counts (`409` for the others).

**The new settings, and why flexd cannot find them out:** `delay` at a device (what its timer can do) and `delay_step_min` (its steps): nothing
but the front of the machine says so. Empty by default, then everything is as before.

**A reserve in the car** (`reserve_wh`) is a demand of its own beside the goal, in whole steps from the next quarter of an hour on, planned like all others.
In a power group it gives way to what runs, and what it does not get is charged with the rest.

Checked on the final state: suite 1817 passed, `E2E OK`, `DAY OK`, real EMHASS 10 passed. On the state before the last fix, which only
touches the reserve of a car: `flexd-stand-ha OK`, `flexd-stand-node-red OK`, the weeks above.

`simplify` first (four reviewers), then `gpt-6.3-astra` in four rounds: 23 findings and small ones, 19 and small ones, 14, and 8. Rounds two to four mostly found
defects in the fixes of the round before; hence the new limit in "Keep it small". The three severe ones of the fourth round are fixed with tests and
were not reviewed again. Source +1366/-165, more than "keep it small" would like: messages, exceptions, the timers and the reserve are four features in one package.

**Known and left for W3 or later:**

- Two people at the same second: a refused chain ("washer, then dryer" while ten loads wait for the dryer) can bring back the message about a drum that
  somebody has just reported as empty.
- An old "start it now" message still answers for a start that was moved within the same minute.
- "Urgent" pressed twice on a load without a time asks for no new plan the second time; the next one comes within 15 minutes.
- Of two cars with a reserve in one power group the one first in the alphabet is served first. The other gets the rest later.
- `valid_until` of a demand says how long on or off holds, and not how long the power does (older than W2). A charger that loses flexd within a step of less power
  keeps the higher one until then.
- MCP reports "loaded" and "moved over" as two calls. The limits of the week are printed and not asserted.
- After a restart of flexd, messages that still count are handed on once more.

Not checked: real machines, chargers, meters, phones; a Raspberry Pi; a real family.

### After the merge

**Missing at the merge:** the week "like people" (they forget, press late, and choose their own hour). It had been started and was stopped before it
was done, and the Outcome did not say so. Its result, on the common state with W3, is under "The week like people".

**The late dishwashers** (2026-12-26). Dishes dry at the end with 10 to 20 W, and a meter takes any moment of that for the end: 3 h or 3.5 h of 4 h.
All four late loads of both seeds were that.

- For a `type: dishwasher` a learned program is now planned at least until the end of the one described under the same name, when the runs can have
  been that one. That alone fixed three of four: at 3 h of 4 h the run no longer counted as this program.
- So a run that ends anywhere in the quiet end of a described program now has its length, for its name. Whether a run is over is decided as before.
- With EMHASS `v0.21.0`: **54 of 54** in time in both seeds with a meter (52 and 52 before), nothing else changed.

Checked: suite 1832 passed, `E2E OK`, `DAY OK`, real EMHASS 10 passed. `gpt-6.3-astra` in three rounds, the third because the second found a pause
in the heating that would have passed as the end. The last correction gives the decision "is it over" back its old form; it has a test and was not reviewed again.
Left: the run itself is still reported as done when the power is gone, up to an hour before the dishes are dry.

### The week "like people" (2026-12-26)

Against EMHASS `v0.21.0`, seeds 1 and 2, with W3. W1 was measured again with the same people: until now what somebody forgets or does wrong came from
one row of random numbers and changed with every press; now it belongs to the load. The simulated clock also went back an hour at the clock change.

| | W1, no meter | now, no meter | now, with a power meter |
|---|---|---|---|
| Loads run | 55, 55 | 55, 55 | 55, 55 |
| Ready in time | 52 of 53, 50 of 51 | **52 of 53, 49 of 50** | 52 of 53, 49 of 50 |
| Presses a day | 13.1, 11.9 | 8.4, 9.1 | 7.9, 8.0 |
| Washing wet for over an hour | 1, 3 | 0, 2 | 0, 2 |
| Dryers at night | 2, 1 | 3, 2 | 3, 0 |
| Messages, busiest day | none | 4, 3 | 4, 3 |

No worse than W1 on these two. **On eight seeds** (455 loads, with the stand-in for EMHASS) all loads run, and 409 of 426 are in time, with W1 416. That is worse, and this is why:

- With W1 many dishwashers started at once in the evening, past flexd, which believed the machine still full. Now people follow it into the night.
- Whoever does what flexd says is late less often: 1 load, with W1 3. Those who named another program than they started (5, with W1 1) or forgot
  the start for hours (5, with W1 3) are late more often, because their run is planned closer to its time.
- For that: 9.3 presses a day instead of 12.8, washing wet for over an hour 11 times instead of 25, and three times the saving.

A reserve before "ready by" for runs at night would help those who err. It costs those who do not, so it is a decision and no fix.

**Two defects it found**, both fixed with tests:

- With a meter: somebody washes something without a word, and flexd took that run for the load whose turn it was. Its owner was refused at "it is in",
  and its dryer was to start before there was washing. What the person says counts now, and the run gets an entry of its own.
- A dryer announced with its washing ("then into the dryer") was missed when the washing began late, before there was anything to dry.

Checked: suite 1932 passed, `E2E OK`, `DAY OK`, real EMHASS 10 passed, `flexd-stand-ha OK`, `flexd-stand-node-red OK`. `gpt-6.3-astra` in two rounds: 7 findings
(two severe) and 2 (both severe), all reproduced first. The last two fixes were not reviewed again.
The weeks without a meter ran before these review fixes; the eight seeds gave the same numbers before and after.

Left: a load that nobody ever reports (its owner uses the machine without a word) stays in the queue until somebody cancels it.
