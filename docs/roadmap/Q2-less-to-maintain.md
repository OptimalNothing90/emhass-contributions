# Q2: less to maintain, and nothing on the page that puzzles

Branch `refactor/less-to-maintain` in this repo. Needs C3. Card FLEXD-1. Size L. flexd 0.7.0, before it is announced anywhere.

## Why

The owner on 2026-12-26: "more code means more maintenance", and flexd should be checked for plausibility. From 2026-12-22 to 0.4.1 the source grew from 3,112 to 14,704 lines of
Python, plus 2,288 for the page; the tests from 6,091 to 26,143. That is a lot for a program that recommends and switches nothing.

One text he did not understand: "It did not run" at a washing machine. In the demo it stands at a run that somebody had reported and whose time is up (`probably-done`).

## Start here

- The review by `gpt-6.3-astra` of 2026-12-26 on size and plausibility, against `flexd-v0.4.1`. Its result is added here under "Findings" once checked. Later code (C1, C4, C2, C3)
  is not in it: look at that too.
- [Q1](Q1-one-small-flexd.md), the first clean-up, and the rules under "Keep it small".

## The behaviour

1. **Smaller, and the same.** Rules that exist twice, code for cases that cannot happen, tests that say the same thing again. In small commits, each with the lines it saves.
2. **Features that cost more than they give** go into a list with a recommendation for the owner. None is removed without a yes.
3. **Texts.** Every text and button on the page and in the messages is understood without a guide. A question about the past says what flexd knows and what it asks, such as "You said it
   was running, and its time is up. Is it finished?".
4. **Plausible.** Times, energy and costs fit together and fit real machines, and two views never disagree about one machine.
5. Nothing new. No setting, no address, no state.

## Done when

- Lines before and after, for source, page, tests and guides. The source is clearly smaller; when it is not, the reason stands here.
- Coverage of the source is not lower than before, and the addresses, topics and files of 0.6.0 work unchanged.
- A person who does not know flexd gets five situations of the page and says what each button does. An agent without the guide may stand in; say which it was.
