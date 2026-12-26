# B1: what a family week broke

Branch `fix/family-defects` in this repo. Needs A6, M3, A7. Card FLEXD-1. Size M. **Goes into flexd 0.3.0, before the tag.**

## Start here

`audits/2026-12-25-family-week.md`, table "Defects". The owner's checkout has the reproductions in `.tmp/family/` (`repro.py`,
`repro2.py`, `repro3.py`) and the reviewer's text in `.tmp/2026-12-25-astra-familie.md`.

## Steps

One failing test each, then the fix:

1. **"Done" only when it is known.** A reported or measured end: done. A reported start and a computed end: "probably done". A taken time
   without any report: "start not confirmed, please look". Page, MCP, simple API and the message files say the same.
2. **A dryer keeps its quiet night** unless somebody removes it on purpose. Setting other rules does not touch it, and removing it asks and
   names the reason. A type's safety default is stated as such in `GET /devices`.
3. **One odd run changes nothing.** A course of power replaces a program only when it is a whole run and like the program, or when a person
   says so. A much shorter or longer run is a new, nameless program. "Not today" or an abort during a run is never learned. Repair programs
   that 0.2.0 has already spoiled, or say so.
4. **Two loads are two runs.** A new announcement or a clear new heating phase after rest ends the run before.
5. **Idle draw is learned** per machine instead of a fixed limit.
6. **Old is old.** Without connection to flexd the page greys out suggestions and buttons, shows when they were made, and says that the
   machines can be used as always.
7. **Announcing again** with other values changes the open need, or says plainly that nothing was changed; bad values are refused in every case.
8. **Editing by two people:** a change is refused when the machine was changed since it was loaded.
9. **Chains:** a washer with a waiting dryer is placed so that both fit, when both fit.
10. **A car without a plan** appears among the problems of the house.
11. The guides show a dryer in the daytime.

## Done when

- Every line has a test that failed before. Suite, compose, `check_day.py` and browser tests pass.
- `simplify` and the review with `gpt-6.3-astra` as in "Keep it small".

## Outcome, first part (2026-12-26): 1 (states), 2, 7, 8, 9, 10

Open: 3, 4, 5 (built on A7), 6, 11 and what the page says about the new states.

- **States** (1): `probably-done` when it was started and its time is up, `unconfirmed` when a time was taken and nobody said more. The
  registry keeps `done`, because for the plan the machine is free either way; only what clients see is new. Both can be settled
  afterwards with `done` or `cancel`. `running` once more means that it takes longer.
- **Quiet night** (2): every time a type brings is inherited on its own. `GET /devices` has `safety` with the reason; the page asks, an agent
  gets a warning.
- **Announcing again** (7): the answer has `announced`: `new`, `changed`, `unchanged`, and with `wait_s` `changed-since`, when somebody
  else wanted it differently meanwhile. The Home Connect files start the program that counts then.
- **Two editors** (8): a device has a `version`; `If-Match` over REST, `version` for agents, 412 for the second one.
- **Chains** (9): the washer was right for its own rule; the dryer got a rule that left it no hour. It now gets the rule for the hour it
  is loaded, unless somebody has said a time. The order of announcements does not matter.
- **Cars** (10): the problem code `car`, gone when evcc asks no more.

Checked: `tests/test_family_defects.py`, each case failed before; suite 1557 passed, `E2E OK`, `DAY OK`, real EMHASS 9 passed. `simplify` first,
then two rounds of `gpt-6.3-astra`: 17 findings and 7. Eight of the first belong to the open points and are with them; all others were
reproduced and fixed. Source +335/-90. Not checked: the changed Home Connect files against their stands since the last change, and real machines.

## Outcome, second part (2026-12-26): 3, 4, 5 (power meter), 6, 11 and what the page says

- **One odd run changes nothing** (3): a finished run gets the name of the announced program only when it can have been that one (0.8 to 1.35
  times as long, half to twice the energy, and like its course when that is known) and is not nearer to another. One that was called off
  is not learned. Names that 0.2.0 gave wrongly are taken away once, at the first start; the page asks again. `learned.json` can still
  be read by 0.2.0.
- **Two loads are two runs** (4): an announcement after five minutes of rest ends the run before, and one that is refused ends nothing.
  Without a word a new heating phase after five minutes begins the next run, when the one before was a whole known program and no
  longer one can still be under way.
- **Idle draw is learned** (5) for each machine, up to 100 W, and kept in `meters.json`.
- **Old is old** (6): without connection the page is a picture of its last moment, grey, with its time, no button works, and it says that the
  machines can be used as always. No request waits for ever.
- **Guides** (11): the dryer in the examples starts at 13:15.
- **The page and the new states** (1): "It was to start 08:00, and nobody has said that it did. Please have a look at it", with "It is finished" and
  "It did not run".

Checked: `tests/test_meter_defects.py` (47 cases) and nine new browser cases; suite 1613 passed, `E2E OK`, `DAY OK`, both client stands, which
now ran with the changed Home Connect files, too. `simplify`, then two rounds of `gpt-6.3-astra`: 12 findings, all fixed, and 8, of
which 5 were fixed. Source +372/-77. `DAY OK` and Home Assistant are from before the last five fixes, which concern meters and the page.

Left as they are:

- For a moment the run before and the next load are both in the registry. When flexd is stopped in just that moment, the first one ends
  by the clock.
- A lamp that draws as much as a pump of the same machine cannot be told from it: with a known idle draw of 61 W, 20 minutes of a
  program at about 60 W look like its end.
- A run that is called off within its first minutes, before the meter knows that it is one, and goes on all the same, counts as a new
  run that somebody started by hand.
- The fixes of the second round were not reviewed again. All curves are made up; no real meter was there.
