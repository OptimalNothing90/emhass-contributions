# D1: EV requirements and RFC 0001 say what is true today

Branch `docs/ev-requirements-v0210` in this repo. Needs E1. Cards EPIC-EVCC, DISC-1150. Size S.

## Why

`docs/ev-requirements.md` is linked from upstream discussions and is the reference for U4 to U6. It
describes v0.18.6: much of its "phase 2, proposed" column has shipped since. RFC 0001 still treats
dry-run and the federated backend as open pull requests.

## Start here

- `audits/2026-12-22-ev-gap-v0210.md`, section 6: outdated lines for both files, with replacements;
  section 2: the new mapping table.
- `audits/2026-12-22-evcc-0321-delta.md`, sections 2a and 4.
- The outcome of E1.

## Steps

1. Update every line in the two tables of section 6. Section 2 becomes the mapping table.
2. evcc side: per-plan time zone is gone (R19), `vehicleSoc` clears on disconnect (R6, R7, R14),
   checked versions.
3. Add how evcc's optimizer request covers R3, R6, R7, R9 to R13, with a pointer to E2.
4. State which EV model E1 recommends and what it cannot express.
5. RFC 0001: dry-run and backend as shipped, the what-if question unblocked, the new pin. Leave the
   superseded appendix alone.

## Done when

- The matrix says per requirement what EMHASS can do, what flexd implements and what evcc executes. A found
  key name alone does not count; the payload it needs is named.

- `grep -n "0\.18\.6" docs/ev-requirements.md rfcs/0001-shared-plan-registry.md` lists only
  statements about history.
- Each line of the section 6 tables is either changed or has a reason in the commit message.
- Every EMHASS key named in the document exists in `upstream/src/emhass`: extract them and grep. This
  covers what the document presents as existing. Names marked "proposed" or "not built" are exempt, and
  so are evcc fields and flexd's own fields, which have other sources.

## Outcome

2026-12-25, branch `docs/ev-requirements-v0210`, on `main` as `96117ec`.

- Key grep: `44 EMHASS-style names, whole-word misses: ['nominal_power_w', 'soc_on_return',
  'soc_percent', 'soc_stale', 'soc_unknown']`. The first is flexd's own field, the others are marked
  "proposed" or "not built". Every camelCase evcc field in both documents was found in the source of
  evcc 0.321.1.
- `grep -n "0\.18\.6"`: one line, `docs/ev-requirements.md`, the date of LesIT1's installation.
- Matrix: one table with the EMHASS payload per requirement and whether it was solved, one with what evcc
  supplies and carries out and what flexd does today.
- Payloads and their meaning: `python audits/ev-model/claims.py` on EMHASS 0.21.0 ends with
  `16 of 16 statements hold`. The rest is covered by E1's `run.py`.
- Section 6 of the gap audit: every line is changed except RFC lines 20-22, the changelog entry of
  2026-10-17. It stays as history and now names the endpoint that shipped.

Found on the way:

- evcc publishes `chargedEnergy`, `sessionEnergy` and `chargeRemainingEnergy` in Wh. The document had said
  kWh, like evcc's own schema at the time.
- `def_current_power` below the minimum power makes the run infeasible, and a positive value wins over the
  window. Both matter for U4.
- A repeated plan goal per weekday is in evcc's request already (`applyPlanGoal`), so R9 is covered there.

E2's verdict (build it, with conditions) was added to RFC 0001 on the same day, under "evcc as a source
of EV demands".

Not run: the evcc statements of the requirements document were read in the source.
