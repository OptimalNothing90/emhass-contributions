# Q2: less to maintain

Branch `refactor/less-to-maintain` in this repo. Needs C3. Card FLEXD-1. Size L. flexd 0.7.0, before it is announced anywhere.

## Why

The owner on 2026-12-26: "more code means more maintenance", and flexd should be checked for plausibility. From 2026-12-22 to 0.4.1 the source grew from 3,112 to 14,704 lines of
Python, plus 2,288 for the page; the tests from 6,091 to 26,143. That is a lot for a program that recommends and switches nothing.

The words of the page went into a package of their own, [B2](B2-page-says-what-it-knows.md).

## Start here

- [The review of size](../../audits/2026-12-26-flexd-size-and-plausibility.md) at `flexd-v0.4.1`; the full report is `.tmp/astra-size-plausibility.md` in the main checkout. It found no large dead part: 200 to 400
  lines of source and 350 to 650 of tests with the same behaviour. Later code (C1, C4, C2, B2, C3) is not in it: look at that too.
- [Q1](Q1-one-small-flexd.md), the first clean-up, and the rules under "Keep it small".

## The behaviour

1. **Smaller, and the same.** Rules that exist twice, code for cases that cannot happen, tests that say the same thing again. In small commits, each with the lines it saves.
2. **Two features go.** The owner's decision of 2026-12-26:
   - **The old templates**: `templates` in `flexd.yaml`, their addresses over REST, simple API and MQTT. A file that still has them gets a message at start that says what to use instead, and flexd starts.
   - **What-if planning**: "Other times" on the page, `/choices`, `/what-if` and the tool for agents, with the extra solves behind them. Best and latest start, the choice of a program with
     `any`, `explain` with its simple comparison of costs, and asking without announcing (C4) stay as they are.
   The changelog names both under "Removed", with what to use instead. evcc, recognising programs from a meter and undo stay. Any other feature that costs more than it gives goes into a
   list with a recommendation; it is not removed without a yes.
3. Nothing new. No setting, no address, no state.

## Done when

- Lines before and after, for source, page, tests and guides. The source is clearly smaller; when it is not, the reason stands here.
- Coverage of the source is not lower than before, and the addresses, topics and files of 0.6.0 work unchanged, except for the two features above.
