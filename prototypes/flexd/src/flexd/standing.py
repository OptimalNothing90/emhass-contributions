"""Standing demands: config definitions materialized into ordinary registry demands.

Day-state (elapsed accrual, corrections, done) lives in a ledger keyed (id, local date on
which the window opens).
"""

import json
import logging
import os
import tempfile
import threading
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from flexd.config import StandingDefinition
from flexd.models import Demand
from flexd.registry import OwnershipError, Registry, RegistryFull

log = logging.getLogger(__name__)

CONFIG_SOURCE = "config"

# Non-modulating standing demands are planned in whole slots (the aggregator rounds
# the remaining hours UP). The ledger credits what was served, and each contiguous ON
# block is served from the plan's adoption instant, i.e. cycle_offset_s plus the solve
# time after the slot boundary. That leaves the day's remaining hours some seconds per
# block short of a whole slot count, which rounded up became one more full slot every
# cycle (issue #4). The deficit is absolute time per block, not a share of the slot, so
# the tolerance is in seconds: a residual below it is dropped, bounded at half a slot
# so that no grid ever rounds up more than it rounds down.
SLOT_RESIDUAL_TOLERANCE_S = 300.0
SOLVE_ALLOWANCE = timedelta(minutes=1)
# a device the plan had on within this time is running
RUNS_NOW = timedelta(minutes=1)


