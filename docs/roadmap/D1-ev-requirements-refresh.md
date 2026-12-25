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
