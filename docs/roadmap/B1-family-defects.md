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
