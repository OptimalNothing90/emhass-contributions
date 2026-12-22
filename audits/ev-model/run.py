"""Measure EMHASS's two EV models against the same scenarios (roadmap package E1).

Install and run from a clean checkout (needs uv; plain venv + pip works as well):

    uv venv --python 3.12 .venv-e1
    uv pip install --python .venv-e1 emhass==0.21.0
    .venv-e1/Scripts/python audits/ev-model/run.py     # Windows
    .venv-e1/bin/python audits/ev-model/run.py         # Linux, macOS

Every payload goes through EMHASS's own runtime-parameter handling and
`naive_mpc_optim` with `dry_run=True`, the code behind
`POST /api/v1/dry-run/naive-mpc-optim`. Only Home Assistant's `/api/config` call
is replaced. All data is synthetic. The table goes to stdout and `results.md`.
"""

from __future__ import annotations

import asyncio
import logging
import math
import pathlib
import tempfile
from concurrent.futures import ProcessPoolExecutor
from importlib.metadata import version

import emhass
import orjson
from emhass import command_line as cl
from emhass import utils

HERE = pathlib.Path(__file__).parent
ROOT = pathlib.Path(emhass.__file__).parent
H, DT = 48, 0.5  # steps, hours per step
P_MIN, P_MAX = 4140.0, 11040.0  # 6 A and 16 A on three phases, AC
CAR_WH, CAR_EFF = 60000.0, 0.9
BAT_WH, BAT_W, BAT_EFF, BAT_MIN = 10000.0, 5000.0, 0.95, 0.1
EXPORT = 0.08
CONF = {
    "set_use_pv": True,
    "set_use_battery": True,
    "maximum_power_from_grid": 17000,
    "number_of_deferrable_loads": 0,
}


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


LOG = logging.getLogger("ev-model")
LOG.propagate = False
CAPTURE = _Capture()
LOG.addHandler(CAPTURE)


def _one_thread():
    """Pool workers: one solver thread each, so that they do not fight for cores."""
    CONF["num_threads"] = 1


async def _no_home_assistant(self):
    self.ha_config = {"currency": "EUR"}
    return True


cl.RetrieveHass.get_ha_config = _no_home_assistant


def solve(runtime: dict, gap: float = 0.01) -> dict:
    """One cold dry run. Returns status, plan rows, solve time and log lines."""

    async def go():
        cl.OptimizationCache.clear()
        CAPTURE.lines.clear()
        with tempfile.TemporaryDirectory() as tmp:
            paths = {
                "data_path": pathlib.Path(tmp),
                "root_path": ROOT,
                "defaults_path": ROOT / "data/config_defaults.json",
                "associations_path": ROOT / "data/associations.csv",
            }
            _, secrets = await utils.build_secrets(paths, LOG, no_response=True)
            config = await utils.build_config(paths, LOG, paths["defaults_path"])
            config.update(CONF, lp_solver_mip_rel_gap=gap)
            params = await utils.build_params(paths, secrets, config, LOG)
            data = await cl.set_input_data_dict(
                paths,
                "profit",
                orjson.dumps(params).decode(),
                orjson.dumps(runtime).decode(),
                "naive-mpc-optim",
                LOG,
                get_data_from_file=False,
                dry_run=True,
            )
            if not data:
                raise RuntimeError(f"payload refused: {CAPTURE.lines}")
            plan = await cl.naive_mpc_optim(data, LOG, debug=False)
            return plan, data["stage_times"]["optim_solve"]

    plan, seconds = asyncio.run(go())
    log = [x for x in CAPTURE.lines if "secret" not in x]
    return {
        "status": plan["optim_status"].iloc[0],
        "plan": plan,
        "s": seconds,
        "log": log,
    }


# --- Scenarios ---------------------------------------------------------------


def series(
    start: float, default: float, *blocks: tuple[float, float, float]
) -> list[float]:
    """Per-step values from (from_hour, to_hour, value); hours count past 24."""
    out = []
    for i in range(H):
        hour = start + i * DT
        out.append(next((v for a, b, v in blocks if a <= hour < b), default))
    return out


