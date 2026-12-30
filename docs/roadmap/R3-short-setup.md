# R3 — A short setup, and what flexd calls itself

- **Repo:** this one. Documentation, Compose, image, workflow and descriptions; nothing under `src/`.
- **Needs:** R2. **Gate:** post.

## Goal

A stranger sets up EMHASS with flexd in front on one straight path that fits a screen, and reads in the first lines what
flexd is: a planning proxy in front of EMHASS, through which evcc's car and the household machines get into one plan.

## Done when

- `docs/quickstart.md` is that path, followed by the three connections (automation, evcc, machines). Everything else is behind it.
- The path is walked in an empty folder with the published image; time and number of steps are in `## Outcome`.
- README, descriptions and the four drafts in `.tmp/` say "planning proxy in front of EMHASS", evcc first and no further than
  it was tried. Claims that are out of date since the first real house are corrected.
- Containers, image and workflow are tightened as far as flexd allows, and an existing installation takes the update.

## Outcome (2026-12-30)

- **The path**: four steps and four command blocks (get the files, write `.env` with a generated token, start, set up EMHASS), with
  Home Assistant two lines more in `.env`. The details, the demo, a separate EMHASS, update and removal are in `docs/install.md`.
- **Walked in an empty folder** with `ghcr.io/optimalnothing90/flexd:latest` (0.9.3), the blocks taken from the page by script, own
  ports: files 2 s, settings 1 s, start 6 s including the download of flexd's image (EMHASS's was on the machine already), EMHASS
  answers about 11 s after its start. Entering sensors and prices in EMHASS was not done: it takes a house.
- **The connections on that installation**: a call through `/emhass/action/naive-mpc-optim` with forecasts in it answered `200`; after
  a dishwasher was loaded the next plan had one more column and a start for it. The network block: `401` without flexd's token, `200`
  with it, and EMHASS's token alone at `/emhass/`. The evcc view and `/optimize/charge-schedule` answer to `evcc:<token>`; no evcc asked.
- **Found on the way:** the guide sent people to `http://localhost:5000/`, which answers `401` with a line about a Bearer header.
  A browser signs in at `/login`.
- **Introduction**: README, the root README, the image's and the package's description, the four drafts. Out of date and corrected:
  "No house has run it yet" (`one-address.md`), "Tried in simulation only" (`evcc.md`), the table of what was tried. It says what C3
  says: one house since 2026-12-30, the fallback tried once, no machine waiting in its live plan yet, no car steered.
- **Repository description**, not changed (the owner's setting). Suggested: "flexd, a planning proxy in front of EMHASS: evcc's car and
  household machines in one plan. Plus audits, RFCs and the board of an EMHASS contribution workspace."
- **Containers**: flexd runs with a read-only root, `/tmp` in memory, no capabilities and `no-new-privileges`; the broker with
  `no-new-privileges`. The demo got a volume for `/data`: without one it cannot write under a read-only root (`507`).
  `test_compose_smoke.sh` passes, planning, MQTT and demo included. A 0.9.3 installation took the new Compose file with its
  machine and need kept; the backup went back with the command in `install.md`, which now names `CHOWN` and `DAC_OVERRIDE`.
- **Image**: pip is removed after the installation. `constraints.txt` holds the versions, used by the image and by CI alike.
  **To move them on:** the one command at the top of the file, then push; CI says whether they work. Nothing does this by
  itself. Before a release is the natural moment; a `dependabot.yml` for this folder would open the pull request instead.
- **Workflow**: actions pinned to commits, the emulator image to a digest. `build` runs beside `tests`, and only `publish` may
  write packages; it runs no code of this repository. The images go from one job to the next as an artifact kept one day.
  Dry run (52720544850): 7 minutes where the runs before took 11, sign-in and upload skipped.
- **Files and image of one version**: step 1 of the quickstart takes the files from the newest tag `flexd-v*`, found with one
  line, so nothing is edited per release. Between a tag and its image the files are the newer ones.
