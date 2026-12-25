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