def scenario(start, connected, soc, target, price, *, pv=None, house=(0.5, 0.5)):
    load = series(start, 350.0, (17, 22, 1200.0), (30, 32, 800.0), (41, 46, 1200.0))
    return {
        "mask": [int(any(a <= i < b for a, b in connected)) for i in range(H)],
        "soc": soc,
        "target": target,
        "price": price,
        "pv": pv or [0.0] * H,
        "load": load,
        "house": house,
    }


NIGHT = (22, 30, 0.20)
SUN = [
    max(0.0, 3900.0 * math.sin(math.pi * (8 + i * DT - 8.5) / 9)) * (i < 19)
    for i in range(H)
]
SCENARIOS = {
    "a": (
        "flat night price, 80 % by 07:00",
        scenario(18, [(0, 26)], 0.4, 0.8, series(18, 0.30, NIGHT)),
    ),
    "b": (
        "same, 0.10 from 02:00 to 04:00",
        scenario(18, [(0, 26)], 0.4, 0.8, series(18, 0.30, (26, 28, 0.10), NIGHT)),
    ),
    "c": (
        "PV surplus below 4140 W, 9 kWh wanted, no deadline",
        scenario(8, [(0, H)], 0.4, 0.55, series(8, 0.30), pv=SUN),
    ),
    "d": (
        "2 h until departure, 80 % out of reach",
        scenario(5, [(0, 4)], 0.4, 0.8, series(5, 0.30)),
    ),
    "e": (
        "away 20:00 to 23:00, cheapest price while away",
        scenario(
            18,
            [(0, 4), (10, 26)],
            0.4,
            0.8,
            series(18, 0.30, (18, 20, 0.20), (20, 23, 0.10), (23, 30, 0.25)),
        ),
    ),
    "f1": (
        "house battery full, 0.45 until 22:00, car leaves 22:00",
        scenario(
            18, [(0, 8)], 0.4, 0.6, series(18, 0.30, (18, 22, 0.45)), house=(1.0, 0.1)
        ),
    ),
    "f2": (
        "house battery full, 0.45 until 22:00, car leaves 07:00",
        scenario(
            18, [(0, 26)], 0.4, 0.6, series(18, 0.30, (18, 22, 0.45)), house=(1.0, 0.1)
        ),
    ),
    "f3": (
        "house battery full, one price all day, car leaves 07:00",
        scenario(18, [(0, 26)], 0.4, 0.6, series(18, 0.30), house=(1.0, 0.1)),
    ),
    "g": ("car away", scenario(18, [], 0.4, 0.8, series(18, 0.30, NIGHT))),
    "h": (
        "last tick: 1 kWh missing",
        scenario(18, [(0, 26)], 0.785, 0.8, series(18, 0.30, NIGHT)),
    ),
}


# --- The two models ----------------------------------------------------------


def common(sc) -> dict:
    return {
        "prediction_horizon": H,
        "pv_power_forecast": sc["pv"],
        "load_power_forecast": sc["load"],
        "load_cost_forecast": sc["price"],
        "prod_price_forecast": [EXPORT] * H,
    }


def as_battery(sc, *, hard=False, **extra) -> dict:
    away = not any(sc["mask"])
    payload = {
        **common(sc),
        "number_of_batteries": 2,
        "battery_nominal_energy_capacity": [BAT_WH, CAR_WH],
        "battery_charge_power_max": [BAT_W, P_MAX],
        "battery_discharge_power_max": [BAT_W, P_MAX],
        "battery_charge_efficiency": [BAT_EFF, CAR_EFF],
        "battery_discharge_efficiency": [BAT_EFF, CAR_EFF],
        "battery_minimum_state_of_charge": [BAT_MIN, 0.0],
        "battery_maximum_state_of_charge": [1.0, 0.8],
        "soc_init": [sc["house"][0], sc["soc"]],
        "soc_final": [sc["house"][1], sc["soc"] if away else sc["target"]],
        "battery_availability": [None, 0 if away else sc["mask"]],
        "battery_discharge_availability": [None, 0],
    }
    if hard:
        payload["soc_target"] = [None, sc["target"]]
    return {**payload, **extra}


