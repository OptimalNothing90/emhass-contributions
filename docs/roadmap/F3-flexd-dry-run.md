# F3: flexd answers what-if questions through dry-run

Branch `feat/flexd-what-if` in this repo. Needs A4. Card FLEXD-1. Size M.

## Why

"What happens to tonight's plan if I add a 6 kWh car charge by 07:00?" is the question a person or
an LLM client asks before registering a demand. EMHASS answers it since 0.18.7 with
`POST /api/v1/dry-run/naive-mpc-optim`: it solves, returns the plan and writes nothing. RFC 0001
listed this as blocked; it is unblocked.

## Start here

- `audits/2026-12-22-flexd-compat-v0210.md`, sections 3 (list keys) and 5 (dry-run contract).
- Upstream `docs/dry_run.md`, `docs/api/v1/dry-run.schema.json`.
- `prototypes/flexd/src/flexd/aggregator.py` (`build_runtimeparams`), `plan_view.py`
  (`verify_plan_structure`), `runtime_params.py` (`_check_list_lengths`), `rest_api.py`.

## Steps

1. Use F6's dry-run call.
2. Route `POST /api/v1/what-if`: the same demand body as registration, solved together with the
   active demands. The answer names the slots for the new demand and every other demand whose slots
   moved. EMHASS allows one dry run at a time, so questions queue. Registry, ledger and adopted plan stay untouched.
3. A 429 from EMHASS (another run in progress) is retried once after `Retry-After`, for live cycles
   too. Today a live cycle reports it as rejected.
4. Provider documents: exempt per-load and per-battery list keys (`def_availability`,
   `battery_availability`, `battery_discharge_availability`, `battery_discharge_energy_max`,
   `soc_floor`) from the per-step length check, and block `def_availability` and
   `first_time_step_*`, whose order or meaning flexd owns.
5. Choices for a person: for a need in A1's registry, up to three other starts and "now", each with its
   extra cost against the same forecasts and needs.
6. Client guide for agents: one example question with its request and answer.

## Done when

- A test proves that registry, ledger and plan files are byte-identical before and after a what-if.
- The compose E2E contains a what-if call that returns slots for a demand that was never registered.
- `python -m pytest -q` passes in `prototypes/flexd`.

## Outcome

2026-12-25, branch `feat/flexd-what-if`.

- `POST /api/v1/what-if` takes the body of a registration and refuses what a registration would refuse. The answer: does it
  fit, its slots, the extra cost, and everything that would move, machines that lose their place included.
- `GET /api/v1/devices/{device}/choices`: up to three other starts and now, each with its extra cost and what would move,
  all rules kept. The candidates come from the approximate costs `explain` already had, the numbers from dry runs.
- Two MCP tools, `what_if` and `choices`; ten tools take 1,750 tokens. Example with request and answer in
  [`docs/clients/agents.md`](../../prototypes/flexd/docs/clients/agents.md).
- Questions queue, a cycle gets in between two dry runs of a question, and after a minute the answer is `503`.
- A `429` from EMHASS is retried once for live solves too. `def_availability` and `first_time_step_*` are flexd's; with
  `fixed_loads` the first one is taken over for those. The length checks of the other lists came with F4.

Checks:

- `tests/test_what_if.py::test_a_question_leaves_no_trace`: every file, the plan, the schedule and the registry are the same
  before and after.
- `python -m pytest -q`: `1061 passed, 21 skipped`.
- `bash tests/e2e/test_compose_smoke.sh` against `v0.21.0`: slots for a car that was never registered, `E2E OK`.
- `simplify` with four readers, which halved the dry runs. Review with `gpt-6.3-astra`: 12 findings on this package. Fixed:
  choices that broke a rule, a fixed course longer than the plan called fitting, a question planned with the house as it was
  before it waited. Left as they are: standing demands count as of the last plan; reading the registry, for a question as
  for any other reader, can count its generation up.
- Source: +483/-90 lines. No new setting.
