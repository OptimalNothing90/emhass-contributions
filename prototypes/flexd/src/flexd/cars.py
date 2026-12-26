"""The cars of the house, for people and agents: what each still needs by when, what the
plan has for it, and whether that is enough. Read only; flexd.actions offers it.

A car is a demand of type `ev`. evcc's cars (flexd.transports.evcc_optimizer) bring more:
a name, their charge and power, as evcc measured them at its last call."""

from datetime import datetime, timedelta
from math import ceil

from flexd.explain import mean_price, priced, run_cost
from flexd.localtime import is_quiet
from flexd.models import FORCED, Demand
from flexd.overview import shown_blocks
from flexd.plan_view import overlap_wh

BY_HAND = "household"  # the source of cars entered on the page or by an agent
EVCC = "evcc"
HOUR = timedelta(hours=1)


def car_of(demand: Demand) -> str:
    """Known without a word of evcc's: after a restart it is silent for some minutes."""
    if demand.source == EVCC:
        return demand.id.removesuffix(FORCED)
    return demand.reserve_of or demand.id


def by_car(demands: list[Demand]) -> dict[str, list[Demand]]:
    found: dict[str, list[Demand]] = {}
    for demand in demands:
        if demand.type == "ev":
            found.setdefault(car_of(demand), []).append(demand)
    return found


def charging(view, demands: list[Demand], now: datetime) -> list[tuple]:
    """(start, end, watts) of one car in the plan in force."""
    if not view.usable(now):
        return []
    total: dict[datetime, tuple] = {}
    for d in demands:
        for a, b, watts, _ in view.intervals(d.id):
            if (b := min(b, d.deadline)) > a:
                until, before = total.get(a, (b, 0.0))
                total[a] = max(until, b), before + watts
    return [(a, b, watts) for a, (b, watts) in sorted(total.items())]


def _costs(steps, view, goal: Demand | None, energy_wh: float, due, now) -> dict:
    """What this charging costs, and, with a `goal`, what the same energy would cost from
    now on at full power, when there is time for it."""
    records, others = view.records(), []
    if not priced(records):
        return {}
    drawn = {a: (b, w) for a, b, w in steps}
    begins = [datetime.fromisoformat(r["timestamp"]) for r in records]
    ends = [*begins[1:], begins[-1] + view.timestep]
    planned, at_once, left = [], [], energy_wh
    opens = max(now, goal and goal.window_start or now)
    for k, (record, a, b) in enumerate(zip(records, begins, ends)):
        until, w = drawn.get(a, (a, 0.0))
        others.append(record["P_grid"] - w)
        b = min(b, due)
        if w and until > now:
            planned.append((k, w, (until - max(a, now)) / HOUR))
        if goal and left > 0 and b > opens and not is_quiet(goal.quiet, a, b):
            hours = min((b - max(a, opens)) / HOUR, left / goal.nominal_power_w)
            at_once.append((k, goal.nominal_power_w, hours))
            left -= goal.nominal_power_w * hours
    if not planned:
        return {}
    found = {"planned": run_cost(planned, records, others)}
    if at_once and left < 1:
        found["at_once"] = run_cost(at_once, records, others)
    return found | {"mean_price": mean_price(records)}


def _planned(demands: list[Demand], goal, watts: list[float], view, now, iso) -> dict:
    """What the plan has for the car from now on. `watts`: what each demand may draw."""
    steps = charging(view, demands, now)
    end = max((b for _, b, _ in steps), default=now)
    energy = overlap_wh(steps, now, end)
    missing = view.shortfall_wh(goal) if goal else None
    # what evcc charges anyway needs no comparison: it begins at once
    alone = goal if len(demands) == 1 else None
    due = max(d.deadline for d in demands)
    return {
        "now_w": round(sum(watts)),
        "energy_wh": round(energy),
        "blocks": shown_blocks(steps, now, end, iso),
        "missing_wh": None if missing is None else ceil(missing),
        "costs": _costs(steps, view, alone, energy, due, now),
    }


def _state(car: dict, pending: bool) -> str:
    reading, goal, plan = car["reading"], car["goal"], car["plan"]
    if reading and reading["old"]:
        return "silent"
    if car["connected"] is False:
        return "away"
    if reading and reading["charging"]:
        return "charging"
    if pending:
        return "planning"
    if plan and plan["blocks"]:
        return "due" if plan["now_w"] else "planned"
    if goal is None:
        return "no_goal"
    return "later" if goal.get("later_wh") else "no_plan"


def _verdict(goal: dict | None, plan: dict | None) -> dict:
    """Is the plan enough for the goal, and from when on; None when nobody knows."""
    short = goal.pop("short_wh", None) if goal else None  # EMHASS was not asked
    if plan and short is not None:
        plan["missing_wh"] = short
    if not goal or not plan or plan["missing_wh"] is None:
        return {"reaches_goal": None, "reached_at": None}
    enough = not plan["missing_wh"] and not goal.get("later_wh")
    # evcc may go on charging after the goal
    due = goal["ready_by"]
    ends = [min(b["end"], due, key=datetime.fromisoformat) for b in plan["blocks"]]
    before = [end for b, end in zip(plan["blocks"], ends) if b["start"] != end]
    return {"reaches_goal": enough, "reached_at": max(before) if enough else None}


def cars(demands: list[Demand], reported: list[dict], view, setpoint, now, iso):
    """`reported`: what evcc said about its cars (EvccOptimizer.cars). `reading` is
    measured, `plan` is EMHASS's. States: "away" (not plugged in), "silent" (evcc has
    stopped asking), "charging" (measured), "due" (the plan charges now), "planned",
    "planning", "later" (the goal lies behind the plan's end), "no_plan", "no_goal"."""
    of, out = by_car(demands), []
    # a page draws anew when something changes, and a second is no news
    minute = now.replace(second=0, microsecond=0)
    entries = {c["id"]: c for c in reported}
    for car_id in [*entries, *(i for i in of if i not in entries)]:
        entry = entries.get(car_id, {})
        mine = of.get(car_id, []) if entry.pop("is_planned", True) else []
        goal = next((d for d in mine if d.course_w is None), None)
        source = mine[0].source if mine else EVCC
        reserve = sum(d.energy_target_wh for d in mine if d.reserve_of)
        car = {
            "id": car_id,
            "name": (goal and goal.name) or car_id,
            "source": source,
            "editable": source == BY_HAND,
            "connected": None,
            "reading": None,
            "goal": goal
            and {
                "energy_wh": round(goal.energy_target_wh + reserve),
                # of a car entered here: charged at once
                "reserve_wh": round(reserve) or None,
                "ready_by": iso(goal.deadline),
                "not_before": iso(goal.window_start),
                "min_w": goal.p_min_w,
                "max_w": goal.nominal_power_w,
            },
        } | entry
        values = [setpoint(d.id, now)[0] for d in mine]
        pending = None in values
        car["plan"] = None
        if mine and not pending and view.usable(now):
            watts = [v.setpoint_w for v in values]
            car["plan"] = _planned(mine, goal, watts, view, minute, iso)
        car |= _verdict(car["goal"], car["plan"])
        car["state"] = _state(car, pending)
        out.append(car)
    return out