def car_need(sc) -> float:
    """Wh AC to the target."""
    return (sc["target"] - sc["soc"]) * CAR_WH / CAR_EFF if any(sc["mask"]) else 0.0


def fit(sc) -> float:
    """What the caller has to do for a load: cut to the window, round to 6 A steps."""
    step = P_MIN * DT
    need = min(car_need(sc), sum(sc["mask"]) * P_MAX * DT)
    return need if need >= step else (step if need >= step / 2 else 0.0)


def as_load(sc, *, fitted=False, **extra) -> dict:
    connected = [i for i, m in enumerate(sc["mask"]) if m]
    payload = {
        **common(sc),
        "battery_nominal_energy_capacity": BAT_WH,
        "battery_charge_power_max": BAT_W,
        "battery_discharge_power_max": BAT_W,
        "battery_charge_efficiency": BAT_EFF,
        "battery_discharge_efficiency": BAT_EFF,
        "battery_minimum_state_of_charge": BAT_MIN,
        "battery_maximum_state_of_charge": 1.0,
        "soc_init": sc["house"][0],
        "soc_final": sc["house"][1],
        "number_of_deferrable_loads": 1,
        "nominal_power_of_deferrable_loads": [P_MAX],
        "minimum_power_of_deferrable_loads": [P_MIN],
        "treat_deferrable_load_as_semi_cont": [False],
        "operating_hours_of_each_deferrable_load": [
            (fit(sc) if fitted else car_need(sc)) / P_MAX
        ],
        "start_timesteps_of_each_deferrable_load": [0],
        "end_timesteps_of_each_deferrable_load": [
            connected[-1] + 1 if connected else 0
        ],
        "def_availability": [sc["mask"]],
    }
    return {**payload, **extra}


# --- Measurement -------------------------------------------------------------


def measure(sc, res) -> dict:
    out = {"status": res["status"], "s": res["s"], "log": res["log"]}
    plan = res["plan"]
    if "P_grid" not in plan:
        return out
    if "P_batt_1" in plan:
        car, house = -plan["P_batt_1"].to_numpy(), plan["P_batt_0"].to_numpy()
        soc_house = plan["SOC_opt_0"].iloc[-1]
    else:
        car, house = plan["P_deferrable0"].to_numpy(), plan["P_batt"].to_numpy()
        soc_house = plan["SOC_opt"].iloc[-1]
    grid = plan["P_grid"].to_numpy()
    feed = drawn = 0.0
    for t in range(H):
        rest = max(0.0, sc["load"][t] - sc["pv"][t])  # house load that PV leaves over
        feed += min(max(0.0, house[t] - rest), max(0.0, car[t])) * DT
        drawn += max(0.0, house[t]) * DT
    out.update(
        car=car,
        kwh=car.sum() * DT / 1000,
        soc=sc["soc"] + car.sum() * DT * CAR_EFF / CAR_WH,
        low=int(((car > 1) & (car < P_MIN - 1)).sum()),
        steps=int((car > 1).sum()),
        away=sum(car[t] * DT for t in range(H) if not sc["mask"][t]),
        feed=feed / 1000,
        house_out=drawn / 1000,
        soc_house=soc_house,
        cost=sum(
            (max(g, 0) * p + min(g, 0) * EXPORT) * DT / 1000
            for g, p in zip(grid, sc["price"], strict=True)
        ),
    )
    return out


HEAD = (
    "| Scenario | Model | Status | Car kWh (AC) | Car SOC after | Steps 0<P<4140 W / charging "
    "| House battery to car kWh | House battery out kWh | House SOC end | Cost EUR | Cost, gap 0 | Solve s |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|---|"
)


def row(name, model, m, exact) -> str:
    if "kwh" not in m:
        return f"| {name} | {model} | {m['status']} | - | - | - | - | - | - | - | - | {m['s']:.2f} |"
    assert m["away"] < 1, "charged while away"
    return (
        f"| {name} | {model} | {m['status']} | {m['kwh']:.1f} | {m['soc']:.1%} "
        f"| {m['low']} / {m['steps']} | {m['feed']:.1f} | {m['house_out']:.1f} | {m['soc_house']:.0%} "
        f"| {m['cost']:.2f} | {exact.get('cost', float('nan')):.2f} | {m['s']:.2f} |"
    )


