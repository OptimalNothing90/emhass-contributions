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
