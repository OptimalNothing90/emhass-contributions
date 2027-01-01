"""Two pictures of the whole house for people and agents: is flexd working, and what
happens in the next hours. Read only; flexd.actions offers both."""

from datetime import datetime, timedelta

from flexd import storage
from flexd.emhass_driver import TokenProblem
from flexd.plan_check import OFF_BELOW_W
from flexd.scheduler import Outdated
from flexd.words import TEXT

AHEAD = timedelta(hours=24)

# code: what is wrong, what to do about it
CODES = "down", "token", "rejected", "stale_inputs", "caller", "stale", "disk", "car"
PROBLEMS = {c: (TEXT["en"][f"text_{c}"], TEXT["en"][f"fix_{c}"]) for c in CODES}


def problem(
    state: str, scheduler, evcc: dict | None = None, token_problem: str | None = None
) -> dict | None:
    """What somebody has to look at, None when nothing. "no-run" is a flexd that has just
    started, "skipped" one that nobody asked for anything. `evcc`: what it was told last;
    the house can have a plan and the car none."""
    error, reason = scheduler.last_error, scheduler.last_reason
    if state in ("ok", "skipped") and (error := scheduler.planner.unanswered):
        # the cycle went well, but without the machines that wait for a time
        state, reason = "rejected", str(error) or "EMHASS took too long"
    elif state in ("ok", "skipped") and (unmet := scheduler.unmet).runs:
        without = ", ".join(sorted(unmet.runs))
        state, reason = "rejected", f"planned without {without}: {unmet.why}"
    if token_problem and state != "down":
        state, reason = "token", token_problem
    elif state == "rejected" and isinstance(error, TokenProblem):
        state = "token"
    if state == "stale_inputs" and scheduler.follows:
        state = "caller"
    if state == "rejected" and isinstance(error, Outdated):
        state = "ok"  # it is planning again already
    if state not in PROBLEMS and storage.problem:
        state, reason = "disk", storage.problem
    if state not in PROBLEMS and evcc and evcc["problem"]:
        state, reason = "car", evcc["problem"]
    if state not in PROBLEMS:
        return None
    text, fix = PROBLEMS[state]
    return {"code": state, "text": text, "fix": fix, "details": reason}


def blocks(steps, start: datetime, end: datetime) -> list[tuple]:
    """The steps (start, end, watts) with power inside [start, end). Adjacent ones are
    joined, with their mean power."""
    out: list[tuple] = []
    for a, b, watts in steps:
        a, b = max(a, start), min(b, end)
        if watts < OFF_BELOW_W or a >= b:
            continue
        if out and out[-1][1] == a:
            first, _, before = out.pop()
            watts = (before * (a - first) + watts * (b - a)) / (b - first)
            a = first
        out.append((a, b, watts))
    return out


def shown_blocks(steps, start: datetime, end: datetime, iso) -> list[dict]:
    return [
        {"start": iso(a), "end": iso(b), "mean_w": round(watts)}
        for a, b, watts in blocks(steps, start, end)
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
    entry for it. `charge`: one list for each battery, percent at the end of a step.
    `loads`: one for each that EMHASS plans without flexd, by its number."""

    def whole(column: str) -> list[tuple]:
        return [(a, b, round(w)) for a, b, w in view.column(column, now)]

    flows = {}
    for name, column in FLOWS.items():
        steps = whole(column)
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
    loads = [
        _course(whole(f"P_deferrable{n}"), now, iso)
        for n in range(view.loads if flows else 0)
    ]
    return flows | {k: v for k, v in (("charge", charge), ("loads", loads)) if v}


def _value(course: list[dict], now: datetime):
    """None in a gap: a plan can begin a few minutes from now."""
    if course and datetime.fromisoformat(course[0]["start"]) <= now:
        return course[0]["value"]
    return None


def _at_now(flows: dict, now: datetime) -> dict:
    """The values of _flows() at this moment; empty without a plan."""
    found = {f"{k}_w": _value(flows[k], now) for k in FLOWS if k in flows}
    found = {k: watts for k, watts in found.items() if watts is not None}
    if not found:
        return {}
    charge = flows.get("charge", []) if "battery_w" in found else []
    return found | {
        "charge": [points[0] for points in charge if points],
        "loads": [_value(course, now) or 0 for course in flows.get("loads", [])],
    }


def house_values(view, now: datetime) -> dict[str, int]:
    """What at_the_moment() says about the house, under one name for each value."""
    found = _at_now(_flows(view, now, datetime.isoformat), now)
    charge, loads = found.pop("charge", []), found.pop("loads", [])
    for k, point in enumerate(charge):
        found["charge_pct" if len(charge) == 1 else f"charge_{k}_pct"] = point["pct"]
    return found | {f"load_{n}_w": watts for n, watts in enumerate(loads)}


def at_the_moment(picture: dict, now: datetime) -> dict | None:
    """The first values of a timeline and what begins next; None without a plan."""
    flows = _at_now(picture["flows"], now)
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
        **({"charge": []} | flows),
        "price": _value(picture["price"], now),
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
            # what is drawn begins now at the earliest, and may go on for longer
            more = {"since": need["start_at"], "latest_end": need["latest_end"]}
            more["no_end"] = need["requirement"]["origin"] == "unknown"
            add("machine", need["device"], name, steps, **more)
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
