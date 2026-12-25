"""Two pictures of the whole house for people and agents: is flexd working, and what
happens in the next hours. Read only; flexd.actions offers both."""

from datetime import datetime, timedelta

from flexd.emhass_driver import TokenProblem
from flexd.plan_check import OFF_BELOW_W
from flexd.scheduler import Outdated

AHEAD = timedelta(hours=24)

# code: what is wrong, what to do about it
PROBLEMS = {
    "down": (
        "EMHASS cannot be reached, so there are no new plans.",
        "Check that EMHASS is running and that emhass_url is its address.",
    ),
    "token": (
        "EMHASS does not accept flexd's token.",
        "Set the value of EMHASS_API_TOKEN as FLEXD_EMHASS_TOKEN and restart flexd.",
    ),
    "rejected": (
        "EMHASS found no plan that flexd can use.",
        "The details name the reason. flexd tries again at the next step.",
    ),
    "stale_inputs": (
        "The forecasts for the plan are missing or out of date.",
        "Look at whatever writes the forecast document (runtime_params_provider).",
    ),
    "stale": (
        "The last plan is too old to be used.",
        "Plan now. If it stays like this, look at flexd's log.",
    ),
}


def problem(state: str, scheduler) -> dict | None:
    """What somebody has to look at, None when nothing. "no-run" is a flexd that has just
    started, "skipped" one that nobody asked for anything."""
    error, reason = scheduler.last_error, scheduler.last_reason
    if state in ("ok", "skipped") and (error := scheduler.planner.unanswered):
        # the cycle went well, but without the machines that wait for a time
        state, reason = "rejected", str(error) or "EMHASS took too long"
    if state == "rejected" and isinstance(error, TokenProblem):
        state = "token"
    if state not in PROBLEMS or (state == "rejected" and isinstance(error, Outdated)):
        return None
    text, fix = PROBLEMS[state]
    return {"code": state, "text": text, "fix": fix, "details": reason}


def blocks(
    steps, start: datetime, end: datetime, *, same_power: bool = False
) -> list[tuple]:
    """The steps (start, end, watts) with power inside [start, end). Adjacent ones are
    joined, with their mean power; with `same_power` only those of equal power."""
    out: list[tuple] = []
    for a, b, watts in steps:
        a, b = max(a, start), min(b, end)
        if watts < OFF_BELOW_W or a >= b:
            continue
        joins = bool(out) and out[-1][1] == a
        if joins and not (same_power and abs(out[-1][2] - watts) >= 1):
            first, _, before = out.pop()
            watts = (before * (a - first) + watts * (b - a)) / (b - first)
            a = first
        out.append((a, b, watts))
    return out


def shown_blocks(steps, start: datetime, end: datetime, iso, **how) -> list[dict]:
    return [
        {"start": iso(a), "end": iso(b), "mean_w": round(watts)}
        for a, b, watts in blocks(steps, start, end, **how)
    ]


def timeline(
    needs: list[dict], names: dict[str, str], view, fixed_loads: int, now: datetime, iso
) -> dict:
    """`needs` as clients see them; a machine's suggestion outlives its plan while it is
    still possible (flexd.joint). Of demands, fixed loads and prices only what is in
    force: a plan that is too old says nothing."""
    end = now + AHEAD
    rows = []

    def add(kind: str, id: str, name: str, steps, **more) -> None:
        found = shown_blocks(steps, now, end, iso)
        rows.append({"kind": kind, "id": id, "name": name, **more, "blocks": found})

    for need in needs:
        steps = []
        if need["device"] is None:
            due = datetime.fromisoformat(need["ready_by"])
            if view.usable(now) and not need["pending"]:
                steps = [
                    (a, min(b, due), watts)
                    for a, b, watts, _ in view.intervals(need["id"])
                ]
            add("energy", need["id"], need["id"], steps)
        elif need["start_at"]:
            run = map(datetime.fromisoformat, (need["start_at"], need["ready_at"]))
            steps = [(*run, need["requirement"]["mean_w"])]
            name = names.get(need["device"], need["device"])
            add("machine", need["device"], name, steps)
    for n in range(fixed_loads if view.usable(now) else 0):
        steps = view.column(f"P_deferrable{n}", now)
        add("fixed", f"fixed-{n}", f"fixed load {n + 1}", steps, number=n + 1)
    price: list[dict] = []
    for a, b, value in view.column("unit_load_cost", now):
        if b <= now or a >= end:
            continue
        until = iso(min(b, end))
        if price and price[-1]["value"] == value:
            price[-1]["end"] = until
        else:
            price.append({"start": iso(max(a, now)), "end": until, "value": value})
    return {"from": iso(now), "to": iso(end), "rows": rows, "price": price}
