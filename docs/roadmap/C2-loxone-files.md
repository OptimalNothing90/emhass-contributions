# C2: a machine created in flexd is quick to have in Loxone

Branch `feat/loxone-files` in this repo. Needs C1 and C4. Card FLEXD-1. Size S. flexd 0.5.0.

## Why

Loxone can do everything with a machine that Home Assistant can, over plain addresses (`docs/clients/loxone.md`), but each address is typed by hand: about ten per machine. Loxone
Config imports templates for virtual inputs and outputs as XML files. flexd knows every machine and its programs, so it can write them.

## The behaviour

1. **One file to read, one to press, per machine**, from flexd's page and over REST. Import, drag on the page, done. Titles are the machine's name, in the
   language of `language`.
2. **The same recommendation as in C1**: a value that is 1 from the best to the latest start while a need waits, else 0. It is 0 for an unknown machine and for a plan
   that is not usable, and a value for how long it holds, so that Loxone goes back to its own logic when flexd is silent.
3. **The program as a number**, because a Loxone radio button gives numbers. The number of a program must not change when another one is added.
4. **Started at the machine**: the guide shows a meter in the circuit, both as power (`/power`) and as a plain "runs" signal.
5. No token in a file unless the person asks for it, and then the page says that the file contains it.
6. The guide starts with the files. The addresses by hand come after.

## Start here

- `src/flexd/transports/simple_api.py`, `docs/clients/loxone.md`, `tests/test_clients.py`.
- The format from Loxone's own documentation or from a file that Loxone Config has exported. Name the source. If neither can be had, stop and say so.

## Done when

- Tests: the files are valid XML with names like `Müller & Sohn "Eco" <1>`; every address in them answers as described.
- The rules of "Keep it small".
- Listed as not checked: the import into a real Loxone Config, which only the owner can do.

## Outcome (2026-12-26)

- **Two files per machine**, on the page under *Machines* and at `GET /api/v1/devices/<id>/loxone/read.xml` and `press.xml`: values and buttons, titles in the language of `language`.
- **The format** is that of templates which Loxone Config itself has exported. Source: Loxone's public library, read in the copy at
  [eisber/lox-cli](https://github.com/eisber/lox-cli/tree/main/docs/library/plugins) (`voltoplus-control`, `fronius-symo-gen24`, `sensibo-sky`, `bluesound`, `ulanzi`, `tedee-smartlock`). Only elements
  and attributes that occur there are used, and a test holds flexd to that. Loxone's own pages do not answer automated requests, so nothing here rests on them.
- **One address with all values**: `/simple/devices/<id>/values`. A virtual HTTP input asks one address and looks for its values in the answer; the old guide had it the other way round and is corrected.
- **Start now** and for how many seconds it holds, `0` for a machine flexd does not know and for a plan that is too old.
- **Programs are numbers** that stay: `program_numbers.json`. When that file is broken, the new numbers begin far above the old ones, so that an old one never means another program.
- **Started at the machine**: the power of a meter in kW, or a signal with "it runs" and "finished". "Finished" ends only a run that somebody has seen.
- **The token** goes into a file only when the box is ticked, and it is the one the request came with, never one flexd gives away.

**Checked**: every address in both files, pressed in a test from loading to finished; names like `Müller & Sohn "Eco" <1>`; suite; compose run against EMHASS 0.21.0. 390 lines in `src/`.

**Not checked: the import into a real Loxone Config.** Only the owner can do that. To look at first: whether Config takes both files, whether `DefVal="-1"` is accepted (the exports only have `0`), whether
the Miniserver signs in with `http://flexd:<token>@...`, and whether a value goes back or stays when flexd does not answer.

**Known and left**: a machine with a program that is really called `any`, added later, takes over the number of "any program".

## In a real Loxone Config (2026-12-27)

The owner imported the files into Loxone Config 17.2.8, and his Miniserver asks flexd every 30 seconds. **The folder `VirtualIn` was missing** in `Documents/Loxone/Loxone Config/Templates`; it was made
by hand before the import, because Loxone Config is said to refuse the file for inputs without it (Loxforum, 2021). With the files in `VirtualIn` and `VirtualOut` they are under the predefined devices.
Not checked yet: a button pressed in the Loxone app. While nothing is announced the values are `-1` and `0`, which he took for "no values": the guide should say so.
