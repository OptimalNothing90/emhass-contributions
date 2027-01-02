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
| [S1](S1-skills-v0210.md) | Public skills match v0.21.0 | this | none | none | done (2026-12-25, `2c7a276`) |
| [D1](D1-ev-requirements-refresh.md) | EV requirements and RFC 0001 say what is true today | this | E1 | none | done (2026-12-25, `96117ec`) |
| [F4](F4-flexd-static-loads.md) | flexd shares EMHASS with loads it does not manage | this | E2 | none | done (2026-12-25, `f8ef240`) |
| [F6](F6-flexd-plan-trust.md) | flexd uses only the plan it asked for | this | F4 | none | done (2026-12-25, `9112e22`) |
| [A1](A1-appliance-registry.md) | One registry for every need in the house | this | F4, F6 | none | done (2026-12-25, `45e9ca5`) |
| [A4](A4-joint-start-times.md) | All needs planned together, a time for each | this | A1 | none | done (2026-12-25, `6f56576`) |
| [Q1](Q1-one-small-flexd.md) | flexd gets smaller and says everything once | this | A4 | none | done (2026-12-25, `f10da25`) |
| [M1](M1-mcp-server.md) | Agents use flexd through MCP | this | Q1 | none | done (2026-12-25, `8bf4ae8`) |
| [M2](M2-admin-page.md) | A page to run flexd by hand | this | M1 | none | done (2026-12-25, `5bde3d6`) |
| [F5](F5-flexd-exposure.md) | flexd is safe to open to the home network | this | E2 | none | done (2026-12-25, `82b2e10`) |
| [F2](F2-flexd-standing-demands.md) | Standing demands reach their full hours | this | F1 | post | done (code 2026-12-25, `736b166`; reply posted 2026-12-29) |
| [A2](A2-appliance-clients.md) | From a suggested time to a running machine | this | A4 | owner | gate (code on main 2026-12-25, `914fe58`; the owner starts one real program or declines) |
| [A5](A5-chains-and-exclusive.md) | Washer before dryer, and one at a time | this | A4 | none | done (2026-12-25, `91ae9fb`) |
| [A3](A3-learn-programs.md) | Learn programs from a power meter | this | A1 | none | done (2026-12-25, `df85a86`) |
| [F3](F3-flexd-dry-run.md) | flexd answers what-if questions through dry-run | this | A4 | none | done (2026-12-25, `f49643d`) |
| [E2](E2-evcc-optimizer-backend.md) | flexd answers evcc's optimizer calls (spike) | this | F1, E1 | owner | done (2026-12-25, verdict: build it, [audit](../../audits/2026-12-22-evcc-optimizer-backend.md)) |
| [E4](E4-evcc-backend-ready.md) | The evcc backend is ready for a real car | this | F5, F6, A1 | owner | gate (code on main 2026-12-25, `13208f0`; the owner has [the guide](../../prototypes/flexd/docs/evcc.md) and decides) |
| [U1](U1-publish-routing-schema.md) | Publish routing keys in `runtime_params.json` | fork | none | post | parked (superseded by davidusb-geek/emhass#1510) |
| [U2](U2-openapi-action-bodies.md) | `/action/*` bodies in `openapi.json` | fork | none | post | parked (superseded by davidusb-geek/emhass#1511) |
| [U3](U3-llms-full.md) | `llms-full.txt` carries the machine-readable contracts | fork | davidusb-geek/emhass#1510 merged | post | blocked |
| [U4](U4-cookbook-ev-models.md) | evcc cookbook shows the v0.21 EV options | fork | E1 | post | ready |
| [U5](U5-house-battery-not-into-ev.md) | House battery does not feed the car | fork | E1 | post | ready |
| [U6](U6-battery-minimum-charge-power.md) | Minimum charge power for a battery | fork | E1 | post | ready |
| [R1](R1-release-check.md) | flexd 0.2.0, checked as a whole | this | A5, A2, A3, F3, E4, M2 | none | done (2026-12-25, `52803c3`) |
| [M3](M3-whole-house-view.md) | The whole house on one page, cars first | this | M2, E4 | none | done (2026-12-25, `10e128f`) |
| [A6](A6-choose-program.md) | flexd suggests the program as well as the time | this | R1 | none | done (2026-12-25, `a0db622`) |
| [A7](A7-watch-only.md) | A machine nobody can control is recognised, with the time it still runs | this | A3, M3 | none | done (2026-12-26, `04a6e6e`) |
| [B1](B1-family-defects.md) | What a family week broke (into 0.3.0) | this | A6, M3, A7 | none | done (2026-12-26, `50ccb4b` and `102c5c4`) |
| [W1](W1-washing-gets-done.md) | The washing gets done, then flexd saves | this | B1 | none | done (2026-12-26, `3d0e883`) |
| [W2](W2-fewer-presses.md) | flexd asks for less and says only what matters | this | W1 | none | done (2026-12-26, `9b70251`) |
| [W3](W3-family-view.md) | A page for everybody in the house (0.4.0) | this | W2 | none | done (2026-12-26, `c1e599b`) |
| [W4](W4-german-messages.md) | Messages in the household's language (0.4.1) | this | W3 | none | done (2026-12-26, `270431e`) |
| [C1](C1-home-assistant-by-itself.md) | A machine created in flexd is there in Home Assistant (0.5.0) | this | W4 | none | done (2026-12-26, `b9611a5`) |
| [C4](C4-two-calls-for-anything.md) | Two calls for any automation: ask, report a start (0.5.0) | this | C1 | none | done (2026-12-26, `5b6a39e`) |
| [C2](C2-loxone-files.md) | A machine created in flexd is quick to have in Loxone (0.5.0) | this | C4 | owner | done (2026-12-27, `5016a0e`; imported into Loxone Config 17.2, the Miniserver reads) |
| [B2](B2-page-says-what-it-knows.md) | The page says what flexd knows (0.5.1) | this | C2 | none | done (2026-12-26, `c5ecef2`) |
| [C3](C3-one-plan-one-address.md) | One plan for the whole house, by changing one address (0.6.0) | this | B2 | owner | done (2026-12-30; code `d3b3c8b`, the first real house runs behind it) |
| [Q2](Q2-less-to-maintain.md) | Less to maintain (0.7.0) | this | C3 | none | done (2026-12-26, `2f3c137`) |
| [B3](B3-late-is-better-than-tomorrow.md) | Late is better than tomorrow, and the weekend sleeps longer (0.8.1) | this | Q2 | none | done (2026-12-30, `6ae433e`) |
| [E5](E5-evcc-only-watches.md) | evcc only watches, and flexd answers (0.8.1) | this | E4 | none | done (2026-12-30, `6ae433e`) |
| [W5](W5-the-look-of-the-page.md) | The look of the page (0.9.0) | this | Q2 | none | done (2026-12-30, 21fcd9b) |
| [R2](R2-ready-to-publish.md) | Ready to publish: image, front door, texts | this | Q2 | post | gate (code on main 2026-12-30, `32d071b`; the owner publishes, [steps](R2-ready-to-publish.md#for-the-owner-how-to-publish)) |
| [Q3](Q3-running-for-months.md) | Running for months (0.9.1) | this | B3, E5 | none | done (2026-12-30, `393d3dd`) |
| [Q4](Q4-easier-to-read.md) | `devices.py`, easier to read (0.9.3) | this | Q3 | none | done (2026-12-30, `b3c7312`) |
| [R3](R3-short-setup.md) | A short setup, and flexd as a planning proxy | this | R2 | post | done (2026-12-30, `31b51c0`; the posts are drafts) |
| [S2](S2-limits-at-the-doors.md) | Limits at the doors (0.10.0) | this | Q4 | none | done (2026-12-30, `c0e918b`) |
| [R4](R4-what-the-first-reader-found.md) | What the first reader from outside found (0.10.1) | this | S2 | post | done (2027-01-02, `e2fd1d5`; [answered](https://github.com/OptimalNothing90/emhass-contributions/issues/1#issuecomment-8294108210)) |
| [C5](C5-house-values-one-by-one.md) | What the plan says for the house now, value by value, for Loxone too | this | S2 | owner | done (2027-01-02, `23eadec`; imported into Loxone Config 17.2, the Miniserver reads) |
| [E3](E3-evcc-planner-tariff.md) | Hand the plan to evcc as a planner tariff | this | E2 said no | owner | parked (E2 said yes) |

C1 to C3 follow one aim, set by the owner on 2026-12-26: flexd receives and recommends, it is easy to use from Home Assistant and Loxone, and in the end one plan covers the whole house.

F4, F6 and F5 are conditions for E2 on real hardware. Packages F and A change the same flexd files: one of them at a time. S1, D1 and the fork packages can
run beside them.

## Protocol

1. **Pick.** Take the ID the user named. Otherwise take the first `ready` row, and check that
   every package it needs is `done`.
2. **Claim.** Set the row to `active` with date and branch, commit that line to `main` and push.
   Another session reading the queue then skips it.
3. **Re-check the ground.** Read the package file and open each pointer under "Start here". Line
   numbers are from `v0.21.0`; when the pin has moved, find the symbol again. When a finding no
   longer holds, record that in the package file and stop there if it removes the reason for the
   package. For a fork package, first search upstream for an open pull request on the same issue.
4. **Work.** One branch, named in the package. Test first where code changes.
5. **Prove.** Run every command under "Done when" and paste the decisive output line into the
   package file under `## Outcome`. A check that could not run is listed there as not run, and
   the package stays `active`.
6. **Close.** Merge (this repo) or hand over to the gate (fork). Set the row to `done` with the PR
   or commit, set followers whose needs are met to `ready`, and update the board card with a
   dated script in `board/` (`board/README.md`).

### Keep it small

These hold for every package that changes flexd. Report on them in `## Outcome`.

- **Reuse first.** Search for a function that does it before writing one. A second copy of a rule is a defect.
- **One action, many doors.** Logic lives in one place; REST, simple API, MQTT, MCP and the page only translate.
- **A default for everything.** A new setting needs a default that suits a normal house, and a reason why flexd cannot
  find the value out by itself. No reason, no setting.
- **Simplify before review.** Run the `simplify` skill on the diff, then the suite again. Give the lines of source
  added and removed.
- **Comments say why**, not which review found it.
- **Review** the diff with Codex `gpt-6.3-astra` before the merge, and check each finding yourself.
  Two rounds at most; a third only when the second finds something severe: lost data, a false "done", a dryer at
  night, a car that misses its goal, a crash. Everything else goes as a list into `## Outcome` and to a later package.
- **Both readers.** What a person can do on the page, an agent can do through MCP, and the other way round.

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
- **Next: EMHASS as evcc's optimizer backend** (Topology B). E2 showed it in simulation on 2026-12-25: evcc
  sends the vehicle state already normalised, executes EMHASS's plan itself and falls back to its own planner
  when flexd is gone. The adapter is in flexd, off by default. Its conditions for real hardware are in the
  Outcome of [E2](E2-evcc-optimizer-backend.md). Until then Topology A is the documented way.
- **The rule that stays: one controller for the house battery.** evcc's level `full` also covers
  the battery. evcc skips a battery whose meter has no control capability, so a read-only battery
  meter in evcc is the precondition for this on real hardware.
- **EMHASS core gets no coupling code** (upstream issue #789). Adapters live in flexd.

- **Appliances:** flexd is the registry. Any number of machines announce a need with a hard finish time, all
  are planned together, each gets a start time back, and the household starts it. flexd controls nothing here
  and nobody cuts the power. Evidence:
  [`audits/2026-12-25-appliance-model.md`](../../audits/2026-12-25-appliance-model.md).

Evidence: [`audits/2026-12-22-evcc-0321-delta.md`](../../audits/2026-12-22-evcc-0321-delta.md)
(evcc side), [`audits/2026-12-22-ev-gap-v0210.md`](../../audits/2026-12-22-ev-gap-v0210.md)
(EMHASS side), [`audits/2026-12-22-flexd-compat-v0210.md`](../../audits/2026-12-22-flexd-compat-v0210.md)
(flexd and skills).

## Later, no package yet

- Soft departure target per battery with a reported shortfall (EV requirements R3, R16). Wait for
  U5 and U6: they show how the maintainer wants per-battery constraints to look.
- Energy used while the car is away (R5) and grid eligibility per battery (R21).
- Expected appliance runs: machines return every few days, so their habit belongs in the load forecast and
  has to leave it once a run is armed. Needs A3's history of runs.
- flexd's permanent home (community organisation or upstream `examples/`). Needs a working E2 or a
  second user in production.
- Board ideas without a sponsor: AG-8, AG-9, AM-4, CE-7, REL-1.

## Watch

| Signal | Then |
|---|---|
| evcc release that contains evcc-io/evcc#37274 | E2 becomes usable for people without a sponsor token; say so in its documentation |
| davidusb-geek/emhass#1496 (battery power counted at the terminals) gets a fix | Run `audits/ev-model/run.py` again before U4 and U6 rely on its numbers |
| davidusb-geek/emhass#1493 (EMHASS runs its own optimisations) ships | It is a second caller next to flexd; settle who solves |
| davidusb-geek/emhass#1504 (delay cost for deferrable loads) ships | Use it so that a machine is not postponed for a fraction of a cent |
| `evcc-io/optimizer` changes its `openapi.yaml` | Refresh the contract fixture of E2; per-battery efficiencies arrived this way |
| evcc adds a level "loadpoints only" | Drop the read-only meter precondition in E2 |
| New EMHASS release | Read the release notes for `EMHASS_SCHEMA_VERSION`, the API token and new per-load or per-battery runtime lists; those three broke flexd last time |
