# For developers

flexd is one Python process: FastAPI for everything that comes in, a scheduler that asks EMHASS, JSON files for what has
to survive a restart. No database, no solver of its own.

```
 people ───── page ─────┐
 agents ───── MCP ──────┤
 automations  REST ─────┤                                        dry runs, live solve
              simple ───┼──▶ actions ──▶ registry ──▶ scheduler ──────────────────────▶ EMHASS
              MQTT ─────┤       ▲        needs        joint, aggregator    ◀── plan ───┘
 evcc ─────── optimizer ┘       │                          │
                                └────── plan_view ◀────────┘
```

## Where is what

| Question | Module |
|---|---|
| What can a client do? | `actions.py`. Every way in under `transports/` only translates |
| Why was it refused? | `errors.py`, with the HTTP status |
| Which settings exist? | `config.py`, once. `docs/settings.md`, the environment names and `GET /api/v1/settings` come from it |
| What does the house need? | `needs.py` (one run of a machine, chains), `models.py` (a demand), `registry.py` (both, stored) |
| Which machines are there, with which programs? | `device_catalog.py`, `device_types.py` |
| When may a load run? | `house_rules.py`: ready by when, quiet hours, who is at home |
| What follows when somebody reports something? | `devices.py`; the readings behind a report: `meters.py`, `metering.py`, `learned.py` |
| How is a machine shown? | `device_view.py` |
| When does each start? | `joint.py`: which dry runs are asked, and what follows from the answers |
| What is sent to EMHASS? | `aggregator.py`, `fixed_loads.py`, `runtime_params.py` (forecasts from outside) |
| Is this plan the answer? | `emhass_driver.py` (is it ours), `plan_check.py` (can the devices follow it) |
| What may a device do now? | `plan_view.py` |
| What does a day look like, is something wrong? | `overview.py`, `cars.py`, `explain.py` |

## One cycle

At every step of the plan, and some seconds after something changed:

1. The registry says what the house needs now. Standing demands are brought up to date.
2. `joint.py` finds a start for every machine that waits, with dry runs. EMHASS keeps nothing of them.
3. The live solve gets those starts as fixed places, so the plan and the times shown are the same.
4. The plan is adopted when it is the answer to this request and every device can follow it. Otherwise the one before
   stays, for `stale_after_cycles` steps.
5. MQTT gets what is new; everybody else reads.

## Rules of the house

- One action, many doors: logic lives in one place, and a second copy of a rule is a defect.
- Never say that something is planned when it is not. No answer is an answer, with a reason.
- A default for everything. A new setting needs a reason why flexd cannot find the value out by itself.
- Comments say why, above all where EMHASS needs something odd.
- What a client may rely on (addresses, topics, files) only grows. A file must stay readable for the version before.

## Try a change

How to report and send changes: [CONTRIBUTING](../CONTRIBUTING.md).

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest -q
```

`tests/house.py` is a household to play with: machines, a clock you set, and a small exact solver in place of EMHASS.
Most tests read like a day in it. The rest needs more than Python:

| Check | Needs | Takes |
|---|---|---|
| `tests/test_real_emhass.py`: flexd's requests in EMHASS's own code | `pip install emhass==0.21.0` | 10 s |
| `tests/test_page.py`: the page | Playwright with Chromium | 1 min |
| `bash tests/e2e/test_compose_smoke.sh`: the bundle, tokens, broker, demo | Docker | 3 min |
| `python tests/e2e/check_day.py <url> <token>`: 25 hours of a house, with a restart, an outage and the clock change | an EMHASS of its own, the command is in the file | 2 min |
| `python tests/e2e/evcc/run.py two leaves`: evcc with simulated chargers | Docker | 2 h |

`tests/test_docs.py` fails when a document names an address, a setting, a tool, a topic or a file that does not exist. The
settings page is written by `python -m flexd.config > docs/settings.md`.

## The image

`Dockerfile` builds it; `bash tests/e2e/check_image.sh <image>` asks whether it starts and serves as not root, without a network. `.github/workflows/flexd-image.yml` does both for amd64 and arm64
and uploads to `ghcr.io/optimalnothing90/flexd` only when the maintainer says so; the two ways stand at its top.
