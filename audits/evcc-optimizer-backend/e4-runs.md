# Runs of package E4

2026-12-25, `tests/e2e/evcc/run.py`. Averages per slot of 15 minutes, one sample every 10 s; the last column counts
samples where charger and plan differ by less than one ampere on three phases. `none`: no goal for this car.
The `.csv` files hold every sample at which something changed.

## surplus, car 0

| Slot | Price | PV | Grid | Plan | Charger | Phases | SoC | as planned, to one ampere |
|---|---|---|---|---|---|---|---|---|
| 0 | 0.35 | 0 W | 400 W | 0 W | 0 W | 3 | 40.0 % | 75 of 75 |
| 1 | 0.35 | 3400 W | 818 W | 4140 W | 3818 W | 3 | 41.43 % | 83 of 90 |
| 2 | 0.35 | 3400 W | 1140 W | 4140 W | 4140 W | 3 | 42.98 % | 90 of 90 |
| 3 | 0.35 | 1500 W | 4420 W | 5558 W | 5520 W | 3 | 45.05 % | 90 of 90 |
| 4 | 0.35 | 3400 W | -2938 W | none | 62 W | 3 | 45.08 % | 88 of 89 |
| 5 | 0.35 | 0 W | 400 W | none | 0 W | 3 | 45.08 % | 90 of 90 |
| 6 | 0.35 | 0 W | 400 W | none | 0 W | 3 | 45.08 % | 3 of 3 |

## phases, car 0

| Slot | Price | PV | Grid | Plan | Charger | Phases | SoC | as planned, to one ampere |
|---|---|---|---|---|---|---|---|---|
| 0 | 0.35 | 0 W | 400 W | 0 W | 0 W | 3 | 40.0 % | 75 of 75 |
| 1 | 0.35 | 3400 W | -260 W | 3000 W | 2740 W | 1/3 | 41.02 % | 82 of 90 |
| 2 | 0.35 | 3400 W | 680 W | 3960 W | 3680 W | 1 | 42.4 % | 90 of 90 |
| 3 | 0.35 | 3400 W | 450 W | 3493 W | 3450 W | 1 | 43.7 % | 90 of 90 |
| 4 | 0.35 | 3400 W | 719 W | 3210 W | 3719 W | 1/3 | 45.07 % | 81 of 89 |
| 5 | 0.1 | 0 W | 11440 W | 11039 W | 11040 W | 3 | 49.21 % | 90 of 90 |
| 6 | 0.35 | 0 W | 5920 W | 0 W | 5520 W | 3 | 49.27 % | 1 of 2 |

## two, car 0

| Slot | Price | PV | Grid | Plan | Charger | Phases | SoC | as planned, to one ampere |
|---|---|---|---|---|---|---|---|---|
| 0 | 0.35 | 0 W | 32 W | 0 W | 0 W | 3 | 40.0 % | 75 of 75 |
| 1 | 0.1 | 0 W | 11553 W | 0 W | 0 W | 3 | 40.0 % | 90 of 90 |
| 2 | 0.35 | 0 W | 498 W | 0 W | 0 W | 3 | 40.0 % | 90 of 90 |
| 3 | 0.1 | 0 W | 11668 W | 10667 W | 10350 W | 3 | 43.83 % | 89 of 89 |
| 4 | 0.35 | 0 W | -2446 W | 4046 W | 1587 W | 3 | 44.43 % | 76 of 90 |
| 5 | 0.35 | 0 W | -2070 W | none | 0 W | 3 | 44.43 % | 2 of 2 |

## two, car 1

| Slot | Price | PV | Grid | Plan | Charger | Phases | SoC | as planned, to one ampere |
|---|---|---|---|---|---|---|---|---|
| 0 | 0.35 | 0 W | 32 W | 0 W | 0 W | 3 | 40.0 % | 75 of 75 |
| 1 | 0.1 | 0 W | 11553 W | 10667 W | 10235 W | 3 | 43.82 % | 89 of 90 |
| 2 | 0.35 | 0 W | 498 W | 0 W | 483 W | 3 | 44.02 % | 81 of 90 |
| 3 | 0.1 | 0 W | 11668 W | none | 0 W | 3 | 44.02 % | 89 of 89 |
| 4 | 0.35 | 0 W | -2446 W | none | 0 W | 3 | 44.02 % | 90 of 90 |
| 5 | 0.35 | 0 W | -2070 W | none | 0 W | 3 | 44.02 % | 2 of 2 |

## leaves, car 0

| Slot | Price | PV | Grid | Plan | Charger | Phases | SoC | as planned, to one ampere |
|---|---|---|---|---|---|---|---|---|
| 0 | 0.35 | 0 W | 32 W | 0 W | 0 W | 3 | 40.0 % | 75 of 75 |
| 1 | 0.1 | 0 W | 8100 W | 6153 W | 2760 W | 3 | 41.03 % | 90 of 90 |
| 2 | 0.35 | 0 W | 60 W | none | 0 W | 3 | 41.03 % | 90 of 90 |
| 3 | 0.1 | 0 W | 8387 W | 11040 W | 7605 W | 3 | 43.87 % | 89 of 90 |
| 4 | 0.35 | 0 W | 11 W | 0 W | 0 W | 3 | 43.88 % | 89 of 89 |
| 5 | 0.1 | 0 W | 11174 W | 10935 W | 10120 W | 3 | 47.68 % | 86 of 90 |
| 6 | 0.35 | 0 W | 3791 W | 0 W | 3450 W | 3 | 47.72 % | 2 of 3 |

## now, car 0

| Slot | Price | PV | Grid | Plan | Charger | Phases | SoC | as planned, to one ampere |
|---|---|---|---|---|---|---|---|---|
| 0 | 0.35 | 0 W | 3142 W | 0 W | 0 W | 3 | 40.0 % | 64 of 64 |
| 1 | 0.1 | 0 W | 11407 W | 1575 W | 3450 W | 3 | 41.29 % | 1 of 90 |
| 2 | 0.35 | 0 W | 6541 W | 4140 W | 4140 W | 3 | 42.84 % | 90 of 90 |
| 3 | 0.1 | 0 W | 9261 W | 4152 W | 3956 W | 3 | 44.33 % | 88 of 90 |
| 4 | 0.35 | 0 W | 60 W | none | 0 W | 3 | 44.33 % | 90 of 90 |
| 5 | 0.35 | 0 W | 0 W | none | 0 W | 3 | 44.33 % | 2 of 2 |

## now, car 1

| Slot | Price | PV | Grid | Plan | Charger | Phases | SoC | as planned, to one ampere |
|---|---|---|---|---|---|---|---|---|
| 0 | 0.35 | 0 W | 3142 W | none | 3105 W | 3 | 40.79 % | 46 of 64 |
| 1 | 0.1 | 0 W | 11407 W | 11040 W | 6317 W | 3 | 43.17 % | 0 of 90 |
| 2 | 0.35 | 0 W | 6541 W | 11040 W | 5535 W | 3 | 45.26 % | 87 of 90 |
| 3 | 0.1 | 0 W | 9261 W | none | 0 W | 3 | 45.26 % | 90 of 90 |
| 4 | 0.35 | 0 W | 60 W | none | 0 W | 3 | 45.26 % | 90 of 90 |
| 5 | 0.35 | 0 W | 0 W | none | 0 W | 3 | 45.26 % | 2 of 2 |
