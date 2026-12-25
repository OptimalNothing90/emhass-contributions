# A3: learn programs from a power meter

Branch `feat/flexd-learn-programs` in this repo. Needs A1. Size M.

## Why

Nobody knows the power curve of their "40 degrees, easy-care". A wrong profile puts the heating peaks in
the wrong place. A metering socket that stays on, or a meter in the circuit, sees each run.

## Start here

- `audits/2026-12-25-appliance-model.md`: a flat average chose the wrong start (0.18 instead of 0.11 EUR).
- `prototypes/flexd/src/flexd/config.py` (`TemplateDefinition`), `registry.py` (persistence).

## Steps

1. Input: power readings per machine over MQTT, REST and the simple API.
2. Detect start and end from the readings, with quiet phases inside a program. Report them to A1 as
   `running` and `done`, so that the plan knows about a machine without any interface that was started by hand.
3. Store the profile of each finished run. Offer a typical one per machine and program: the user can name
   the program; otherwise group runs by duration and energy.
4. Use the learned profile when a template has none. Never replace one that the user wrote.
5. Show what was learned through the API.

## Done when

- Tests with recorded or synthetic curves of three programs per machine: start and end within one minute
  at a reading every 10 s, and a stated tolerance for slower meters and for a gap of 5 minutes,
  energy within 5 %, a quiet phase of 10 minutes does not split a run, two similar programs stay apart or
  are reported as one.
- A restart keeps the learned profiles.
- With a learned profile, the audit's example picks the same start as with the written one.
- No private readings in the repository.

## Outcome

2026-12-25, branch `feat/flexd-learn-programs`. Guide:
[Let a power meter find the programs](../../prototypes/flexd/docs/devices.md#let-a-power-meter-find-the-programs).

- `python -m pytest -q`: `1178 passed, 1 skipped`, of them 76 in `tests/test_metering.py`.
- `bash tests/e2e/test_compose_smoke.sh` against EMHASS `v0.21.0`: `E2E OK`, run together with the page
  change that follows. It teaches the washer a program from recorded readings and finds it again after a restart.
- **Made-up curves of three programs for each of dishwasher, washing machine and dryer**, five noises each:

| Readings | Start and end | Energy |
|---|---|---|
| every 10 s | within 10 s | within 1 % |
| every minute | within a minute | within 3 % |
| every 5 minutes | within 5 minutes | within 350 Wh |
| every 10 s, 5 minutes missing | end within a minute | within 175 Wh |

- A quiet phase of 10 minutes does not split a run, 19 do not either, 21 do. Three programs per machine stay apart over two
  rounds; one that is 5 minutes and 5 % larger counts as the same.
- A restart keeps the learned programs, and one during a run or its quiet phase learns no half program.
- **The audit's example:** learned from readings every 10 s, the dishwasher gets the same start as with the
  written profile.
- No private readings: all curves are in the test file and made up.
- `simplify` with two readers: about 14 items taken. Source: 822 lines added, 23 removed.
- Review with `gpt-6.3-astra`, three passes with 15, 8 and 6 findings. All fixed, each with a test. The detector was rewritten
  twice for them and now keeps the readings of a run and decides from them again each time (0.04 ms per reading on a desktop computer). The worst: the end of a run
  was reported for whatever need was the newest, so it could end the next one; a program that took longer than expected was over for the
  plan while the machine still ran; a restart in a quiet phase, or a silent meter, taught flexd a wrong program; a dryer's
  turns against creases counted as hours of drying; standby above 10 W became an endless run.

Decisions:

- No setting. Thresholds are constants with their reasons in `metering.py`: on above 10 W, over after 20 minutes of rest, a
  stretch counts from three minutes or 10 Wh on, an hour that never goes above 25 W is standby.
- The typical profile is a run that has happened, not an average, because an average smears the heating peaks.
- A run without a name keeps one flexd made of its length and energy. It is offered and never used for another program by itself.
- MQTT topic `devices/<source>/<device>/power`, in the pattern of the other commands.
- MCP got one tool, `name_program`, which also forgets. It adds about 140 tokens; all tools together have about 1,890.

Known limit: a wool program whose drum turned for 5 seconds a minute, over 20 minutes without heat, was split in some of the tries.

Not checked: a real meter; machines with quiet phases longer than 20 minutes; more than one machine on one meter, which flexd cannot tell apart.
