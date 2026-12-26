# W1: the washing gets done, then flexd saves

Branch `feat/washing-gets-done` in this repo. Needs B1. Card FLEXD-1. Size L. First of three packages for flexd 0.4.0.

## Why

See `audits/2026-12-25-family-week.md`: a family that follows flexd runs 38 to 42 of 55 loads.

## The behaviour

- **Several loads per machine.** "One more load" puts it in a queue: name if wanted ("sports kit"), ready by when. Order can be changed; an
  urgent one goes first. A double press is still one need: the page offers "one more load" as its own button.
- **A machine that is needed again does not wait for a cheap hour.** The plan knows the queue and keeps the drum free for it.
- **Waiting must be worth it.** flexd suggests "now" unless waiting saves a real amount. One number for the house, with a default that suits
  a family; the page shows what waiting saves, and nothing below that is worth a change of habit.
- **Washing and drying by day** as the default: the program ends when somebody can take it out. The dishwasher may use the night.
- **Somebody has to unload.** Per household: times at which people are usually there and awake. A washer ends inside them, or at most a set
  time before. A dryer runs only then.

## Steps

1. The family week becomes a test in the repo: `tests/e2e/check_family.py`, from `.tmp/family/`, tidied, with a short version for CI and the
   full one by hand. No private data. Build it first and record 0.2.0 and 0.3.0 with it.
2. Queue, presence and the worth of waiting in the planner, with as few new settings as possible. Say in the outcome why each is needed.
3. Page, MCP ("three loads today, the sports kit first"), simple API.

## Done when

- **Family week, both seeds, following flexd:** at least 53 of 55 loads run; at least 95 % ready in time; no dryer while everybody sleeps or is
  out; no washing wet in the drum for more than an hour, unless nobody unloads; the saving against "at once" is named, whatever is left of it.
- Behaving like people: not worse than without flexd in loads run and ready in time.
- Suite, compose, `check_day.py`, browser tests, `simplify`, `gpt-6.3-astra`.

## Outcome (2026-12-26)

**The family week**, `tests/e2e/check_family.py`, seeds 1 and 2, against EMHASS `v0.21.0`:

| | 0.2.0, follows flexd | now, follows flexd | 0.2.0, like people | now, like people | the same people without flexd |
|---|---|---|---|---|---|
| Loads run, of 55 | 42, 38 | **55, 55** | 46, 49 | 55, 55 | 55, 55 |
| Ready in time, counted from loading, without those somebody stopped | 39, 32 | **54 of 54, 54 of 54** | 41, 38 | 51 of 52, 50 of 51 | 48 of 51, 49 of 51 |
| Hours from wish to start | 26, 37 | 5, 5 | 22, 22 | 2, 4 | 2, 4 |
| Dryers at night | 0, 0 | 0, 1 | 2, 0 | 3, 1 | 2, 4 |
| Presses a day | 15, 13 | 21, 21 | 11, 11 | 13, 12 | 0 |

The one dryer at night: EMHASS was away that evening, flexd had no time for it, and after two hours somebody started it by hand. flexd itself
never suggested a dryer at night, or before its washing was done; the week counts that. Washing wet for over an hour: 0 and 1, the one while the
router was down.

- **Saved** by following flexd against starting at once: 1.65 and 1.52 a week, made-up prices. 0.2.0 saved 2.78 and 2.59, on 13 and 17
  loads fewer.
- Counted more strictly, from the hour of the wish and not of the loading, 199 of 221 loads are in time over four seeds, against 211 of 222
  when everything starts at once. A load that waits behind another one gets the ready-by rule of its turn. That is the price of waiting for the sun.
- More presses than before, because there are more loads. That is W2.
- The measurements of 0.2.0 meet those of the audit to the load. 0.3.0 differs little from 0.2.0 here (40 and 38 loads run).

**The new settings, and why flexd cannot find them out:**

- `worth_waiting` (0.05): what a change of habit is worth to a family. Over four seeds and a week each, all loads ran and were in time with every
  value; the saving was 2.97 with 0, 1.95 with 0.05, 1.66 with 0.10 and 0.92 with 0.20. So the default is low: it drops suggestions worth a few
  cents and nothing else.
- `at_home` (empty): who is there when. Empty means 05:15 to 22:00 for the end of washing, so nobody has to set it.
- `attended` at a device: only to say otherwise than its type.

**How it works.** A load that waits is `queued` and is no part of the plan; its turn comes when the machine is free (`Registry._settled`). The
planner asks EMHASS for the best answer and then once more per machine whether starting as soon as possible costs more than
`worth_waiting` (`JointPlanner._prompt`): one more dry run for each machine that waits. Washing that can end before bedtime is not left for the
night. Ends that nobody would see are holes in the allowed starts, which EMHASS cannot be told; they are cut out like a wrong order.

Checked: suite 1697 passed, `E2E OK`, `DAY OK`, real EMHASS 9 passed, `flexd-stand-ha OK`, `flexd-stand-node-red OK`, browser tests in the
suite. The short week (two days, `tests/test_family_week.py`) runs in CI with the small solver.

`simplify` first (four reviewers: two real defects, seven simplifications), then `gpt-6.3-astra` in three rounds: 16, 10 and 4 findings, all reproduced and
fixed. The fixes of the third round have tests and were not reviewed again. Source +954/-206: larger than "keep it small" would like; the queue
with its chains is most of it.

Left as it is: when a run is replaced through its power meter, the registry is written twice. A power cut between the two leaves the old run
under way until its time is up (also in 0.3.0). Without an answer from EMHASS a machine gets no time, and the household decides.

Not checked: real machines, a Raspberry Pi with the additional dry runs, a week in a real family. The week is a model: its people take
washing out within the hour when flexd names the next load, and correct flexd when it names one that is long done.
