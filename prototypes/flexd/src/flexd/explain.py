"""Why a machine has the time it has: what a run costs there and elsewhere, read from the
plan in force. Costs come from the same prices and forecasts EMHASS planned with. A house
battery reacts to a run in ways these sums do not see, so they are approximate."""

from datetime import datetime, timedelta

from flexd.joint import COST_COLUMNS
from flexd.models import is_number
from flexd.needs import ProgramNeed


SAME = 0.005  # in the currency of the prices


def priced(records: list[dict]) -> bool:
    """Does the plan say what a run would cost?"""
    return bool(records) and all(
        is_number(r.get(c)) for r in records for c in COST_COLUMNS
    )


def mean_price(records: list[dict]) -> float:
    return round(sum(r["unit_load_cost"] for r in records) / len(records), 3)


def run_cost(draws, records: list[dict], grid: list[float]) -> dict:
    """What it costs to draw this: (record, watts, hours) each, in a house that takes
    `grid` from the net without it. `sun_share`: the part that would otherwise go to the
    grid; it costs what the grid would have paid."""
    cost = buying = surplus = energy = 0.0
    for k, watts, hours in draws:
        buy, sell = records[k]["unit_load_cost"], records[k]["unit_prod_price"]
        from_sun = min(watts, max(0.0, -grid[k]))
        cost += (from_sun * sell + (watts - from_sun) * buy) * hours
        buying += watts * buy * hours
        surplus += from_sun * hours
        energy += watts * hours
    run = {"cost": round(cost / 1000, 3), "price": round(buying / energy, 3)}
    share = round(surplus / energy, 2)
    return run | ({"sun_share": share} if share else {})


def run_costs(
    need: ProgramNeed,
    *,
    start: datetime | None,
    shown: str | None,
    latest: str | None = None,
    records: list[dict],
    step: timedelta,
    now: datetime,
) -> dict[str, dict]:
    """What one run costs at the time `shown` (`planned`), `now`, at the `latest` start and
    at every full hour (`by_start`), in the currency of the prices. `sun_share` is the
    part of its energy that would otherwise go to the grid, `price` what a kWh costs
    then and `mean_price` what it costs over the whole plan. `same_cost`: from when until
    when a start costs as much as the planned one. What the plan does not cover is missing. `start` is where the plan in `records` has the run, if it has it."""
    if not priced(records):
        return {}
    begins = datetime.fromisoformat(records[0]["timestamp"])
    grid = [r["P_grid"] for r in records]
    if start is not None:
        for k, watts in need.program.draws(start, begins, step).items():
            if 0 <= k < len(grid):
                grid[k] -= watts  # the house without this run

    def run_at(at: datetime | None) -> dict | None:
        draws = need.program.draws(at, begins, step) if at else {}
        if not draws or min(draws) < 0 or max(draws) >= len(grid):
            return None
        hours = step / timedelta(hours=1)
        return run_cost([(k, w, hours) for k, w in draws.items()], records, grid)

    hour = now.replace(minute=0, second=0, microsecond=0)
    hours = [hour + timedelta(hours=n) for n in range(1, 25)]
    by_start = {
        t: run["cost"] for t in hours if need.may_start(t) and (run := run_at(t))
    }
    soonest = max(now, begins)  # a plan can begin a few minutes from now
    starts = {
        "planned": None if shown is None else datetime.fromisoformat(shown),
        "now": soonest if soonest - now < step else None,
        "latest": latest and datetime.fromisoformat(latest),
    }
    found = {name: run for name, at in starts.items() if (run := run_at(at))}
    if not found:
        return {}
    if "planned" in found:
        # a machine's own delay has hours or halves: how far the start may slip
        cost, edges = found["planned"]["cost"], {}
        for name, by in (("from", -step), ("until", step)):
            at = starts["planned"]
            while (
                need.may_start(at + by)
                and at + by >= soonest
                and (run := run_at(at + by))
                and abs(run["cost"] - cost) <= SAME
            ):
                at += by
            edges[name] = at
        if edges["from"] < edges["until"]:
            found["same_cost"] = edges
    found["mean_price"] = mean_price(records)
    return found | ({"by_start": by_start} if by_start else {})


def reasons(need: dict, costs: dict, limits: list[dict]) -> list[str]:
    """`need` as clients see it. The most telling sentence first."""
    said = [need["reason"]] if need["reason"] else []
    planned, at_once = costs.get("planned"), costs.get("now")
    if planned:
        said.append(f"One run at this time costs about {planned['cost']:.2f}")
        if at_once and at_once != planned:
            said[-1] += f"; started now it would cost about {at_once['cost']:.2f}"
        if planned.get("sun_share", 0) >= 0.1:
            said.append(
                f"{planned['sun_share']:.0%} of its energy is sun the house has left over"
            )
        else:
            said.append(
                f"A kWh costs {planned['price']:.2f} then and {costs['mean_price']:.2f} "
                "on average over the plan"
            )
    if same := costs.get("same_cost"):
        said.append(
            f"Every start from {same['from']} to {same['until']} costs the same"
        )
    name = need["program"]
    this = next((p for p in need["programs"] if p["program"] == name), need)
    others = [p for p in need["programs"] if p["program"] != name]
    if this["latest_start"]:
        said.append(
            f"To be ready by {need['ready_by']} it has to start by {this['latest_start']}"
        )
    for other in others if need["state"] == "open" else ():
        said.append(f"{other['program']} has to start by {other['latest_start']}")
        if other["extra_cost"] is not None:
            said[-1] += (
                f"; at {other['start_at']} the house would pay "
                f"{other['extra_cost']:.2f} more"
            )
    if need["waits_for"]:
        said.insert(
            0,
            f"It waits for {need['waits_for']}: the time holds when that is done by then "
            "and the machine is loaded",
        )
    for limit in limits:
        others = ", ".join(limit["with"]) or "nobody"
        if limit["one_at_a_time"]:
            said.append(f"It never runs at the same time as {others}")
        if limit["max_power_w"] is None:
            continue
        said.append(
            f"It shares the limit {limit['id']} ({limit['max_power_w']:.0f} W) with "
            f"{others}"
        )
    if need["estimate"]:
        said.append("Its program is an estimate, so are cost and power")
    return said
