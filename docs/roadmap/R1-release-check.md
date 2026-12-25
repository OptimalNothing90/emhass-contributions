# R1: flexd 0.2.0, checked as a whole

Branch `release/flexd-0.2.0` in this repo. Needs A5, A2, A3, F3, E4, M2 (code done; gates may be open). Size M.

## Steps

1. A newcomer test for people: follow the quickstart word by word on an empty folder with Docker. Count the steps and
   the settings that had to be written. Target: running with one device in under ten minutes and at most three
   settings.
2. A newcomer test for agents: a fresh agent gets the repository address and "set this up and plan my dishwasher".
3. One review of the whole of flexd with `gpt-6.3-astra`: correctness, security, dead code, things said twice.
   Check each finding, fix what holds.
4. A day in fast motion against EMHASS `v0.21.0`: car, heat pump, battery, eight machines, one restart, one outage of
   EMHASS, one clock change.
5. Docs: one entry page, one page per kind of reader (household, administrator, agent, developer). Remove what is
   covered elsewhere.
6. Version, changelog, tag. How to update from the version before.

## Done when

- The results of steps 1 to 4 are in `## Outcome`, with what was changed because of them.
- No document in `prototypes/flexd` contradicts the code: every address, setting and tool named in the docs exists
  (test).
- CI is green on the tagged commit.
