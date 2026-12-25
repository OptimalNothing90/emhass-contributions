# A5: washer before dryer, and one at a time

Branch `feat/appliance-chains` in this repo. Needs A4. Card FLEXD-1. Size M.

## Why

The dryer can only start when the washing has been moved over, and some households want only one machine at a
time. EMHASS has neither: it knows no predecessor, and its `mutual_exclusion` lets a second machine draw power
while the first one is in a phase with zero watts.

Until this package, the dryer is announced when it has been loaded. That already works with A4.

## Steps

1. `after`: names a need, with a transfer time. Refuse loops and unknown predecessors. Pass deadlines back and
   earliest starts forward through the chain.
2. Place chains jointly. Taking the cheapest hour for the washer first can make the dryer impossible: washer at
   08:00 or 09:00, dryer due at 10:00, and 09:00 is cheaper. Try a bounded number of washer starts with the
   dryer in the same solve.
3. The dryer's time is conditional until the washer is done and the dryer loaded; the answer says so.
4. Exclusive groups: the whole interval counts, zero watts included. Use `mutual_exclusion` where it is enough
   and check the interval in flexd.
5. The remaining transports: MQTT for devices, needs and times.

## Done when

- Tests: the 08:00/09:00 case; a loop; a washer that ends late and moves the dryer's window; an exclusive group
  with a zero phase; a chain beside three unrelated machines.
- `python -m pytest -q` and the compose smoke test pass.

## Outcome

2026-12-25, branch `feat/appliance-chains`. Guide: [`docs/devices.md`](../../prototypes/flexd/docs/devices.md#one-after-the-other).

- **Order.** `after` names a device or a need, `transfer_min` the time to move the load over (15). EMHASS knows no
  predecessor, so flexd asks again when a solution breaks the order, with two narrower questions that both exclude it,
  and stops when the best answer keeps the order (`joint.py`, `_Round.solve`). At most 12 dry runs for one question.
- **One at a time.** `one_at_a_time: true` on a power group. EMHASS's `mutual_exclusion` is enough, because flexd sends every
  step of a program with at least 1 W; checked with EMHASS's own code, and again in flexd.
- **Condition.** While `waits_for` names the washer, the dryer's time holds only if that is done by then. REST, MCP, simple
  API and MQTT say so. The page gets it from the session that owns the page.
- **MQTT** for machines: `flexd/devices/<source>/<device>/...` for commands, retained `flexd/plan/devices/<device>/...`.
- Loops: a need can only wait for one that exists, so the only loop left is waiting for itself. Refused.

Checks:

- `python -m pytest -q`: `1025 passed, 21 skipped`; `tests/test_real_emhass.py` with EMHASS's own code `9 passed`.
- `bash tests/e2e/test_compose_smoke.sh` against `v0.21.0`: `chain: {'dryer': '21:00-23:00', 'washer': '19:04-20:34'}` and `E2E OK`.
- The order against every possible pair of starts on 150 random days: the cheapest one within 0.02 each time, with at most
  5 dry runs. Chains of three with a rival in an exclusive group, 150 random cases against every combination: always as many
  machines as possible, never a broken rule, at most 8 dry runs.
- `simplify` with four readers. Reviews with `gpt-6.3-astra`: 14 findings, then 5 more on a second look. All but two fixed,
  among them: the diagnosis dropped two machines for one, a cancelled washer left the dryer its time, retained MQTT
  commands started a second run.
- Source: +556/-66 lines. No new setting besides `one_at_a_time`.

Left as they are: a chain that only fits between two steps gets no time and says so; a start up to a minute late counts as
on time, so two exclusive machines can overlap by those seconds.
