# B2: the page says what flexd knows

Branch `fix/page-says-what-it-knows` in this repo. Needs C2. Card FLEXD-1. Size M. flexd 0.5.1, before C3.

## Why

The owner did not understand "It did not run" at a washing machine. The [review of size and plausibility](../../audits/2026-12-26-flexd-size-and-plausibility.md) found 66 such places. Several are not a
matter of taste: a missed load cannot be removed and blocks the queue, one card shows two starts, three views show three ends.

## Start here

- The audit. Its four rules for states, recommendations, buttons and instructions. The full report with file, line and proposed words in English and German is
  `.tmp/astra-size-plausibility.md` in the main checkout. Check each finding in the source of today; C1, C4 and C2 have changed some of these places.
- `src/flexd/page/text.json` is the source for the page, the messages and the blueprints; after a change run `python -m tests.client_words`.

## The behaviour

1. **"Wrong or missing"** in the audit: all of it, each with a test that fails first.
2. **One pair of times per card**: start, what to set at the machine and end belong together. The end of a running machine is the same on every view, with "at the latest" where it is open.
3. **Questions instead of claims**: "Should be finished since 12:05. Is it?" with *Yes, finished*, *Still running*. "Was it started at 08:00?" only where a start is not known.
4. **Estimates look like estimates**: "about" with a typical program, and once the hint to compare the duration with the machine.
5. **"Says too much, or puzzles"**: better words. The same thing has the same word on the page, in messages, in Home Assistant and in the guides.
6. Money has a currency. Take it from where it is known, such as evcc or Home Assistant; else a setting, and without one no sign.
7. No new state and no new address. The names of states over REST and MQTT stay as they are.

## Done when

- The tests of 1 and 2. Pictures of the five situations "loaded", "time taken", "runs", "should be finished" and "missed" in German, looked at one by one.
- Somebody who does not know flexd says for each button in these pictures what it does. An agent without the guide may stand in; say which it was.
- The audit gets a column: done, not true, or left with a reason.
- The rules of "Keep it small".