def cap_at_house_load(sc) -> list[float]:
    """Discharge share that covers the forecast house load and nothing else."""
    return [
        min(1.0, max(0.0, load - pv) / (BAT_W * BAT_EFF))
        for load, pv in zip(sc["load"], sc["pv"], strict=True)
    ]


def closed_loop(sc, model: str, start_at: float) -> dict:
    """Re-plan every step and let a charger that knows only 0 or 4140..11040 W execute.

    A request below 4140 W runs at 4140 W from `start_at` W on, and not at all below it.
    """
    soc, house = sc["soc"], sc["house"][0]
    cost = kwh = 0.0
    failed = low = 0
    target_house = sc["house"][1]
    last = max(i for i, m in enumerate(sc["mask"]) if m)
    for t in range(last + 1):
        # The day repeats after the horizon.
        now = {k: (v[t:] + v[:t] if isinstance(v, list) else v) for k, v in sc.items()}
        now["mask"] = sc["mask"][t:] + [0] * t
        now.update(soc=float(soc), house=(float(house), target_house))
        done = soc >= sc["target"] - 1e-4
        if done:
            now["mask"] = [0] * H
        m = solve(as_battery(now) if model == "battery" else as_load(now, fitted=True))
        plan = m["plan"]
        if "P_grid" not in plan:
            failed += 1
            continue
        if model == "battery":
            want, batt = -plan["P_batt_1"].iloc[0], plan["P_batt_0"].iloc[0]
        else:
            want, batt = plan["P_deferrable0"].iloc[0], plan["P_batt"].iloc[0]
        want = max(0.0, want)
        low += 1 < want < P_MIN - 1
        car = want if want >= P_MIN - 1 else (P_MIN if want >= start_at else 0.0)
        grid = sc["load"][t] - sc["pv"][t] + car - batt
        cost += (max(grid, 0) * sc["price"][t] + min(grid, 0) * EXPORT) * DT / 1000
        kwh += car * DT / 1000
        soc += car * DT * CAR_EFF / CAR_WH
        house += (-batt * BAT_EFF if batt < 0 else -batt / BAT_EFF) * DT / BAT_WH
    return {
        "soc": soc,
        "kwh": kwh,
        "low": low,
        "cost": cost,
        "house": house,
        "failed": failed,
    }


def both_models(sc) -> tuple[dict, dict]:
    keep = ("kwh", "low", "cost")
    results = (
        measure(sc, solve(as_battery(sc), 0.0)),
        measure(sc, solve(as_load(sc), 0.0)),
    )
    return tuple({k: m[k] for k in keep if k in m} for m in results)


