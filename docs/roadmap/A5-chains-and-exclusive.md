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
