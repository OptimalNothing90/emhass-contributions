# U1: publish routing keys in `runtime_params.json`

Branch `feat/ac-2c-publish-routing-schema` in the fork. Cards AC-2c, ISSUE-1231. Size M, mechanical.
Gate `post` (PR).

## Why

A client cannot learn from any machine-readable file which keys route the published entities. The
maintainer accepted option 2 of davidusb-geek/emhass#1231 on 2026-10-31: the 15 `custom_*_id` keys,
`publish_prefix` and `entity_save` become ordinary entries of `runtime_params.json`.

## Start here

- The issue body: key list, shapes, defaults, and the two details a schema has to carry. Its line
  numbers are from v0.18.6.
- `src/emhass/utils.py` (`default_passed_dict`, `_default_load_publish_ids`),
  `src/emhass/static/data/runtime_params.json`, `tests/test_runtime_params.py`.
- `audits/2026-05-29-runtime-schema-family.md` in this repo, bucket B.

## Steps

1. List the keys again from today's `default_passed_dict`. Multi-battery and multi-inverter publishing
   landed after the proposal, so the count may differ from 15; the PR states the new number.
2. Add the entries in the form the issue describes. Defaults, behaviour and existing keys stay as
   they are.
3. Add a test that fails when the code's defaults and the file disagree.
4. Update `docs/publish_data.md` and `docs/passing_data.md` where they list the keys.

## Done when

- The new test fails after removing one entry and passes with all of them.
- `pytest tests/test_runtime_params.py tests/test_openapi.py tests/test_schema_contract.py` and the
  full suite pass; the lint command from the upstream `AGENTS.md` is clean.
- `git diff upstream/master --stat` shows no change under `src/emhass/*.py`.
- The PR text is in `.tmp/U1-post.md`, links the issue, and has been shown to the owner.

## Outcome

2026-12-25, not started. Blizzeq opened davidusb-geek/emhass#1510 for the same issue on 2026-12-23.
Reopen only if that pull request is closed without a merge.
