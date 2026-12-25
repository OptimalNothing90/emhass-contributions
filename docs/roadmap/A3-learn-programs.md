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
