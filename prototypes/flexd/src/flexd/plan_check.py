"""Is a plan the answer to what flexd asked, and can the devices follow it?

EMHASS says "ok" to more than that: to a plan for another step of the clock, and to one
from a second solve without the on/off rules, when the first found nothing.
"""

from collections.abc import Sequence as Many
from datetime import datetime, timedelta

from flexd.aggregator import FLOOR_W, PowerGroup, Sequence
from flexd.emhass_driver import (
    DEGRADED,
    SOUND,
    NoSolution,
    PlanRejected,
    solver_status,
)
from flexd.models import is_number


class PlanStructureError(PlanRejected):
    """The plan does not match the payload flexd submitted."""


class PlanStartMoved(PlanRejected):
    """The plan begins at another step than the payload assumed: the request crossed a
    rounding boundary, or ts_round differs from EMHASS's. Every window in the payload is
    off by the difference, so the answer is to solve again, never to adopt."""


OFF_BELOW_W = 1.0  # what a solver leaves behind is not a device that runs


def verify_plan_structure(
    plan: dict,
    mapping: dict,
    timestep: timedelta,
    anchor: datetime | None = None,
) -> None:
    """Reject what would later read as 0, shift every window or run a device at a power it
    does not have. Every record is looked at; the slots of fixed loads are EMHASS's
    business. PlanStartMoved when record 0 is not on `anchor` (the mapping's when not
    given; it has none without demands)."""
    records = plan.get("plan")
    if not isinstance(records, list) or not records:
        raise PlanStructureError("plan carries no records for the submitted loads")
    keys = {f"P_deferrable{e['slot']}": (i, e) for i, e in mapping.items()}
    previous: datetime | None = None
    for i, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise PlanStructureError(f"plan record {i} is not an object")
        try:
            ts = datetime.fromisoformat(rec["timestamp"])
        except (KeyError, TypeError, ValueError) as exc:
            raise PlanStructureError(
                f"plan record {i} has no parseable timestamp: {exc!r}"
            ) from exc
        if ts.tzinfo is None:
            raise PlanStructureError(f"plan record {i} timestamp is not tz-aware")
        if previous is not None and ts - previous != timestep:
            raise PlanStructureError(
                f"plan step {ts - previous} between records {i - 1} and {i} differs "
                f"from the configured timestep {timestep}"
            )
        previous = ts
        for key in keys:
            if key not in rec:
                raise PlanStructureError(
                    f"plan record {i} lacks {key}; {len(mapping)} demands were submitted"
                )
            value = rec[key]
            if not is_number(value):
                raise PlanStructureError(
                    f"plan record {i} {key} is {value!r}, not a finite number"
                )
            demand_id, entry = keys[key]
            nominal, least = entry.get("nominal_power_w"), entry.get("min_power_w")
            if nominal is None or least is None:
                continue  # adopted by an earlier version
            if not can_draw(value, nominal, least):
                raise PlanStructureError(
                    f"plan record {i} runs {demand_id} at {value:.0f} W; it can only "
                    f"run at {least:.0f} to {nominal:.0f} W. EMHASS drops the on/off "
                    "rules when it finds no other plan"
                )
    anchors = {e.get("anchor") for e in mapping.values()} - {None}
    if anchor is None and anchors:
        anchor = datetime.fromisoformat(anchors.pop())
    if anchor is not None:
        first = datetime.fromisoformat(records[0]["timestamp"])
        if first != anchor:
            raise PlanStartMoved(
                f"plan starts at {records[0]['timestamp']}, payload was anchored at "
                f"{anchor.isoformat()}; check ts_round against EMHASS's method_ts_round"
            )


def can_draw(watts: float, nominal: float, least: float) -> bool:
    """A solver is not exact: one percent of the most it draws."""
    slack = 0.01 * nominal
    return watts < OFF_BELOW_W or least - slack <= watts <= nominal + slack