def _drop_residual_noise(hours: float, slot_h: float) -> float:
    """Whole slots when the part beyond them is below the tolerance; otherwise the
    hours unchanged (the aggregator rounds them up to the next slot)."""
    slots, residual = divmod(hours, slot_h)
    if residual < min(SLOT_RESIDUAL_TOLERANCE_S / 3600, slot_h / 2):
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
        self._bak = self._ledger_path.with_suffix(self._ledger_path.suffix + ".bak")
        self._tz = ZoneInfo(tz)
        self._registry = registry
        # REST threadpool (correct, mark_done) vs event-loop scheduler (materialize,
        # accrue): every public method is a read-modify-write on the ledger and its file
        # (#1 Medium 2). Same discipline as Registry; lock order is standing -> registry,
        # never the reverse.
        self._lock = threading.Lock()
        self._ledger: dict = self._load_ledger()

    def _load_ledger(self) -> dict:
        """Ledger, else its .bak, else empty. A torn ledger would otherwise silently zero
        the day's elapsed hours (over-delivery that day)."""
        for candidate in (self._ledger_path, self._bak):
            if not candidate.exists():
                continue
            try:
                raw = json.loads(candidate.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise TypeError("ledger must be a JSON object")
                return raw
            except Exception:
                log.warning(
                    "standing ledger %s unreadable or malformed, trying fallback",
                    candidate,
                )
        log.warning("no readable standing ledger, starting with an empty day")
        return {}

    def _save_ledger(self) -> None:
        # tmp first, then rotate the current file to .bak, then swap tmp in: a crash at
        # any point leaves at least one readable file (see Registry._save). The tmp name
        # is unique per call so two writers can never share (and tear) one file.
        fd, tmp_name = tempfile.mkstemp(
            dir=self._ledger_path.parent, prefix=self._ledger_path.name, suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(self._ledger, indent=2))
                fh.flush()
                os.fsync(fh.fileno())
        except Exception:
            os.unlink(tmp_name)
            raise
        if self._ledger_path.exists():
            os.replace(self._ledger_path, self._bak)
        os.replace(tmp_name, self._ledger_path)

    def _windows(
        self, defn: StandingDefinition, now: datetime
    ) -> list[tuple[str, datetime, datetime]]:
        """(ledger key, start, end) of the windows that opened yesterday, open today and
        open tomorrow. The key carries the local date of the opening, so a window that
        spans midnight stays one entry."""
        today = now.astimezone(self._tz).date()
        opens, closes = (time(*map(int, t.split(":"))) for t in defn.window)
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
                continue  # withdrawn: the plan may still show it, nobody was told to run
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
        # keyed by day: past days are dead weight; prune so the file can't grow unbounded
        today = now.astimezone(self._tz).date()
        kept = {(today + timedelta(days=d)).isoformat() for d in (-1, 0, 1)}
        self._ledger = {k: v for k, v in self._ledger.items() if k[-10:] in kept}

    def accrue(self, now: datetime, elapsed_lookup) -> None:
        """Credit the CURRENT adopted plan's on-hours up to `now` into the ledger.
        Called by the scheduler right before a new plan is adopted, with the real
        adoption instant, so the old plan is accounted until it actually stops being
        served (Codex review 2026-10-16 finding 4). Never touches the registry."""
        with self._lock:
            self._prune_ledger(now)
            for defn in self._defs.values():
                self._accrue_one(defn, now, elapsed_lookup)
            self._save_ledger()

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
            source=CONFIG_SOURCE,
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
        """elapsed_lookup(id, since_utc, until_utc) -> nominal-equivalent on-hours in the
        CURRENT adopted plan over [since, until). Bounds are live instants (never
        grid-aligned); the lookup credits partial slots so consecutive cycles
        partition the day exactly.

        Accrues up to `now`, then (re)registers each standing definition with the
        remaining energy, inside its window and one cycle before it opens. That earlier
        registration carries `window_start`: the plan that is in force at the opening
        then holds the first slot already, and the device does not lose the time until
        the next adoption (LesIT1, issue #1: 9.67 of 10 h). The ledger counts inside the
        window only.

        Runs at cycle start, before this cycle's plan is adopted; the demands it writes
        feed this cycle's payload. Plan energy is an estimate of delivery until a
        consumption feedback exists.
        """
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
                            self._registry.upsert(demand, now=now)
                            break
                        # a previously-materialized instance must not keep soliciting
                        # energy; the window after this one may still need it
                        if self._registry.get(defn.id) is not None:
                            self._registry.delete(defn.id, source=CONFIG_SOURCE)
                except (OwnershipError, RegistryFull) as exc:
                    log.warning("standing %s skipped this cycle: %s", defn.id, exc)
                    continue
            self._save_ledger()

    def correct(
        self,
        demand_id: str,
        *,
        now: datetime,
        remaining_wh: float,
        nominal_power_w: float | None = None,
    ) -> float:
        """Rebase today's target: override = remaining + elapsed_h (ledger), so the
        normal `target − elapsed` formula keeps working and survives restarts.

        Clients correct in energy (`remaining_wh`); the hours are taken at the
        DEFINITION's power, which is the power the remaining energy is materialized
        at again. Converting at the client's `nominal_power_w` and back at the
        definition's mis-scaled the correction whenever the two differed (#1 Lows);
        a difference above 1 % is logged, because the client's idea of the device is
        off. Returns the remaining hours at definition power.

        For a non-modulating definition the corrected remainder is materialized like
        any other: below SLOT_RESIDUAL_TOLERANCE_S beyond whole slots it counts as
        delivered (a whole-slot device cannot run for a few seconds)."""
        defn = self._defs.get(demand_id)
        if defn is None:
            raise KeyError(demand_id)
        remaining_hours = remaining_wh / defn.nominal_power_w
        if (
            nominal_power_w is not None
            and abs(nominal_power_w - defn.nominal_power_w) / defn.nominal_power_w
            > 0.01
        ):
            log.warning(
                "standing %s: correction sent with nominal_power_w %s, definition "
                "has %s; %s Wh is %.3f h at the definition's power",
                demand_id,
                nominal_power_w,
                defn.nominal_power_w,
                remaining_wh,
                remaining_hours,
            )
        with self._lock:
            entry = self._entry_for_client(demand_id, now)
            entry["day_target_override_h"] = remaining_hours + entry["elapsed_h"]
            self._save_ledger()
        return remaining_hours

    def mark_done(self, demand_id: str, now: datetime) -> None:
        if demand_id not in self._defs:
            raise KeyError(demand_id)
        with self._lock:
            entry = self._entry_for_client(demand_id, now)
            entry["done"] = True
            if self._registry.get(demand_id) is not None:
                self._registry.delete(demand_id, source=CONFIG_SOURCE)
            self._save_ledger()

    def is_standing(self, demand_id: str) -> bool:
        return demand_id in self._defs
