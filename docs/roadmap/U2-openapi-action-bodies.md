# U2: `/action/*` bodies in `openapi.json`

Branch `feat/am-1b-openapi-runtime-params` in the fork. Needs U1 merged, so that the component
contains the routing keys from the start. Cards AM-1b, ISSUE-1232. Size M. Gate `post` (PR).

## Why

The richest contract of the API is an open object in its specification: a generated client or an LLM
tool definition sees no runtime key at all. The maintainer accepted option 1 of
davidusb-geek/emhass#1232 on 2026-10-31, with option 2 (one operation per action) for later.

## Start here

- The issue body, option 1.
- `scripts/generate_openapi.py`, `src/emhass/static/openapi.json`, `tests/test_openapi.py`
  (`test_action_request_is_open_object`, `test_committed_matches_generated`).
- `src/emhass/web_server.py`, `_handle_action_dispatch`: the real action names.
- `POST /api/v1/dry-run/{action_name}` arrived after the proposal and has the same open body.

## Steps

1. Make `action_name` an enum taken from the dispatch, with a test that compares both.
2. Generate one `RuntimeParams` component from `runtime_params.json`, the overridable entries of
   `param_definitions.json` and the forecast lists. `additionalProperties` stays true.
3. Reference it from `/action/{action_name}` and from the dry-run operation, whose enum is the three
   optimization actions.
4. Regenerate the committed file. Correct the paragraph in `docs/passing_data.md` that names this gap.

## Done when

- The generated file equals the committed one, and an OpenAPI validator accepts it.
- A test sends the component's example for `naive-mpc-optim` through the runtime parameter parser
  without a warning about unknown keys.
- The full suite and the lint command from the upstream `AGENTS.md` pass.
- The PR text is in `.tmp/U2-post.md` and has been shown to the owner.

## Outcome

2026-12-25, not started. Blizzeq opened davidusb-geek/emhass#1511 for the same issue on 2026-12-23.
Reopen only if that pull request is closed without a merge.
