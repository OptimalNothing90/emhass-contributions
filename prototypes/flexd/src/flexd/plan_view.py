"""Consumable view over the adopted plan: per-demand setpoints, plan state, elapsed accounting."""

import json
import logging
import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from flexd.emhass_driver import PlanRejected

log = logging.getLogger(__name__)


class PlanStructureError(PlanRejected):
    """The plan does not match the payload flexd submitted (#1 Medium 9)."""


class PlanStartMoved(PlanRejected):
    """The plan begins at another step than the payload assumed: the request crossed a
    rounding boundary, or ts_round differs from EMHASS's. Every window in the payload is
    off by the difference, so the answer is to solve again, never to adopt."""


@dataclass(frozen=True)
class _Adopted:
    """One adoption: the plan, the mapping it was solved with and the instant it
    became effective. Immutable and swapped as one reference so a reader on the
    REST threadpool can never pair a new plan with the old mapping (#1 Lows)."""

    plan: dict
    mapping: dict
    adopted_at: datetime
    # the start times planned with it (joint.Schedule), in the same file and swap: a plan
    # and times of another one could contradict each other
    schedule: dict | None = None
    # the record of the plan before it that covers the time up to this plan's first step
    lead: dict | None = None


@dataclass
class DemandView:
    setpoint_w: float
    on: bool
    clamped: bool
    truncated: bool = False
    unschedulable: bool = False
    # registry revision the slot was solved for (None for adopted files written
    # before it was mapped); live_demand_view compares the demand's revision to it
    revision: int | None = None
    # how long this on/off value holds if flexd falls silent; None when it is not planned
    valid_until: datetime | None = None
    # when the plan's value for this demand is another one, or the plan is over
    changes_at: datetime | None = None


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _records_step(records: list[dict], default: timedelta) -> timedelta:
    if len(records) >= 2:
        return _parse(records[1]["timestamp"]) - _parse(records[0]["timestamp"])
    return default  # single-record plans: trust the configured grid, not a 30-min guess


OFF_BELOW_W = 1.0  # what a solver leaves behind is not a device that runs


def verify_plan_structure(
    plan: dict,
    mapping: dict,
    timestep: timedelta,
    anchor: datetime | None = None,
) -> None:
    """Fail loud before adoption instead of reading 0 on schema drift or rescaling
    every window on a flexd-vs-EMHASS timestep mismatch (#1 Medium 9).

    Every record is checked, not just the first two (Codex review 2026-10-17
    finding 4): upstream serialises NaN as null and a bad later timestamp used to
    pass, then float(None) failed at read or accrual time with the plan adopted.

    - every record is an object with an aware ISO timestamp;
    - consecutive timestamps are exactly one configured timestep apart;
    - every demand's slot has a finite numeric P_deferrable{slot} in every record
      (slots of fixed loads are EMHASS's business and are not read);
    - that value is 0 or a power the device can run at: when EMHASS finds no plan, it
      solves again without the on/off rules and still calls the result good;
    - record 0 sits exactly on `anchor` (step 0 of the payload; the mapping's when not
      given, which has none without demands), else PlanStartMoved.
    """
    records = plan.get("plan")
    if not isinstance(records, list) or not records:
        raise PlanStructureError("plan carries no records for the submitted loads")
    keys = {f"P_deferrable{e['slot']}": (i, e) for i, e in mapping.items()}
    previous: datetime | None = None
    for i, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise PlanStructureError(f"plan record {i} is not an object")
        try:
            ts = _parse(rec["timestamp"])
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
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise PlanStructureError(
                    f"plan record {i} {key} is {value!r}, not a finite number"
                )
            demand_id, entry = keys[key]
            nominal, least = entry.get("nominal_power_w"), entry.get("min_power_w")
            if nominal is None or least is None:
                continue  # adopted by an earlier version
            slack = max(1.0, 0.01 * nominal)
            if value > nominal + slack or OFF_BELOW_W <= value < least - slack:
                raise PlanStructureError(
                    f"plan record {i} runs {demand_id} at {value:.0f} W; it can only "
                    f"run at {least:.0f} to {nominal:.0f} W. EMHASS drops the on/off "
                    "rules when it finds no other plan"
                )
    anchors = {e.get("anchor") for e in mapping.values()} - {None}
    if anchor is None and anchors:
        anchor = _parse(anchors.pop())
    if anchor is not None:
        first = _parse(records[0]["timestamp"])
        if first != anchor:
            raise PlanStartMoved(
                f"plan starts at {records[0]['timestamp']}, payload was anchored at "
                f"{anchor.isoformat()}; check ts_round against EMHASS's method_ts_round"
            )


