"""Check the statements of docs/ev-requirements.md that run.py does not cover (roadmap package D1).

Install as described in run.py, then:

    python audits/ev-model/claims.py

Each case sends one payload through EMHASS's own parameter handling as a dry run and compares the
plan with what the document says. Synthetic data. Exit code 1 when a statement does not hold.
"""

from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor

import run
from run import BAT_W, DT, P_MAX, P_MIN, H

NIGHT = run.SCENARIOS["a"][1]  # 40 to 80 % by step 26, connected from step 0
TWO = run.SCENARIOS["e"][1]  # connected in steps 0-3 and 10-25
HIGH_EXPORT = [1.0] * H  # EUR/kWh, above every import price
STARTS = "start_timesteps_of_each_deferrable_load"
ENDS = "end_timesteps_of_each_deferrable_load"
HOURS = "operating_hours_of_each_deferrable_load"


def load(**extra):
    return run.as_load(NIGHT, **extra)


def battery(*without, **extra):
    payload = run.as_battery(NIGHT, **extra)
    for key in without:
        del payload[key]
    return payload


def car(result):
    """Planned AC power of the car per step, charging positive."""
    plan = result["plan"]
    if "P_batt_1" in plan:
        return -plan["P_batt_1"].to_numpy()
    return plan["P_deferrable0"].to_numpy()


def on_or_off(power):
    return all(p < 1 or P_MIN - 1 <= p <= P_MAX + 1 for p in power)


def two_departures():
    payload = load()
    for key, values in {
        "nominal_power_of_deferrable_loads": [P_MAX] * 2,
        "minimum_power_of_deferrable_loads": [P_MIN] * 2,
        "treat_deferrable_load_as_semi_cont": [False] * 2,
        HOURS: [1.0, 0.5],
        STARTS: [0, 30],
        ENDS: [26, 40],
        "def_availability": [None, None],
        "number_of_deferrable_loads": 2,
    }.items():
        payload[key] = values
    return payload


ONLY_WINDOW = {STARTS: [4], ENDS: [26]}
LIMIT = [17000] * 8 + [6000] * 8 + [17000] * (H - 16)

# name: (payload, check of the result)
CASES = {
    "R1 a battery entry discharges unless told otherwise": (
        lambda: battery(
            "battery_discharge_availability",
            prod_price_forecast=HIGH_EXPORT,
            soc_final=[0.5, 0.4],
        ),
        lambda r: car(r).min() < -100,
    ),
    "R1 battery_discharge_availability 0 keeps it charge-only": (
        lambda: battery(prod_price_forecast=HIGH_EXPORT),
        lambda r: car(r).min() > -1 and car(r).max() > 1000,
    ),
    "R1 battery_discharge_power_max 0 keeps it charge-only": (
        lambda: battery(
            "battery_discharge_availability",
            battery_discharge_power_max=[BAT_W, 0],
            prod_price_forecast=HIGH_EXPORT,
        ),
        lambda r: car(r).min() > -1 and car(r).max() > 1000,
    ),
    "R2 no charging before the start step": (
        lambda: load(def_availability=[None], **ONLY_WINDOW),
        lambda r: car(r)[:4].max() < 1 and car(r)[4:26].sum() > 1000,
    ),
    "R4 battery route, nothing while away": (
        lambda: run.as_battery(TWO),
        lambda r: car(r)[4:10].max() < 1 and car(r)[26:].max() < 1,
    ),
    "R8 overhead of a continuous load is accepted": (
        lambda: load(overhead_power_of_deferrable_loads=[200]),
        lambda r: on_or_off(car(r)),
    ),
    "R9 one load per departure": (
        two_departures,
        lambda r: (
            abs(r["plan"]["P_deferrable0"][:26].sum() * DT - P_MAX) < 50
            and abs(r["plan"]["P_deferrable1"][30:40].sum() * DT - P_MAX / 2) < 50
        ),
    ),
    "R10 load route, every step 0 or at least the minimum": (
        load,
        lambda r: on_or_off(car(r)) and car(r).sum() > 1000,
    ),
    "R16 soc_floor does not charge a car that starts below it": (
        lambda: battery(soc_floor=[None, [0.8] * 26], soc_final=[0.5, 0.4]),
        lambda r: r["plan"]["SOC_opt_1"].iloc[25] < 0.41,
    ),
    "R18 def_current_power below the minimum power is infeasible": (
        lambda: load(def_current_power=[3000]),
        lambda r: r["status"] == "Infeasible",
    ),
    "R20 a SOC in percent is refused": (
        lambda: battery(soc_init=[0.5, 60.4]),
        None,
    ),
    "R22 the import cap holds per step": (
        lambda: battery(maximum_power_from_grid=LIMIT),
        lambda r: all(
            g <= c + 1 for g, c in zip(r["plan"]["P_grid"], LIMIT, strict=True)
        ),
    ),
    "R22 a group limits one charger": (
        lambda: load(
            deferrable_load_groups=[{"names": ["deferrable0"], "max_power": 8000}]
        ),
        lambda r: 1000 < car(r).max() <= 8001,
    ),
    "Q6 def_current_power wins over a window that starts later": (
        lambda: load(def_availability=[None], def_current_power=[6000], **ONLY_WINDOW),
        lambda r: abs(car(r)[0] - 6000) < 1 and car(r)[1:4].max() < 1,
    ),
    "Q6 def_current_power wins over zero hours": (
        lambda: load(**{HOURS: [0]}, def_current_power=[6000]),
        lambda r: abs(car(r)[0] - 6000) < 1 and car(r)[1:].max() < 1,
    ),
    "Q6 def_availability 0 wins over def_current_power": (
        lambda: load(
            def_availability=[[0] * 4 + [1] * 22 + [0] * 22], def_current_power=[6000]
        ),
        lambda r: car(r)[0] < 1 and any("pin is dropped" in x for x in r["log"]),
    ),
}


def check(name: str) -> tuple[bool, str]:
    payload, holds = CASES[name]
    try:
        result = run.solve(payload())
    except RuntimeError as exc:
        return holds is None and "is above 1" in str(exc), "refused"
    if holds is None:
        return False, result["status"]
    if result["status"] == "Infeasible" and "infeasible" not in name:
        return False, "Infeasible"
    return bool(holds(result)), result["status"]


def main() -> int:
    failed = 0
    with ProcessPoolExecutor(4, initializer=run._one_thread) as pool:
        for name, (ok, status) in zip(CASES, pool.map(check, CASES), strict=True):
            failed += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {name} ({status})", flush=True)
    print(f"{len(CASES) - failed} of {len(CASES)} statements hold")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
