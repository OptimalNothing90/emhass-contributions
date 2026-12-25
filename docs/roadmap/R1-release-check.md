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

## Outcome

2026-12-25, branch `release/flexd-0.2.0`, tag `flexd-v0.2.0`.

**1. Newcomer, a person.** Empty folder, only the quickstart. The old bundle gave no start time without a Home Assistant,
because EMHASS had no prices, sun or load to read. Now there is a demo that needs nothing: one command, no setting,
a start time for the dishwasher 34 s later (images already there). The own house takes two values, `HASS_URL` and
`HASS_TOKEN`, and a time zone if it is not Berlin; that way was checked with a stand-in for Home Assistant.

**2. Newcomer, an agent.** A fresh agent with only the repository path and "set this up and plan my dishwasher" had a start
time after 65 s, with no setting and without reading source. What it stumbled over is fixed:

- The demo shared its project name with a real installation and read its `.env`. It stands alone now
  (`docker-compose.demo.yml`, project `flexd-demo`).
- The cost of "now" was computed for another moment than the start it was compared with.
- Several starts cost the same, and nothing said so. `explain` has `same_cost: {from, until}` and the page shows it.

**3. The whole program, `gpt-6.3-astra`.** 25 findings, 10 of them high. 21 fixed, 20 tests in `tests/test_r1_review.py`; 18
of the first 19 failed before. Among them: a setpoint that EMHASS's quiet mask or lowest power did not allow, a registry
that kept a change it could not write, short runs a meter never reported, one example file that switched on a broker that
was not there. Four stay as they are, on purpose:

- Going back to 0.1.0 and writing there loses machines and evcc cars ([changelog](../../prototypes/flexd/CHANGELOG.md)).
- A start counts as on time for a minute, also between two machines that must not run together
  ([devices](../../prototypes/flexd/docs/devices.md)).
- A report on a need that was replaced counts for the run the machine is in.
- `choices` computes "now" at the first step of the plan.

Then the same model reviewed the fixes, twice: 14 and 6 findings, all of them real, three of the last six caused by the
fixes before. `tests/test_r1_fixes.py` has the ones in the code; each test failed first. One is documented instead: beside
forced charging a step of a car can get less than its minimum power, and evcc then takes the minimum
([evcc](../../prototypes/flexd/docs/evcc.md)). Nobody but the author has read the changes after the third round, about 30
lines.

The worst was not in flexd but in its end-to-end test: it used the project name and the volumes of a real installation in
the same folder, and removed them at the end. It has its own now, and takes nothing from your `.env` or shell. The others:
a delay for a machine did not look at a pump that was running, a new quiet window did not end a setpoint that had been
given out, a failed write took back a change confirmed before it, a repeated meter reading hid a run, `NaN` got through as
a correction, and three commands in the guides were wrong for somebody with an EMHASS of their own.

`simplify` with four readers before that: one placement rule instead of two, one name instead of two, one write instead of
two, a rule that stood in two places removed.

**4. A day in fast motion**, `tests/e2e/check_day.py` against `v0.21.0`: car, heat pump, battery, eight machines, a restart,
an outage of EMHASS, a clock change. `DAY OK`: 9 of 9 runs in time, 96 cycles planned and 4 during the outage, 30.0 kWh in
the car, 0.7 s per cycle. With a limit of 12,000 W the house drew 12,094 W for one step, because sun and
load differ from the forecast on purpose. The day found that the last moment to start was missed by five seconds; it
now lasts a minute.

**5. Documents.** `README.md` is the entry: what it is, one command, and a link for each reader (quickstart, page, agents,
EMHASS and settings, developers). `tests/test_docs.py` checks every address, variable, piece of `flexd.yaml`, tool, topic
and link against the code.

**6. Version.** `src/flexd/__init__.py` has the only number; a test holds the changelog to it. 0.1.0 to 0.2.0 and back with
the real old code keeps the demands.

Checks:

- `python -m pytest -q`: `1338 passed, 1 skipped`. `tests/test_real_emhass.py` with EMHASS's own code: `9 passed`.
- `bash tests/e2e/test_compose_smoke.sh` against `v0.21.0`: `demo: start the dishwasher at ...`, `E2E OK`. It leaves no
  container and no volume.
- `python tests/e2e/check_day.py`: `DAY OK`.
- Source: +313/-84 lines, flexd has 10,000 now. No new setting. Eleven MCP tools take about 1,900 tokens.

Not checked: real machines, chargers and batteries; a real Home Assistant with a real tariff; solve times on a Raspberry
Pi; objectives other than `profit`; other MCP clients than those named in the guide; MQTT 5 expiry with a real client.
