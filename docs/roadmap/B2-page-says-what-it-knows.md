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

## Outcome (2026-12-26)

- **"Wrong or missing"**: all nine, each with a test in `tests/test_says_what_it_knows.py`. Against `flexd-v0.5.0` those tests fail.
- **When flexd does not know, it asks**: "Washing should be finished since 10:30. Is that so?" with *Yes, finished* and *Still running*, or "The start was planned for 08:00. Did it run?". A missed load can be cancelled.
- **One start, one timer, one end per card**, those of the step the timer can hit; one text for the end of a run on Today, the wall and House.
- **A report says which load it means**: `which: "this"` or `"new"` at `running`. The page and the phone files use it. Two rounds of review found five ways in which an old card or message started, prolonged or
  overwrote another load; without a word from the client flexd can only guess.
- **Money** has the currency evcc names, or `currency` in the settings, else no sign.
- **Two people who do not know flexd**, both played by agents (Sonnet, only the five pictures, no guide), said for each button what it does. The first read "It runs" as a command and did not know what "Moved over and
  started" had started; both were changed. The second still found "It runs already, I started it" beside a timer worth a second look, so the buttons for the timer and for a start are worded apart now.
- **The audit has its column**: done, or left with a reason.

**Checked**: suite, both phone stands and the discovery stand of Home Assistant and Node-RED in German, compose run. **Not checked**: a real person of the household.

Kept as it was: names of states over REST and MQTT. New fields: `latest_end`, `latest_for_next`, `delayed_start_at` at a need, `usual_ready_by` at a device, `currency` in the status, `kind: no-time` on the wall.
