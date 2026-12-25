# Roadmap

Work packages for EMHASS, flexd and the evcc coupling, written so that one agent session can
take one package from start to finish. Set up 2026-12-22 against EMHASS `v0.21.0` and evcc
`0.321.1`.

This file holds the order, the state and the protocol. Everything a package needs beyond that
is in its own file. The project board stays the public view for the maintainer; a package names
its card. Work on the author's own home installation is planned privately and is not listed here.

## Queue

Top to bottom is the order. State is one of `ready`, `blocked`, `active`, `gate` (waits for a
person), `parked`, `done`.

| ID | Package | Repo | Needs | Gate | State |
|---|---|---|---|---|---|
| [F1](F1-flexd-emhass-v0210.md) | flexd works against EMHASS v0.21.0 | this | Docker for the E2E | none | done (2026-12-22, `232cbb0`) |
| [E1](E1-ev-model-choice.md) | Measure both EV models and choose one | this | none | none | done (2026-12-22, [audit](../../audits/2026-12-22-ev-model-choice.md)) |
| [S1](S1-skills-v0210.md) | Public skills match v0.21.0 | this | none | none | active (2026-12-25, `fix/skills-emhass-v0210`) |
| [D1](D1-ev-requirements-refresh.md) | EV requirements and RFC 0001 say what is true today | this | E1 | none | ready |
| [F2](F2-flexd-standing-demands.md) | Standing demands reach their full hours | this | F1 | post | ready |
| [E2](E2-evcc-optimizer-backend.md) | flexd answers evcc's optimizer calls (spike) | this | F1, E1 | owner | active (2026-12-22, `spike/evcc-optimizer-backend`) |
| [U1](U1-publish-routing-schema.md) | Publish routing keys in `runtime_params.json` | fork | none | post | ready |
| [U2](U2-openapi-action-bodies.md) | `/action/*` bodies in `openapi.json` | fork | U1 merged | post | blocked |
| [U3](U3-llms-full.md) | `llms-full.txt` carries the machine-readable contracts | fork | U1 merged | post | blocked |
| [U4](U4-cookbook-ev-models.md) | evcc cookbook shows the v0.21 EV options | fork | E1 | post | ready |
| [U5](U5-house-battery-not-into-ev.md) | House battery does not feed the car | fork | E1 | post | ready |
| [U6](U6-battery-minimum-charge-power.md) | Minimum charge power for a battery | fork | E1 | post | ready |
| [F3](F3-flexd-dry-run.md) | flexd answers what-if questions through dry-run | this | F1 | none | ready |
| [E3](E3-evcc-planner-tariff.md) | Hand the plan to evcc as a planner tariff | this | E2 said no | owner | parked |

F1, E1, S1 and U1 share no files and can run at the same time.

## Protocol

1. **Pick.** Take the ID the user named. Otherwise take the first `ready` row, and check that
   every package it needs is `done`.
2. **Claim.** Set the row to `active` with date and branch, commit that line to `main` and push.
   Another session reading the queue then skips it.
3. **Re-check the ground.** Read the package file and open each pointer under "Start here". Line
   numbers are from `v0.21.0`; when the pin has moved, find the symbol again. When a finding no
   longer holds, record that in the package file and stop there if it removes the reason for the
   package.
4. **Work.** One branch, named in the package. Test first where code changes.
5. **Prove.** Run every command under "Done when" and paste the decisive output line into the
   package file under `## Outcome`. A check that could not run is listed there as not run, and
   the package stays `active`.
6. **Close.** Merge (this repo) or hand over to the gate (fork). Set the row to `done` with the PR
   or commit, set followers whose needs are met to `ready`, and update the board card with a
   dated script in `board/` (`board/README.md`).

### Gates

- `post`: anything the public reads under the account's name (issue, comment, PR in someone
  else's repository). Write the full text to `.tmp/<ID>-post.md`, show it, and wait for the
  owner's yes. Set the row to `gate` meanwhile.
- `owner`: a step on real hardware or a choice only the owner can make. State the question and
  the recommendation in the package file, then set the row to `gate`.

### Fork packages

- Open the session in the fork checkout, the sibling directory `../emhass`. Read the package from
  `../emhass-contributions/docs/roadmap/`. Queue and board updates are made in this repo.
- Branch from `upstream/master`. Follow the upstream `AGENTS.md`; its text wins over this file.
- The route is settled by the package, so `emhass-cross-repo-flow` starts at its plan phase.
- `uvx` may be missing on the machine; `python -m ruff` is the same check.
- One open PR of ours upstream at a time. A finished branch waits as `gate` until the previous PR
  is merged or closed.

### Adding a package

Copy the headings of an existing file. A package earns a row when it ends in something of its own
(a PR, a decision, a published document) and its "Done when" can be checked by running or reading
something.

## Where evcc and EMHASS stand

Decision of 2026-12-22, replacing section 3 and 4 of
[`docs/plans/2026-07-05-evcc-emhass-integration-plan.md`](../plans/2026-07-05-evcc-emhass-integration-plan.md):

- **Working today: EMHASS plans, evcc executes** (Topology A). The Node-RED recipe is upstream
  (`docs/cookbook/ev_evcc_nodered_mqtt.md`). The glue has to rebuild the vehicle side itself:
  window, target, minimum current, phases, stale SoC.
- **Reopened: EMHASS as evcc's optimizer backend** (Topology B). Both conditions that the July
  plan set for this have been met. evcc's optimizer steers loadpoints since 0.318.0, and the
  sponsor check for self-hosted backends is gone on evcc master. evcc sends the vehicle state
  already normalised and executes the answer itself, which removes most of that glue. E2 tests it.
- **The rule that stays: one controller for the house battery.** evcc's level `full` also covers
  the battery. evcc skips a battery whose meter has no control capability, so a read-only battery
  meter in evcc is the precondition for E2 on real hardware.
- **EMHASS core gets no coupling code** (upstream issue #789). Adapters live in flexd.

Evidence: [`audits/2026-12-22-evcc-0321-delta.md`](../../audits/2026-12-22-evcc-0321-delta.md)
(evcc side), [`audits/2026-12-22-ev-gap-v0210.md`](../../audits/2026-12-22-ev-gap-v0210.md)
(EMHASS side), [`audits/2026-12-22-flexd-compat-v0210.md`](../../audits/2026-12-22-flexd-compat-v0210.md)
(flexd and skills).

## Later, no package yet

- Soft departure target per battery with a reported shortfall (EV requirements R3, R16). Wait for
  U5 and U6: they show how the maintainer wants per-battery constraints to look.
- Energy used while the car is away (R5) and grid eligibility per battery (R21).
- flexd's permanent home (community organisation or upstream `examples/`). Needs a working E2 or a
  second user in production.
- Board ideas without a sponsor: AG-8, AG-9, AM-4, CE-7, REL-1.

## Watch

| Signal | Then |
|---|---|
| evcc release that contains evcc-io/evcc#37274 | E2 becomes usable for people without a sponsor token; say so in its documentation |
| evcc adds a level "loadpoints only" | Drop the read-only meter precondition in E2 |
| New EMHASS release | Read the release notes for `EMHASS_SCHEMA_VERSION`, the API token and new per-load or per-battery runtime lists; those three broke flexd last time |
