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
    "car": (
        "evcc gets no plan for its cars, and charges them as it does without flexd.",
        "The details name the reason, and docs/evcc.md says what to do about it.",
    ),
}


def problem(state: str, scheduler, evcc: dict | None = None) -> dict | None:
    """What somebody has to look at, None when nothing. "no-run" is a flexd that has just
    started, "skipped" one that nobody asked for anything. `evcc`: what it was told last;
    the house can have a plan and the car none."""
    error, reason = scheduler.last_error, scheduler.last_reason
    if state in ("ok", "skipped") and (error := scheduler.planner.unanswered):
        # the cycle went well, but without the machines that wait for a time
        state, reason = "rejected", str(error) or "EMHASS took too long"
    if state == "rejected" and isinstance(error, TokenProblem):
        state = "token"
    if state not in PROBLEMS and evcc and evcc["problem"]:
        state, reason = "car", evcc["problem"]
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


# EMHASS's columns for the house. Positive is what the grid or the battery gives.
FLOWS = {"sun": "P_PV", "house": "P_Load", "battery": "P_batt", "grid": "P_grid"}


def _course(steps, now: datetime, iso) -> list[dict]:
    """A value over time, equal neighbours joined."""
    out: list[dict] = []
    for a, b, value in steps:
        if b <= now or a >= now + AHEAD:
            continue
        until = iso(min(b, now + AHEAD))
        if out and out[-1]["value"] == value:
            out[-1]["end"] = until
        else:
            out.append({"start": iso(max(a, now)), "end": until, "value": value})
    return out


def _flows(view, now: datetime, iso) -> dict:
    """What the plan says about the house itself. A house without sun or battery has no
    entry for it. `charge`: one list for each battery, percent at the end of a step."""
    flows = {}
    for name, column in FLOWS.items():
        steps = [(a, b, round(w)) for a, b, w in view.column(column, now)]
        if steps and (name != "sun" or any(w for _, _, w in steps)):
            flows[name] = _course(steps, now, iso)
    batteries, k = [view.column("SOC_opt", now)], 0
    while steps := view.column(f"SOC_opt_{k}", now):
        batteries.append(steps)
        k += 1
    charge = [
        [
            {"at": iso(b), "pct": round(100 * v)}
            for _, b, v in steps
            if now < b <= now + AHEAD
        ]
        for steps in batteries
        if steps
    ]
    return flows | ({"charge": charge} if charge else {})


def at_the_moment(picture: dict, now: datetime) -> dict | None:
    """The first values of a timeline and what begins next; None without a plan."""

    def value(course: list[dict]):
        """None in a gap: a plan can begin a few minutes from now."""
        if course and datetime.fromisoformat(course[0]["start"]) <= now:
            return course[0]["value"]
        return None

    flows = {k: value(v) for k, v in picture["flows"].items() if k in FLOWS}
    flows = {k: watts for k, watts in flows.items() if watts is not None}
    charge = picture["flows"].get("charge", []) if "battery" in flows else []
    starts = [
        (datetime.fromisoformat(b["start"]), b["start"], row)
        for row in picture["rows"]
        for b in row["blocks"]
        if datetime.fromisoformat(b["start"]) > now
    ]
    soon = min(starts, key=lambda s: s[0], default=None)
    if not flows and not soon:
        return None
    begins = soon and {k: soon[2][k] for k in ("id", "name", "number") if k in soon[2]}
    return {
        **{f"{name}_w": watts for name, watts in flows.items()},
        "charge": [points[0] for points in charge if points],
        "price": value(picture["price"]),
        "next": soon and {"at": soon[1]} | begins,
    }


def timeline(
    needs: list[dict],
    names: dict[str, str],
    cars: list[dict],
    view,
    fixed_loads: list[str],
    now: datetime,
    iso,
) -> dict:
    """`needs` as clients see them; a machine's suggestion outlives its plan while it is
    still possible (flexd.joint). Of demands, fixed loads, flows and prices only what is
    in force: a plan that is too old says nothing. `cars`: see flexd.cars;
    `fixed_loads`: their names, where they have one."""
    end = now + AHEAD
    rows = []

    def add(kind: str, id: str, name: str, steps, **more) -> None:
        found = shown_blocks(steps, now, end, iso)
        rows.append({"kind": kind, "id": id, "name": name, **more, "blocks": found})

    for car in cars:
        if car["goal"] or car["plan"]:
            blocks = car["plan"]["blocks"] if car["plan"] else []
            when = [map(datetime.fromisoformat, (b["start"], b["end"])) for b in blocks]
            steps = [(*run, b["mean_w"]) for run, b in zip(when, blocks)]
            add("energy", car["id"], car["name"], steps)
    for need in needs:
        steps = []
        if need["device"] is None and need["type"] == "ev":
            continue
        if need["device"] is None:
            due = datetime.fromisoformat(need["ready_by"])
            if view.usable(now) and not need["pending"]:
                steps = [
                    (a, min(b, due), watts)
                    for a, b, watts, _ in view.intervals(need["id"])
                ]
            add("energy", need["id"], need["name"] or need["id"], steps)
        elif need["start_at"]:
            start = datetime.fromisoformat(need["start_at"])
            # as planned: nobody may know when it is ready
            lasts = timedelta(minutes=need["requirement"]["duration_min"])
            steps = [(start, start + lasts, need["requirement"]["mean_w"])]
            name = names.get(need["device"], need["device"])
            add("machine", need["device"], name, steps)
    for n, name in enumerate(fixed_loads if view.usable(now) else []):
        steps = view.column(f"P_deferrable{n}", now)
        # the number is for whoever has to translate the name
        number = {} if name else {"number": n + 1}
        add("fixed", f"fixed-{n}", name or f"fixed load {n + 1}", steps, **number)
    return {
        "from": iso(now),
        "to": iso(end),
        "rows": rows,
        "flows": _flows(view, now, iso),
        "price": _course(view.column("unit_load_cost", now), now, iso),
    }