def main(pool) -> None:
    lines: list[str] = [f"EMHASS {version('emhass')}, written by `run.py`", ""]
    notes: list[str] = []

    def emit(name, model, sc, payload):
        m = measure(sc, solve(payload))
        exact = measure(sc, solve(payload, gap=0.0))
        lines.append(row(name, model, m, exact))
        print(lines[-1], flush=True)
        for text in dict.fromkeys(m["log"]):
            notes.append(f"- {name}, {model}: {text}")
        return m

    lines += ["## Scenarios", "", HEAD]
    for name, (_, sc) in SCENARIOS.items():
        emit(name, "battery, `soc_final`", sc, as_battery(sc))
        emit(name, "battery, `soc_target`", sc, as_battery(sc, hard=True))
        emit(name, "load, raw", sc, as_load(sc))
        if abs(fit(sc) - car_need(sc)) > 1:
            emit(name, "load, fitted", sc, as_load(sc, fitted=True))

    lines += ["", "## Workarounds", "", HEAD]
    sc = SCENARIOS["c"][1]
    emit(
        "c",
        "battery, surplus only (reward 0.6)",
        sc,
        as_battery({**sc, "target": sc["soc"]}, battery_soc_final_reward_factor=0.6),
    )
    for name in ("f1", "f2", "f3"):
        sc = SCENARIOS[name][1]
        cap = cap_at_house_load(sc)
        first = measure(sc, solve(as_load(sc)))
        on = [int(p > 1) for p in first["car"]]
        off = [1 - x for x in on]
        emit(
            name,
            "load, no discharge in the steps of plan 1",
            sc,
            as_load(sc, battery_discharge_availability=[off]),
        )
        emit(
            name,
            "load, same, car pinned to those steps",
            sc,
            as_load(sc, battery_discharge_availability=[off], def_availability=[on]),
        )
        emit(
            name,
            "load, discharge capped at house load",
            sc,
            as_load(sc, battery_discharge_availability=[cap]),
        )
        emit(
            name,
            "battery, discharge capped at house load",
            sc,
            as_battery(sc, battery_discharge_availability=[cap, 0]),
        )
        for weight in (0, -1):
            group = {
                "names": ["deferrable0", "battery0"],
                "max_power": P_MAX,
                "weights": {"battery0": {"charge": 1, "discharge": weight}},
            }
            emit(
                name,
                f"load, group with house battery, discharge weight {weight}",
                sc,
                as_load(sc, deferrable_load_groups=[group]),
            )

    sc = SCENARIOS["c"][1]
    cap = cap_at_house_load(sc)
    emit(
        "c",
        "load, discharge capped at house load",
        sc,
        as_load(sc, battery_discharge_availability=[cap]),
    )

    lines += ["", "## Charge limit", ""]
    for limit in (9900.0, P_MAX):
        sc = SCENARIOS["a"][1]
        m = measure(sc, solve(as_battery(sc, battery_charge_power_max=[BAT_W, limit])))
        lines.append(
            f"- `battery_charge_power_max` {limit:.0f} at efficiency {CAR_EFF}: "
            f"highest planned AC power {m['car'].max():.0f} W"
        )
        print(lines[-1])

    lines += [
        "",
        "## Sweep over the start SOC (0.40 to 0.79 in steps of 0.01, target 0.80)",
        "",
        "| Scenario | Model | Runs | Runs with a step 0<P<4140 W | Infeasible | Largest cost gap to the other model EUR |",
        "|---|---|---|---|---|---|",
    ]
    for name in ("b",):
        base = SCENARIOS[name][1]
        starts = [{**base, "soc": percent / 100} for percent in range(40, 80)]
        runs = list(pool.map(both_models, starts))
        gaps = [b["cost"] - a["cost"] for a, b in runs if "cost" in a and "cost" in b]
        for i, model in enumerate(("battery", "load, raw")):
            low = sum(1 for x in runs if x[i].get("low"))
            bad = sum(1 for x in runs if "kwh" not in x[i])
            lines.append(
                f"| {name} | {model} | {len(runs)} | {low} | {bad} | {max(map(abs, gaps)):.3f} |"
            )
            print(lines[-1], flush=True)

    lines += [
        "",
        "## Closed loop",
        "",
        "| Scenario | Model | Charger starts from W | Car kWh | Car SOC at departure | Ticks asking 0<P<4140 W | Failed ticks | House SOC | Cost EUR |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    # The start rule matters only where the plan asks for less than 4140 W (b and c).
    jobs = [(n, "battery", P_MIN / 2) for n in "abcd"] + [
        (n, "load", P_MIN) for n in "abcd"
    ]
    jobs = sorted(jobs + [(n, "battery", w) for n in "bc" for w in (1.0, P_MIN)])
    results = pool.map(
        closed_loop, *zip(*((SCENARIOS[n][1], m, w) for n, m, w in jobs), strict=True)
    )
    for (name, model, start_at), r in zip(jobs, results, strict=True):
        lines.append(
            f"| {name} | {model} | {start_at:.0f} | {r['kwh']:.1f} | {r['soc']:.1%} | {r['low']} "
            f"| {r['failed']} | {r['house']:.0%} | {r['cost']:.2f} |"
        )
        print(lines[-1], flush=True)

    lines += ["", "## Warnings and errors EMHASS logged", "", *notes, ""]
    (HERE / "results.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")
    print("\n".join(notes))


if __name__ == "__main__":
    # Only runs whose solve time is not reported go to the pool.
    with ProcessPoolExecutor(4, initializer=_one_thread) as workers:
        main(workers)
