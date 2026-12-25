# U5: house battery does not feed the car

Branch `feat/i552-battery-not-into-load` in the fork. Needs E1. Issue davidusb-geek/emhass#552. Size L,
needs judgment. Gate `post` (comment first, PR after the maintainer's answer).

## Why

A charging car can empty the house battery within hours, and the house then buys expensive power in
the evening. Users ask for this in #552, most recently for exactly the EV case (2026-09-18). Switching
the battery off during charging is too blunt: it should keep supplying the rest of the house.

## Start here

- The thread of #552, all comments.
- E1, scenario f and the workarounds of its step 4.
- `src/emhass/optimization.py`: battery discharge constraints, `set_nodischarge_to_grid`, the group
  budgets with battery weights.

## Steps

1. State the wanted rule as an inequality: discharge of the named battery is at most the house load
   without the named loads. Check on paper that it stays feasible with PV, export limits and several
   batteries.
2. Compare it with what groups and `battery_discharge_availability` already allow, using the numbers
   from E1. When a documented workaround is good enough, the package becomes a docs PR.
3. Draft the comment for #552: the case, the rule, the key name, what it costs in solve time, and the
   question whether the maintainer wants it.
4. After a yes: implement with tests for one battery, two batteries, several loads and the default
   (key absent means no change).

## Done when

- The rule is shown as a power balance per step with PV, another large load and two batteries. The measure
  must not be zero by definition of the limit itself.

- The comment is in `.tmp/U5-post.md` and has been shown to the owner.
- After approval: scenario f from E1 gives 0 Wh from the house battery into the car while the house
  load is still served, results without the key are identical to `upstream/master`, and the full
  suite passes.