class PlanView:
    def __init__(
        self,
        path: Path,
        stale_after: timedelta,
        timestep: timedelta = timedelta(minutes=30),
    ):
        self._path = Path(path)
        self._stale_after = stale_after
        self._timestep = timestep
        # the ONLY mutable state: one reference, read once per call (snapshot)
        self._adopted: _Adopted | None = None
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            verify_plan_structure(raw["plan"], raw["mapping"], self._timestep)
            self._adopted = _Adopted(
                plan=raw["plan"],
                mapping=raw["mapping"],
                adopted_at=_parse(raw["adopted_at"]),
                lead=raw.get("lead"),
                schedule=raw.get("schedule"),
            )
        except Exception as exc:
            log.warning(
                "adopted-plan file %s unusable (%s); starting as no-run",
                self._path,
                exc,
            )
            self._adopted = None  # corrupt view is recoverable: next cycle re-adopts

    def adopt(
        self, plan: dict, mapping: dict, now: datetime, schedule: dict | None = None
    ) -> None:
        # one reference swap: readers see either the previous adoption whole or this
        # one whole, never plan and mapping from different adoptions
        lead = self._lead(plan, now)
        self._adopted = _Adopted(plan, mapping, now, schedule, lead)
        tmp = self._path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "plan": plan,
                        "mapping": mapping,
                        "adopted_at": now.isoformat(),
                        "lead": lead,
                        "schedule": schedule,
                    }
                )
            )
            fh.flush()
            os.fsync(
                fh.fileno()
            )  # no .bak here: the tmp must be durable before the swap
        os.replace(tmp, self._path)  # atomic: a crash mid-write never corrupts the view

    def _lead(self, plan: dict, now: datetime) -> dict | None:
        """A plan can begin after its adoption: a solve in the second half of a step
        starts at the next one under ts_round `nearest`, every solve does under `last`.
        Until then the plan before it stays in force, with its own mapping: a running
        load neither stops for the rest of the step nor starts early."""
        old = self._adopted
        records = plan.get("plan") or []
        if old is None or not records or now >= self._served_until(old):
            return None
        first = _parse(records[0]["timestamp"])
        if first <= now:
            return None
        step = self._step(old.plan["plan"])
        for rec in old.plan["plan"]:
            if _parse(rec["timestamp"]) <= now < _parse(rec["timestamp"]) + step:
                until = min(first, self._served_until(old))
                return {
                    "records": [rec],
                    "mapping": old.mapping,
                    "until": until.isoformat(),
                }
        return old.lead  # the plan before had not begun either

    def _served_until(self, snap: _Adopted) -> datetime:
        """A plan may be used for `stale_after` from its adoption, whatever the cycles
        after it returned. It was checked as the answer for exactly the demands it maps
        and covers these hours; that EMHASS restarted or refused the next request says
        nothing about it, and dropping it at once would switch every device off on each
        hiccup. Demands registered since are not in it and read as pending."""
        return snap.adopted_at + self._stale_after

    def usable(self, now: datetime) -> bool:
        """May a consumer act on the adopted plan now? The one decision behind every
        transport's setpoint."""
        snap = self._adopted
        return snap is not None and now < self._served_until(snap)

    @property
    def usable_until(self) -> datetime | None:
        snap = self._adopted
        return None if snap is None else self._served_until(snap)

    def records(self) -> list[dict]:
        """Everything in force, in time order: the lead record, then the plan. The
        P_deferrable columns of a lead record follow its own mapping; use intervals()."""
        snap = self._adopted
        if snap is None:
            return []
        return (snap.lead["records"] if snap.lead else []) + snap.plan["plan"]

    def intervals(
        self, demand_id: str
    ) -> list[tuple[datetime, datetime, float, float]]:
        """(start, end, watts, nominal watts) of every step in force for this demand.
        A record covers its own step and nothing before it."""
        snap = self._adopted
        return [] if snap is None else self._intervals(snap, demand_id)

    def _intervals(self, snap: _Adopted, demand_id: str) -> list[tuple]:
        parts = [(snap.plan["plan"], snap.mapping)]
        if snap.lead:
            parts.insert(0, (snap.lead["records"], snap.lead["mapping"]))
        out = []
        for records, mapping in parts:
            entry = mapping.get(demand_id)
            if entry is None:
                continue
            is_lead = snap.lead is not None and records is snap.lead["records"]
            planned = snap.mapping.get(demand_id)
            if planned is None or planned.get("revision") != entry.get("revision"):
                continue  # withdrawn, or registered anew: another run
            step = self._timestep if is_lead else self._step(records)
            # adopted files written before nominal_power_w was mapped have none
            nominal = float(entry.get("nominal_power_w") or 0.0)
            for rec in records:
                start = _parse(rec["timestamp"])
                end = _parse(snap.lead["until"]) if is_lead else start + step
                watts = float(rec.get(f"P_deferrable{entry['slot']}", 0))
                if watts < OFF_BELOW_W:
                    watts = 0.0
                out.append((start, end, watts, nominal))
        return out

    def snapshot(self) -> tuple[dict | None, dict, datetime | None]:
        """(plan, mapping, adopted_at) from ONE adoption. Callers that need more than
        one of the three take this once instead of reading the properties one by one."""
        snap = self._adopted
        if snap is None:
            return None, {}, None
        return snap.plan, snap.mapping, snap.adopted_at

    def state(self, now: datetime) -> str:
        snap = self._adopted
        if snap is None:
            return "no-run"
        return "ok" if self.usable(now) else "stale"

    @property
    def timestep(self) -> timedelta:
        return self._timestep

    @property
    def raw_plan(self) -> dict | None:
        snap = self._adopted
        return snap.plan if snap else None

    def mapped_ids(self) -> set[str]:
        snap = self._adopted
        return set(snap.mapping) if snap else set()

    @property
    def schedule(self) -> dict | None:
        snap = self._adopted
        return snap.schedule if snap else None

    @property
    def generated_at(self) -> str | None:
        snap = self._adopted
        return snap.plan.get("generated_at") if snap else None

    def _step(self, records: list[dict]) -> timedelta:
        return _records_step(records, self._timestep)

    def demand_view(self, demand_id: str, now: datetime) -> DemandView | None:
        """View for one demand under the CURRENT adopted plan.

        Returns None when the demand is not part of the adopted plan's mapping
        (unknown id, or registered after the last solve). Callers must resolve
        registry membership separately: registered-but-unmapped means
        'pending next solve', not 'unknown'.
        """
        snap = self._adopted
        if snap is None or demand_id not in snap.mapping:
            return None
        entry = snap.mapping[demand_id]
        served_until = self._served_until(snap)
        power, until, changes = 0.0, None, None
        if now < served_until:
            changes = served_until
            for start, end, watts, _ in self._intervals(snap, demand_id):
                if end <= now:
                    continue
                if until is None:
                    if start > now:  # nothing in force yet, the plan begins later
                        changes = min(start, served_until)
                        break
                    power, until = watts, end
                    continue
                if watts != power and changes == served_until:
                    changes = min(start, served_until)
                if start != until or (watts > 0) != (power > 0):
                    break
                until = end  # the on/off value stays the same
        return DemandView(
            setpoint_w=power,
            on=power > 0,
            clamped=entry.get("clamped", False),
            truncated=entry.get("truncated", False),
            unschedulable=entry.get("unschedulable", False),
            revision=entry.get("revision"),
            valid_until=None if until is None else min(until, served_until),
            changes_at=changes,
        )

    def on_hours_elapsed(
        self, demand_id: str, since: datetime, until: datetime
    ) -> float:
        """Nominal-equivalent on-hours served over [since, until) since the adoption.

        The credited time is the overlap of each step in force (see intervals) with
        [since, until), scaled by P/nominal (capped at 1).
        Bounds are live wall-clock instants that never sit on the grid, so partial
        slots must count (#1 HIGH 1); the ratio keeps the accounting right under
        continuous deferrables too (#1 Medium 6). Adjacent calls partition exactly.

        Cross-adoption accumulation is the standing ledger's job (the scheduler
        accrues before each adoption).
        """
        snap = self._adopted
        if snap is None:
            return 0.0
        since = max(since, snap.adopted_at)  # nothing was served before that
        until = min(until, self._served_until(snap))  # nor after that
        total_h = 0.0
        for start, end, watts, nominal in self._intervals(snap, demand_id):
            overlap = (min(end, until) - max(start, since)).total_seconds()
            if overlap <= 0 or watts <= 0:
                continue
            total_h += (
                overlap / 3600 * (min(watts / nominal, 1.0) if nominal > 0 else 1.0)
            )
        return total_h