def check_solution(
    records: list[dict],
    payload: dict,
    mapping: dict,
    sequences: list[Sequence],
    groups: list[PowerGroup],
    step: timedelta,
    anchor: datetime,
) -> dict[str, int]:
    """The first step of every program in a dry run or a live plan. A program that may be
    left out and was is not in the result.

    NoSolution when a rule is broken although EMHASS calls the result good; PlanRejected
    when the answer is none, so that nothing follows from it."""
    status = solver_status(records)
    if status not in SOUND | DEGRADED:
        answer = NoSolution if status == "Infeasible" else PlanRejected
        raise answer(f"EMHASS has no plan (optim_status {status or 'missing'})")
    if len(records) != payload["prediction_horizon"]:
        raise PlanRejected(
            f"EMHASS planned {len(records)} of {payload['prediction_horizon']} steps; "
            "its forecasts are shorter than horizon_steps"
        )
    first = payload["number_of_deferrable_loads"] - len(sequences)
    slots = {f"program {k}": {"slot": first + k} for k in range(len(sequences))}
    try:
        verify_plan_structure({"plan": records}, slots | mapping, step, anchor=anchor)
    except PlanStructureError as exc:
        if status in DEGRADED:  # a demand at a power it cannot run at
            raise NoSolution(str(exc)) from exc
        raise
    check_on_off(records, payload, mapping)
    watts = {
        q.id: [rec[f"P_deferrable{first + i}"] for rec in records]
        for i, q in enumerate(sequences)
    }
    found = {}
    for seq in sequences:
        if seq.reward and max(watts[seq.id]) < OFF_BELOW_W / 2:
            continue
        found[seq.id] = _find_start(watts[seq.id], seq.id, seq.sent, seq.starts)
    check_groups(records, mapping, groups, sequences, watts)
    return found


def check_groups(
    records: list[dict],
    mapping: dict,
    groups: list[PowerGroup],
    sequences: Many[Sequence],
    watts: dict[str, list[float]],
) -> None:
    """NoSolution when the members of a group draw more than they may together. `watts`:
    what the programs draw."""
    drawing = [*watts.items()]
    for demand_id, entry in mapping.items():
        column = f"P_deferrable{entry['slot']}"
        real = [rec[column] if rec[column] >= OFF_BELOW_W else 0.0 for rec in records]
        drawing.append((demand_id, real))
    for group in (g.with_floor(sequences) for g in groups):
        members = [w for i, w in drawing if i in group.members]
        for k, drawn in enumerate(zip(*members, strict=True)):
            if group.is_exceeded(sum(drawn), k):
                raise NoSolution(f"{group.id} would draw {sum(drawn):.0f} W")
        machines = [w for i, w in watts.items() if i in group.members]
        for drawn in zip(*machines, strict=True) if group.one_at_a_time else ():
            if sum(w >= FLOOR_W / 2 for w in drawn) > 1:
                raise NoSolution(f"two of {group.id} would run at a time")


def _find_start(
    column: list[float], name: str, powers: list[float], starts: Many[int]
) -> int:
    """The one place where the whole profile matches. NoSolution when the program was
    split, stretched or put where it must not run."""

    def off_by(k: int) -> float:
        placed = [0.0] * len(column)
        placed[k : k + len(powers)] = powers
        return max(abs(a - b) for a, b in zip(column, placed, strict=True))

    k = min(starts, key=off_by)
    if off_by(k) > OFF_BELOW_W / 2:
        raise NoSolution(f"EMHASS did not run {name} in one piece where it may run")
    return k


def check_on_off(records: list[dict], payload: dict, mapping: dict) -> None:
    """EMHASS drops the on/off rules when it finds no other plan, and says so in the
    status; an old one has no status. flexd's demands of one block must still run in one piece; at which power, see
    verify_plan_structure. The fixed loads are EMHASS's business."""
    status = solver_status(records)
    if status in SOUND:
        return
    nominal = payload["nominal_power_of_deferrable_loads"]
    blocks = payload.get("set_deferrable_load_single_constant")
    for k in (entry["slot"] for entry in mapping.values()):
        column = [rec.get(f"P_deferrable{k}") or 0.0 for rec in records]
        if isinstance(nominal[k], list):
            starts = range(len(column) - len(nominal[k]) + 1)
            _find_start(column, f"load {k}", nominal[k], starts)
            continue
        on = [i for i, w in enumerate(column) if w >= OFF_BELOW_W]
        if blocks and blocks[k] and on and on[-1] - on[0] + 1 != len(on):
            raise NoSolution(f"{status}: load {k} would not run in one block")
