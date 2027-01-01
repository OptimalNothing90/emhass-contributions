"""Consumable view over the adopted plan: per-demand setpoints, plan state, elapsed accounting."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from flexd.localtime import is_quiet
from flexd.models import Demand, is_number
from flexd.plan_check import OFF_BELOW_W, verify_plan_structure
from flexd.storage import read_json, write_json

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Adopted:
    """One adoption: the plan, the mapping it was solved with and the instant it
    became effective. Immutable and swapped as one reference so a reader on the
    REST threadpool can never pair a new plan with the old mapping."""

    plan: dict
    mapping: dict
    adopted_at: datetime
    # the start times planned with it (joint.Schedule), in the same file and swap: a
    # plan and times of another one could contradict each other
    schedule: dict | None = None
    # the record of the plan before it that covers the time up to this plan's first step
    lead: dict | None = None
    loads: int = 0  # EMHASS's own ones, before flexd's


@dataclass
class DemandView:
    setpoint_w: float
    on: bool
    clamped: bool
    truncated: bool = False
    unschedulable: bool = False
    # registry revision the slot was solved for (None for adopted files written
    # before it was mapped); Actions.setpoint compares the demand's revision to it
    revision: int | None = None
    # how long this on/off value holds if flexd falls silent; None when it is not
    # planned
    valid_until: datetime | None = None
    # when the plan's value for this demand is another one, or the plan is over
    changes_at: datetime | None = None


def overlap_wh(steps, a: datetime, b: datetime) -> float:
    """Energy in [a, b) of (start, end, watts) steps."""
    total = 0.0
    for start, end, watts in steps:
        seconds = (min(b, end) - max(a, start)).total_seconds()
        if seconds > 0:
            total += watts * seconds / 3600
    return total


def missing_wh(
    wanted: float, planned: float, power_w: float, slack_wh: float = 0.0
) -> float:
    """What a plan leaves out. A request rounds the hours to a hundredth, a car its charge
    to a percent (`slack_wh`), and a hundredth of the energy is nobody's trouble."""
    missing = wanted - planned
    rounding = min(max(0.006 * power_w, slack_wh), 0.1 * wanted)
    return missing if missing > max(rounding, 0.01 * wanted) else 0.0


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
        self._adopted = self._load()

    def _load(self) -> _Adopted | None:
        def check(raw: dict) -> _Adopted:
            verify_plan_structure(raw["plan"], raw["mapping"], self._timestep)
            return _Adopted(
                raw["plan"],
                raw["mapping"],
                datetime.fromisoformat(raw["adopted_at"]),
                raw.get("schedule"),
                raw.get("lead"),
                raw.get("loads", 0),
            )

        return read_json(self._path, check)  # None: the next cycle adopts one

    def adopt(
        self,
        plan: dict,
        mapping: dict,
        now: datetime,
        schedule: dict | None = None,
        loads: int = 0,
    ) -> None:
        # one reference swap: readers see either the previous adoption whole or this
        # one whole, never plan and mapping from different adoptions
        lead = self._lead(plan, now)
        self._adopted = _Adopted(plan, mapping, now, schedule, lead, loads)
        content = {
            "plan": plan,
            "mapping": mapping,
            "adopted_at": now.isoformat(),
            "lead": lead,
            "schedule": schedule,
            "loads": loads,
        }
        write_json(self._path, content, needed=False)  # the next cycle writes again

    def _lead(self, plan: dict, now: datetime) -> dict | None:
        """A plan can begin after its adoption: a solve in the second half of a step
        starts at the next one under ts_round `nearest`, every solve does under `last`.
        Until then the plan before it stays in force, with its own mapping: a running
        load neither stops for the rest of the step nor starts early."""
        old = self._adopted
        records = plan.get("plan") or []
        if old is None or not records or now >= self._served_until(old):
            return None
        first = datetime.fromisoformat(records[0]["timestamp"])
        if first <= now:
            return None
        step = self._step(old.plan["plan"])
        for rec in old.plan["plan"]:
            if (
                datetime.fromisoformat(rec["timestamp"])
                <= now
                < datetime.fromisoformat(rec["timestamp"]) + step
            ):
                until = min(first, self._served_until(old))
                return {
                    "records": [rec],
                    "mapping": old.mapping,
                    "until": until.isoformat(),
                    "loads": old.loads,
                }
        return old.lead  # the plan before had not begun either

    def void(self) -> None:
        """EMHASS has made another plan, without anything of flexd's."""
        self._adopted = None
        self._path.unlink(missing_ok=True)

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
    def adopted_at(self) -> datetime | None:
        snap = self._adopted
        return None if snap is None else snap.adopted_at

    @property
    def usable_until(self) -> datetime | None:
        snap = self._adopted
        return None if snap is None else self._served_until(snap)

    def records(self) -> list[dict]:
        """Everything in force, in time order: the lead record, then the plan. The
        P_deferrable columns of a lead record follow its own mapping; use
        intervals()."""
        snap = self._adopted
        if snap is None:
            return []
        return (snap.lead["records"] if snap.lead else []) + snap.plan["plan"]

    def column(
        self, name: str, now: datetime
    ) -> list[tuple[datetime, datetime, float]]:
        """(start, end, value) of a column that belongs to no demand, of the plan in
        force."""
        snap = self._adopted
        if snap is None or now >= self._served_until(snap):
            return []
        step = self._step(snap.plan["plan"])
        out = []
        lead = snap.lead["records"] if snap.lead else []
        of_load = name.removeprefix("P_deferrable")
        if lead and of_load != name and int(of_load) >= snap.lead.get("loads", 0):
            lead = []  # in the plan before it was one of flexd's
        for i, rec in enumerate(lead + snap.plan["plan"]):
            start = datetime.fromisoformat(rec["timestamp"])
            end = start + step
            if i < len(lead):
                end = datetime.fromisoformat(snap.lead["until"])
            if is_number(rec.get(name)):
                out.append((start, end, rec[name]))
        return out

    def intervals(
        self, demand_id: str
    ) -> list[tuple[datetime, datetime, float, float]]:
        """(start, end, watts, nominal watts) of every step in force for this demand.
        A record covers its own step and nothing before it."""
        snap = self._adopted
        return [] if snap is None else self._intervals(snap, demand_id)

    def _intervals(self, snap: _Adopted, demand_id: str) -> list[tuple]:
        planned = snap.mapping.get(demand_id)
        if planned is None:
            return []
        records = snap.plan["plan"]
        parts = [(records, planned, self._step(records), None)]
        if snap.lead:
            until = datetime.fromisoformat(snap.lead["until"])
            entry = snap.lead["mapping"].get(demand_id)
            # another revision is another run
            if entry and entry.get("revision") == planned.get("revision"):
                parts.insert(0, (snap.lead["records"], entry, self._timestep, until))
        out = []
        for records, entry, step, until in parts:
            # adopted files written before nominal_power_w was mapped have none
            nominal = float(entry.get("nominal_power_w") or 0.0)
            for rec in records:
                start = datetime.fromisoformat(rec["timestamp"])
                watts = float(rec.get(f"P_deferrable{entry['slot']}", 0))
                watts = 0.0 if watts < OFF_BELOW_W else watts
                out.append((start, until or start + step, watts, nominal))
        return out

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

    @property
    def loads(self) -> int:
        """How many loads EMHASS plans without flexd; theirs are the first columns."""
        snap = self._adopted
        return snap.loads if snap else 0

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
        if len(records) < 2:
            return self._timestep
        first, second = (datetime.fromisoformat(r["timestamp"]) for r in records[:2])
        return second - first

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

    def shortfall_wh(self, demand: Demand) -> float | None:
        """Energy the plan cannot give the demand by its deadline; None when nobody knows,
        as after a change that has not been planned yet."""
        snap = self._adopted
        entry = snap and snap.mapping.get(demand.id)
        if not entry or "goal" not in entry:
            return None
        # a steady one is measured by its controller, and needs so much from then on
        since = demand.updated_at if demand.steady else snap.adopted_at
        if not demand.steady and entry["goal"] != demand.goal:
            return None
        records, power = snap.plan["plan"], entry["nominal_power_w"]
        step = self._step(records)
        steps, room = [], 0.0
        for rec in records:
            start = datetime.fromisoformat(rec["timestamp"])
            watts = float(rec.get(f"P_deferrable{entry['slot']}") or 0)
            steps.append((start, start + step, watts))
            whole = since <= start and start + step <= demand.deadline
            opens = demand.window_start or start
            if whole and opens <= start and not is_quiet(demand.quiet, *steps[-1][:2]):
                room += (power - watts) * (step / timedelta(hours=1))
        wanted = demand.energy_target_wh
        open_wh = max(0.0, wanted - overlap_wh(steps, since, demand.deadline))
        in_plan = overlap_wh(steps, steps[0][0], demand.deadline)
        refused = min(open_wh, max(0.0, entry["goal"]["energy_wh"] - in_plan))
        # The rest is behind the plan: the first step had begun before the plan was made, or
        # the car draws less. The next plan makes up for it when there is time.
        planned = wanted - refused - max(0.0, open_wh - refused - room)
        return missing_wh(wanted, planned, power, 500.0 if demand.steady else 0.0)

    def on_hours_elapsed(
        self, demand_id: str, since: datetime, until: datetime
    ) -> float:
        """Hours at nominal power served over [since, until), within this adoption. The
        ends lie anywhere in a step, so parts of steps count; adjacent calls add up
        exactly. Adding up over adoptions is what the standing ledger does."""
        snap = self._adopted
        if snap is None:
            return 0.0
        since = max(since, snap.adopted_at)  # nothing was served before that
        until = min(until, self._served_until(snap))  # nor after that
        shares = (
            (start, end, min(watts / nominal, 1.0) if nominal > 0 else 1.0)
            for start, end, watts, nominal in self._intervals(snap, demand_id)
            if watts > 0
        )
        return overlap_wh(shares, since, until)
