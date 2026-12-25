# U6: minimum charge power for a battery

Branch `feat/battery-minimum-charge-power` in the fork. Needs E1. Card DISC-1150. Size L, needs
judgment. Gate `post` (issue first, PR after the maintainer's answer).

## Why

v0.18.8 made it possible to plan a car as a battery with a window and a target. A car charges at
6 A or more, or not at all. Without a minimum the plan contains steps that no charger can execute.
Deferrable loads have this since `minimum_power_of_deferrable_loads`; batteries do not.

## Start here

- E1: how many steps fell between 0 and 4140 W, and what that costs in practice.
- `docs/ev-requirements.md`, R10.
- `src/emhass/optimization.py`: the existing "zero or between minimum and nominal" constraint for
  deferrable loads, and the battery power variables with their charge/discharge binaries.
- evcc's contract has the same field (`c_min`): a second reason in the issue.

## Steps

1. Check in the code whether the existing charge binary can carry the minimum without a new variable.
2. Draft the issue: the case, numbers from E1, key name and shape following the per-battery keys,
   the single-battery default (0, no change), and the expected effect on solve time.
3. After a yes: implement for one and several batteries, with availability, derating and the
   relaxed fallback. Describe what the relaxed solve does with the minimum.
4. Follow the upstream rule for new parameters: definition, defaults, associations, docs, runtime key.

## Done when

- The solve time claim names solver, input data, machine and number of repetitions.

- The issue text is in `.tmp/U6-post.md` and has been shown to the owner.
- After approval: scenarios a to c of E1 contain no charging step between 0 and the minimum, results
  without the key are identical to `upstream/master`, the solve time of the default configuration
  stays within 10 %, and the full suite passes.
