"""Shared transport helpers: who may claim an id, and what a consumer may act on now.

Every transport takes its setpoint from live_demand_view and its state word from
plan_state, so REST, simple API, MQTT and evcc cannot disagree.
"""

from dataclasses import replace
from datetime import datetime

from fastapi import HTTPException

from flexd.plan_view import DemandView

OFF = DemandView(setpoint_w=0.0, on=False, clamped=False)
# cycle results that leave the adopted plan as it was
FAILED = ("rejected", "down", "stale_inputs")


def plan_state(view, scheduler, now: datetime) -> str:
    """One word for people and automations: the last cycle's result when it brought no
    plan, else the age of the adopted plan (`ok`, `stale`, `no-run`).

    It explains the setpoints and does not gate them: after a failed cycle the previous
    plan is served until PlanView.usable ends, see there for the reason."""
    if scheduler.last_result in (*FAILED, "skipped"):
        return scheduler.last_result
    return view.state(now=now)


def reject_standing_squat(standing, demand_id: str, source: str) -> None:
    """Standing ids are reserved for source 'config': the registry ownership guard
    only protects while an instance exists (outside the window a dynamic client
    could squat the id and starve the standing demand)."""
    if standing is not None and standing.is_standing(demand_id) and source != "config":
        raise HTTPException(
            status_code=409, detail=f"{demand_id} is reserved for a standing demand"
        )


def live_demand_view(registry, view, demand_id: str, now: datetime):
    """Plan view gated by registry state (Codex review 2026-10-16 finding 3).

    Returns (DemandView | None, status) where status is one of
    "unknown" (not in registry), "expired" (in registry, expires_at <= now),
    "pending" (registered, not in the adopted mapping, or registered after the
    adopted plan was solved), "outside-window" (before window_start or at/after the
    deadline) or "ok". A withdrawn or expired demand must read as OFF immediately;
    the adopted plan may still carry a positive slot for it until the next
    successful solve, and a solve with zero demands is skipped altogether.

    The window gate is the last word on timing: a slot runs to its end, so without it a
    setpoint could outlive the deadline (Codex review 2026-10-17 finding 1). Serving OFF inside the window where the plan says ON is never done
    here; EMHASS's start/end steps already honour the window at slot resolution.

    A demand deleted and registered again while a solve was in flight keeps its id
    but is a different run: the mapped slot was solved for the old one, so until the
    next adoption it is pending, not served (#1 Lows). The registry-assigned
    revision marks that: it stays across re-declarations of a live demand (PUT, MQTT
    set) and the mapping records the one it was solved for. Comparing revisions
    instead of created_at against the cycle instant keeps a demand materialised
    during the cycle (wall-clock created_at, pinned cycle `now`) from reading as
    pending after its own solve (Codex review 2026-10-17 finding 2).
    """
    demand = registry.get(demand_id)
    if demand is None:
        return None, "unknown"
    if demand.expires_at <= now:
        return OFF, "expired"
    dv = view.demand_view(demand_id, now=now)
    if dv is None:
        return None, "pending"
    if dv.revision is not None and demand.revision > dv.revision:
        return None, "pending"
    if dv.setpoint_w > demand.nominal_power_w * 1.01 or (
        demand.modulating and 0 < dv.setpoint_w < demand.p_min_w * 0.99
    ):
        # declared again with other limits since the solve: that value is not for it
        return None, "pending"
    if (demand.window_start is not None and now < demand.window_start) or (
        now >= demand.deadline
    ):
        return OFF, "outside-window"
    if dv.valid_until is not None:
        end = min(dv.valid_until, demand.deadline, demand.expires_at)
        dv = replace(dv, valid_until=end)
    return dv, "ok"
