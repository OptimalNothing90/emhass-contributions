# Q4: `devices.py`, easier to read

Branch `feat/easier-to-read` in this repo. Needs Q3. Card FLEXD-1. Size S. flexd 0.9.3.

## Why

[Q3](Q3-running-for-months.md) names `devices.py` as the part that nobody would like to own: 2,440 lines, nearly all of them one class. The owner wants code that is clean and simple. And two small points of its list.

## The work

1. Cut `devices.py` by what it answers, as for somebody who reads it for the first time. Pure moving and clearer names: no new behaviour, no new layers, no methods that only pass on.
2. The limit of a power group is checked without a machine in the plan, too.
3. A line on the page when the disk is full.

## Done when

- Old and new give the same answers for thousands of random houses, late chains included.
- The simulated day, and the stands of Home Assistant (with discovery) and Node-RED on the final state.
- When the cut is not sound, it stays on the branch.

## Outcome (2026-12-30)

| File | Answers | Lines |
|---|---|---:|
| `device_catalog.py` | Which machines are there, with which programs, and what is chosen for the next load? | 445 |
| `house_rules.py` | When may a load run: ready by when, quiet hours, who is at home? When its program does not fit, which other one does? | 333 |
| `devices.py` | What follows when somebody, or a meter, reports something? | 1,408 |
| `device_view.py` | How is it shown, and what is the household told? | 399 |

Each knows only those above it in the table, and the view knows all. The first two know nothing of other loads, so the registry asks the rules directly when a load gets its turn. `devices.py` stays the longest on purpose: whoever wants to know what
happens when somebody reports the first load as running while a second one waits opens one file. Astra was asked for the cut before it was made, and named the same four.

**Nothing works differently.** Of 146 functions 128 are the same syntax tree, names aside; the other 17 are the changes that were meant, such as one constant instead of two, and one is gone. Old and new give the same answers

- for 6,000 random states, 3,000 of them with late chains;
- for 2,000 random houses that live for some days through REST only: 28,676 requests, refusals and saved files included. Three deliberate faults were tried on 600 of these houses each: two were noticed, the third changes nothing in houses
  whose usual program comes first, and is covered by the syntax trees.

**The two small points.** The limit of a group is checked in every plan; what a solver leaves behind below 1 W does not count. The page says when the disk is full, until a file about as long as the one that failed has been written.

**Checked** on the final code: suite; compose run and the simulated day against EMHASS 0.21.0; the stands of Home Assistant (blueprints, and machines that appear by themselves) and Node-RED, all in German. 0.9.2 came in after the stands; it only
changes the page, and suite and compose run were done again. One round of review by Astra on the change, three of its four findings mended.

**Two tests that failed now and then** were the tests: they wanted a refresh to end later than the registration, and with Python 3.12 on Windows the clock stands still for up to 16 ms (110 of 400 fell into one moment; with 3.14, and on Linux, none).
A refresh in the same moment prolongs by nothing, and never shortens. They name their times now. The suite also ran at eight set clocks: early morning, before and after midnight on New Year's Eve, both clock changes, 29 February; and 240 random
houses lived over New Year.

**Known and left**: an answer about all machines reads the times once, but until when the plan holds for each machine; a plan that changes in between can show for a moment in one answer. As before.

An EMHASS that is configured wrongly is noticed with the first load only, because flexd asks for no plan before there is something to plan. A trial at the start would say it earlier. That is new behaviour, and a decision for a package of its own.
