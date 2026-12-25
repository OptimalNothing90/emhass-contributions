"""Machine programs: a fixed course of power that runs once, in one piece.

EMHASS plans one as a sequence load, a list of powers in the place of the nominal power
(audits/2026-12-25-appliance-model.md). A window shorter than the program makes the plan of
the whole house infeasible, a program longer than the horizon is cut off without a word,
and zero hours do not switch it off. What does not fit is therefore never sent.
"""

import json
import logging
import math
import os
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from flexd.models import ID_PATTERN, MAX_ENERGY_WH, MAX_POWER_W
from flexd.registry import OwnershipError, RegistryFull

log = logging.getLogger(__name__)

MAX_DURATION_MIN = 24 * 60


class Program(BaseModel):
    """Either `profile_w` with `step_min` per entry, or energy and duration. Without a
    duration nobody can say when to start, so there is no third form."""

    model_config = ConfigDict(extra="forbid")

    profile_w: list[float] | None = Field(default=None, min_length=1, max_length=1440)
    step_min: float | None = Field(default=None, gt=0, le=MAX_DURATION_MIN)
    energy_wh: float | None = Field(default=None, gt=0, le=MAX_ENERGY_WH)
    duration_min: float | None = Field(default=None, gt=0, le=MAX_DURATION_MIN)

    @model_validator(mode="after")
    def _one_form(self):
        by_profile = self.profile_w is not None and self.step_min is not None
        by_energy = self.energy_wh is not None and self.duration_min is not None
        if by_profile == by_energy or len(self.model_dump(exclude_none=True)) != 2:
            raise ValueError(
                "a program is profile_w with step_min, or energy_wh with duration_min"
            )
        if self.duration > timedelta(minutes=MAX_DURATION_MIN):
            raise ValueError("a program must not be longer than 24 h")
        if not all(0 <= w <= MAX_POWER_W for w in self.powers) or not any(self.powers):
            raise ValueError(
                f"powers must be from 0 to {MAX_POWER_W:.0f} W and not all 0"
            )
        return self

    @property
    def is_estimate(self) -> bool:
        """Mean power only: the real peaks, and with them cost and limits, are unknown."""
        return self.profile_w is None

    @property
    def powers(self) -> list[float]:
        return self.profile_w or [self.energy_wh / (self.duration_min / 60)]

    @property
    def duration(self) -> timedelta:
        minutes = (
            self.duration_min
            if self.profile_w is None
            else self.step_min * len(self.profile_w)
        )
        return timedelta(minutes=minutes)

    def on_grid(self, step: timedelta, offset: timedelta = timedelta(0)) -> list[float]:
        """Mean watts per grid step when the program begins `offset` after the start of
        the first one. The energy is the program's own; the outer steps may be partly
        idle. A negative offset leaves out what lies before the first step."""
        entry = self.duration / len(self.powers)
        steps = math.ceil((offset + self.duration) / step - 1e-9)
        out = [0.0] * max(0, steps)
        for i, watts in enumerate(self.powers):
            begin, end = offset + i * entry, offset + (i + 1) * entry
            for k in range(max(0, int(begin / step)), len(out)):
                overlap = min(end, (k + 1) * step) - max(begin, k * step)
                if overlap <= timedelta(0):
                    break
                out[k] += watts * (overlap / step)
        return [round(w, 3) for w in out]


@dataclass(frozen=True)
class Sequence:
    """One sequence load of a request: its powers and its window, in steps of the plan."""

    powers: list[float]
    start: int
    end: int


class Run(BaseModel):
    """A run the household has decided on. flexd never moves it."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=ID_PATTERN)
    source: str = Field(pattern=ID_PATTERN)
    program: Program
    chosen_start: AwareDatetime
    # what really happened; without a report the machine's own timer kept the time
    actual_start: AwareDatetime | None = None
    ready_by: AwareDatetime | None = None

    @field_validator("chosen_start", "actual_start", "ready_by")
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        return None if v is None else v.astimezone(UTC)

    @property
    def start(self) -> datetime:
        return self.actual_start or self.chosen_start

    @property
    def end(self) -> datetime:
        return self.start + self.program.duration

    @property
    def misses_ready_by(self) -> bool:
        return self.ready_by is not None and self.end > self.ready_by

    def state(self, now: datetime) -> str:
        if now < self.start:
            return "planned"
        return "running" if now < self.end else "finished"

    def sequence(
        self, anchor: datetime, step: timedelta, horizon_steps: int
    ) -> Sequence | None:
        """Its place in a plan that begins at `anchor`; None when no part lies in it. The
        window has exactly the length of what is left, which keeps it in place. A running
        program is cut by time, because it need not have begun on a step."""
        first = max(0, math.floor((self.start - anchor) / step))
        powers = self.program.on_grid(step, self.start - (anchor + first * step))
        powers = powers[: max(0, horizon_steps - first)]
        if not any(powers):
            return None
        return Sequence(powers, first, first + len(powers))


class RunStore:
    """Confirmed runs, persisted so that a restart does not forget a running machine."""

    def __init__(self, path: Path, *, max_runs: int = 32):
        self._path = Path(path)
        self._max = max_runs
        self._lock = threading.Lock()  # REST threadpool vs event loop
        self._runs: dict[str, Run] = {}
        if not self._path.exists():
            return
        try:
            entries = json.loads(self._path.read_text(encoding="utf-8"))["runs"]
            self._runs = {r.id: r for r in map(Run.model_validate, entries)}
        except (OSError, ValueError, TypeError, KeyError):
            log.exception("runs file %s unreadable; starting without runs", self._path)

    def _save(self) -> None:
        tmp = self._path.with_suffix(".tmp")
        runs = [r.model_dump(mode="json") for r in self._runs.values()]
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"runs": runs}, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self._path)

    def active(self, now: datetime) -> list[Run]:
        """Planned and running ones, by id. Never writes: asking for a start must not
        change a file. Finished runs leave it with the next write."""
        with self._lock:
            runs = [r for r in self._runs.values() if now < r.end]
        return sorted(runs, key=lambda r: r.id)

    def get(self, run_id: str, now: datetime) -> Run | None:
        return next((r for r in self.active(now) if r.id == run_id), None)

    def check_owner(self, run_id: str, source: str, now: datetime) -> Run | None:
        run = self.get(run_id, now)
        if run is not None and run.source != source:
            raise OwnershipError(f"{run_id} is owned by {run.source!r}, not {source!r}")
        return run

    def put(self, run: Run, now: datetime) -> None:
        self.check_owner(run.id, run.source, now)
        with self._lock:
            kept = {k: r for k, r in self._runs.items() if now < r.end}
            if run.id not in kept and len(kept) >= self._max:
                raise RegistryFull(f"{len(kept)} runs are confirmed; that is the limit")
            self._runs = kept | {run.id: run}
            self._save()

    def remove(self, run_id: str, source: str, now: datetime) -> None:
        """Cancelled, or finished early. KeyError when there is none."""
        if self.check_owner(run_id, source, now) is None:
            raise KeyError(run_id)
        with self._lock:
            self._runs.pop(run_id, None)
            self._save()
