"""What if: a demand, or another start of a machine, tried out in dry runs. Nothing here
changes the plan or writes a file; the scheduler asks (Scheduler.imagine)."""

from datetime import datetime, timedelta

from flexd.emhass_driver import NoSolution
from flexd.models import Demand
from flexd.needs import JUST_NOW, ProgramNeed, State
from flexd.overview import shown_blocks
from flexd.plan_view import missing_wh
from flexd.scheduler import Imagined

OTHER_STARTS = 3
APART = timedelta(hours=1)  # a person sees no choice between 14:00 and 14:15


def slots(plan: Imagined, demand_id: str, iso) -> list[dict]:
    steps = plan.steps(demand_id)
    return shown_blocks(steps, steps[0][0], steps[-1][1], iso, same_power=True)


def extra_cost(before: Imagined | NoSolution, after: Imagined) -> float | None:
    """What the house pays more; None when there is nothing to compare with."""
    if isinstance(before, NoSolution):
        return None
    return round(after.cost - before.cost, 3)


def moved(
    before: Imagined, after: Imagined, house: list[ProgramNeed], iso
) -> list[dict]:
    """Demands with other slots and machines with another start."""
    out = []
    for demand_id in before.mapping.keys() & after.mapping.keys():
        was, now = (slots(plan, demand_id, iso) for plan in (before, after))
        if was != now:
            out.append({"id": demand_id, "before": was, "after": now})
    for need in house:
        if need.state is not State.OPEN:
            continue
        was, now = (plan.schedule.start_of(need.id) for plan in (before, after))
        if was != now:
            entry = {"id": need.id, "device": need.device}
            entry |= {"before": iso(was), "after": iso(now)}
            if now is None:
                entry["reason"] = after.schedule.reasons.get(need.id)
            out.append(entry)
    return sorted(out, key=lambda m: m["id"])


def with_demand(demand: Demand, before, after, house: list[ProgramNeed], iso) -> dict:
    """The answer for one more demand. `before` and `after`: plans, or why there is
    none."""
    if isinstance(after, NoSolution):
        return {"fits": False, "reason": str(after)}
    planned = sum(
        watts * ((b - a) / timedelta(hours=1)) for a, b, watts in after.steps(demand.id)
    )
    wanted = demand.energy_target_wh
    answer = {
        "fits": not missing_wh(wanted, planned, demand.nominal_power_w),
        "slots": slots(after, demand.id, iso),
    }
    if not answer["fits"]:
        ends = min(demand.deadline, after.steps(demand.id)[-1][1])
        answer["reason"] = (
            f"{planned:.0f} of {wanted:.0f} Wh have a place until {iso(ends)}; that is "
            "its deadline or as far as EMHASS plans"
        )
    cost = extra_cost(before, after)
    moves = [] if cost is None else moved(before, after, house, iso)
    return answer | {"extra_cost": cost, "moved": moves}


def other_starts(
    by_start: dict[datetime, float], taken: datetime | None, now: datetime
) -> list[datetime]:
    """The cheapest full hours, each at least an hour from the others, and now."""
    found = [] if taken and taken - now < JUST_NOW else [now]
    near = [t for t in (taken, now) if t]
    for at in sorted(by_start, key=by_start.__getitem__):
        if len(found) > OTHER_STARTS:
            break
        if at > now and all(abs(at - other) >= APART for other in near):
            found.append(at)
            near.append(at)
    return sorted(found)
