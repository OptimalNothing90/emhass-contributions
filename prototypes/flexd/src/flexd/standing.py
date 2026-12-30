"""Standing demands: config definitions materialized into ordinary registry demands.

Day-state (elapsed accrual, corrections, done) lives in a ledger keyed (id, local date
on which the window opens).
"""

import json
import logging
import threading
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from flexd.config import START_TOLERANCE_S, StandingDefinition
from flexd.errors import Conflict, NotKept, Unknown
from flexd.localtime import parse_hhmm
from flexd.models import CONFIG, Demand
from flexd.registry import Registry
from flexd.storage import read_json, write_json

log = logging.getLogger(__name__)

SOLVE_ALLOWANCE = timedelta(minutes=1)
# a device the plan had on within this time is running
RUNS_NOW = timedelta(minutes=1)


def _drop_residual_noise(hours: float, slot_h: float) -> float:
    """Every block starts some seconds after its step. What is missing because of that
    must not be rounded up to one more whole step."""
    slots, residual = divmod(hours, slot_h)
    if residual < min(START_TOLERANCE_S / 3600, slot_h / 2):
        return slots * slot_h
    return hours


class StandingManager:
    def __init__(
        self,
        definitions: list[StandingDefinition],
        *,
        ledger_path: Path,
        tz: str,
        registry: Registry,
        timestep_min: int,
    ):
        self._defs = {d.id: d for d in definitions}
        self._slot_h = timestep_min / 60
        # one step ahead, plus the time a solve may take
        self._lead = timedelta(minutes=timestep_min) + SOLVE_ALLOWANCE
        self._ledger_path = Path(ledger_path)
        self._tz = ZoneInfo(tz)
        self._registry = registry
        for d in registry.list_active():
            if d.id in self._defs and d.source != CONFIG:
                raise ValueError(
                    f"demand {d.id!r} of {d.source!r} has the id of a standing demand; "
                    "remove it from demands.json or rename the standing demand"
                )
        # REST threadpool (correct, mark_done) vs event-loop scheduler (materialize,
        # accrue): every public method is a read-modify-write on the ledger and its
        # file. Same discipline as Registry; lock order is standing -> registry, never
        # the reverse.
        self._lock = threading.Lock()
        self._ledger: dict = self._load_ledger()
        self._written = json.dumps(self._ledger)

    def _load_ledger(self) -> dict:
        def check(raw):
            if not isinstance(raw, dict):
                raise TypeError("not a JSON object")
            return raw

        # an empty one makes the day's devices run their full hours again
        return read_json(self._ledger_path, check) or {}

    def _save_ledger(self, needed: bool = True) -> None:
        """Not `needed`: nobody waits for the answer, and the next cycle tries again."""
        text, path = json.dumps(self._ledger), self._ledger_path
        if text != self._written and write_json(
            path, self._ledger, backup=True, needed=needed
        ):
            self._written = text

    def _windows(
        self, defn: StandingDefinition, now: datetime
    ) -> list[tuple[str, datetime, datetime]]:
        """(ledger key, start, end) of the windows that opened yesterday, open today and
        open tomorrow. The key carries the local date of the opening, so a window that
        spans midnight stays one entry."""
        today = now.astimezone(self._tz).date()
        opens, closes = (time(*parse_hhmm(t)) for t in defn.window)
        out = []
        for shift in (-1, 0, 1):
            day = today + timedelta(days=shift)
            until = day + timedelta(days=closes <= opens)
            start = datetime.combine(day, opens, tzinfo=self._tz)
            end = datetime.combine(until, closes, tzinfo=self._tz).astimezone(UTC)
            # in the hour the spring change skips, the earlier reading: a window from
            # 02:50 to 03:10 is 20 minutes long that night too
            start = min(start.replace(fold=f).astimezone(UTC) for f in (0, 1))
            if out and out[-1][2] > start:  # the change pushed two windows together
                out[-1] = (*out[-1][:2], start)
            out.append((f"{defn.id}:{day.isoformat()}", start, end))
        return out

    def _candidates(self, defn: StandingDefinition, now: datetime) -> list[tuple]:
        """The window that is open and the one that opens before the cycle after this one
        could plan it, in that order. Usually one of them or none."""
        return [w for w in self._windows(defn, now) if w[1] - self._lead <= now < w[2]]

    def _entry(self, key: str) -> dict:
        return self._ledger.setdefault(
            key,
            {
                "done": False,
                "day_target_override_h": None,
                "elapsed_h": 0.0,  # cumulative across adoptions (rolling MPC never carries the day)
                "last_accrual": None,  # ISO instant of the last accrual upper bound
            },
        )

    def _entry_for_client(self, demand_id: str, now: datetime) -> dict:
        """What a client means by "today": the open (or seeded) window, else the one of
        the local date."""
        defn = self._defs[demand_id]
        windows = self._candidates(defn, now) or [self._windows(defn, now)[1]]
        return self._entry(windows[0][0])

    # -- API ------------------------------------------------------------------
    def _accrue_one(
        self, defn: StandingDefinition, now: datetime, elapsed_lookup
    ) -> None:
        """Credit on-hours since the last accrual to the window they fell into. A window
        that has just closed gets its tail; one that opened yesterday only if it was
        being counted."""
        for key, win_start, win_end in self._windows(defn, now)[:2]:
            opened_yesterday = win_start.astimezone(self._tz).date() < (
                now.astimezone(self._tz).date()
            )
            if win_start >= now or (opened_yesterday and key not in self._ledger):
                continue
            entry = self._entry(key)
            if entry["done"] or entry.get("off"):
                continue  # withdrawn: the plan may show it, nobody was told to run
            accrual_start = win_start
            if entry["last_accrual"] is not None:
                last = datetime.fromisoformat(entry["last_accrual"])
                if last.tzinfo is None:
                    last = last.replace(tzinfo=UTC)
                accrual_start = max(last, win_start)
            accrual_end = min(now, win_end)
            if accrual_end > accrual_start:
                entry["elapsed_h"] += elapsed_lookup(
                    defn.id, accrual_start, accrual_end
                )
                entry["last_accrual"] = accrual_end.isoformat()

    def _prune_ledger(self, now: datetime) -> None:
        today = now.astimezone(self._tz).date()
        kept = {(today + timedelta(days=d)).isoformat() for d in (-1, 0, 1)}
        self._ledger = {k: v for k, v in self._ledger.items() if k[-10:] in kept}

    def accrue(self, now: datetime, elapsed_lookup) -> None:
        """Credit the CURRENT adopted plan's on-hours up to `now` into the ledger.
        Called by the scheduler right before a new plan is adopted, with the real
        adoption instant, so the old plan is accounted until it actually stops being
        served. Never touches the registry."""
        with self._lock:
            self._prune_ledger(now)
            for defn in self._defs.values():
                self._accrue_one(defn, now, elapsed_lookup)
            self._save_ledger(needed=False)

    def _remaining_h(self, defn: StandingDefinition, entry: dict) -> float:
        if entry["done"]:
            return 0.0
        override = entry["day_target_override_h"]
        # explicit None-check: correct(remaining=0.0) legitimately writes override 0.0
        target_h = override if override is not None else defn.effective_daily_hours
        remaining_h = target_h - entry["elapsed_h"]
        if not defn.modulating:
            remaining_h = _drop_residual_noise(remaining_h, self._slot_h)
        return remaining_h

    def _demand(self, defn, now, remaining_h, win_start, win_end) -> Demand:
        return Demand(
            id=defn.id,
            source=CONFIG,
            type=defn.type,
            nominal_power_w=defn.nominal_power_w,
            energy_target_wh=remaining_h * defn.nominal_power_w,
            window_start=win_start if win_start > now else None,
            deadline=win_end,
            expires_at=win_end,
            interruptible=defn.interruptible,
            modulating=defn.modulating,
        )

    def _bridge(self, defn, demand: Demand, now, plan_starts, elapsed_lookup) -> None:
        """The coming plan may begin later than now (ts_round `nearest`, `last`). Until
        then the plan in force goes on, and what it delivers must not be asked for
        again. A block that is running stays one: EMHASS goes on with it at once."""
        if plan_starts is not None and plan_starts > now:
            left = demand.energy_target_wh / defn.nominal_power_w
            left -= elapsed_lookup(defn.id, now, min(plan_starts, demand.deadline))
            if not defn.modulating:
                left = _drop_residual_noise(left, self._slot_h)
            if left > 0:
                demand.energy_target_wh = left * defn.nominal_power_w
            elif plan_starts < demand.deadline:
                demand.deadline = plan_starts  # the plan in force finishes it
        if not defn.interruptible:
            running = elapsed_lookup(defn.id, now - RUNS_NOW, now) > 0
            demand.current_power_w = defn.nominal_power_w if running else 0

    def materialize(
        self, now: datetime, elapsed_lookup, plan_starts: datetime | None = None
    ) -> None:
        """At the start of a cycle: count what was served until `now`, then register
        what is left of each definition. That begins one cycle before its window opens,
        so that the plan in force at the opening already holds the first step.

        `elapsed_lookup(id, since, until)` gives the hours at nominal power in the plan
        in force. A plan is no proof of delivery; nothing measures it yet."""
        with self._lock:
            self._prune_ledger(now)
            for defn in self._defs.values():
                try:
                    self._accrue_one(defn, now, elapsed_lookup)
                    for key, win_start, win_end in self._candidates(defn, now):
                        entry = self._entry(key)
                        remaining_h = self._remaining_h(defn, entry)
                        entry["off"] = remaining_h <= 0
                        if remaining_h > 0:
                            demand = self._demand(
                                defn, now, remaining_h, win_start, win_end
                            )
                            self._bridge(defn, demand, now, plan_starts, elapsed_lookup)
                            self._registry.upsert(demand, now=now, waits=False)
                            break
                        # a previously-materialized instance must not keep soliciting
                        # energy; the window after this one may still need it
                        if self._registry.get(defn.id) is not None:
                            self._registry.delete(defn.id, CONFIG, waits=False)
                except (Conflict, ValueError) as exc:  # one bad entry in the ledger
                    log.warning("standing %s skipped this cycle: %s", defn.id, exc)
            self._save_ledger(needed=False)

    def correct(
        self,
        demand_id: str,
        *,
        now: datetime,
        remaining_wh: float,
        nominal_power_w: float | None = None,
        elapsed_lookup=None,
    ) -> float:
        """What is left today, as its meter says. Kept as `remaining + elapsed`, so that
        the usual `target - elapsed` goes on and survives restarts. Returns the hours at
        the definition's power, the one it is planned with."""
        defn = self._definition(demand_id)
        hours = remaining_wh / defn.nominal_power_w
        if nominal_power_w and abs(nominal_power_w / defn.nominal_power_w - 1) > 0.01:
            log.warning(
                "standing %s: correction sent with nominal_power_w %s, definition "
                "has %s; %s Wh is %.3f h at the definition's power",
                demand_id,
                nominal_power_w,
                defn.nominal_power_w,
                remaining_wh,
                hours,
            )
        with self._lock:
            if elapsed_lookup:  # what ran until now is in the meter's answer already
                self._accrue_one(defn, now, elapsed_lookup)
            entry = self._entry_for_client(demand_id, now)
            override = hours + entry["elapsed_h"]
            self._change(entry, day_target_override_h=override)
        return hours

    def mark_done(self, demand_id: str, now: datetime) -> None:
        self._definition(demand_id)
        with self._lock:
            entry = self._entry_for_client(demand_id, now)
            self._change(entry, done=True)
            if self._registry.get(demand_id) is not None:
                self._registry.delete(demand_id, CONFIG, waits=False)

    def _change(self, entry: dict, **said) -> None:
        """What somebody has said counts when it is on the disk, or not at all."""
        before = {**entry}
        entry |= said
        try:
            self._save_ledger()
        except NotKept:
            entry.clear()
            entry |= before
            raise

    def _definition(self, demand_id: str) -> StandingDefinition:
        try:
            return self._defs[demand_id]
        except KeyError:
            raise Unknown(f"unknown standing demand {demand_id!r}") from None

    def is_standing(self, demand_id: str) -> bool:
        return demand_id in self._defs
