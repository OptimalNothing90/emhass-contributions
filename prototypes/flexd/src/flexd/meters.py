"""Readings of power meters, turned into what the household would otherwise report: the
machine runs, the machine is done. And into profiles (flexd.learned)."""

import contextlib
import functools
import logging
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Annotated

from pydantic import Field, TypeAdapter

from flexd.devices import DeviceManager
from flexd.errors import Refused, Unknown
from flexd.metering import BIN, IDLE_W, PAUSE, SAME, Meter, Run
from flexd.storage import read_json, write_json

log = logging.getLogger(__name__)

SOURCE = "meter"


_FILE = TypeAdapter(
    dict[str, Annotated[float, Field(ge=0, le=IDLE_W * SAME, allow_inf_nan=False)]]
)


@dataclass
class _Watched:
    meter: Meter = field(default_factory=Meter)
    need: str | None = None  # the need this run was reported for
    reported: datetime | None = None  # the start of the last run that was
    # recorded readings can teach a program and say nothing about now
    is_live: bool = False
    was_live: bool = False  # while the machine was on
    compared: int = 0  # BINs of this run that were compared with the programs
    over_at: datetime | None = None  # by the only program it can be
    # start and end must reach the registry in their order
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass
class EndRun:
    need: str
    end: Callable[[datetime], Run | None]

    def __call__(self, now: datetime) -> None:
        self.end(now)


class Meters:
    def __init__(self, devices: DeviceManager, path: Path | None = None):
        self._devices = devices
        # what each machine draws while it does nothing takes hours to find out
        self._path = path
        self._idle: dict[str, float] = (
            path and read_json(path, _FILE.validate_python)
        ) or {}
        self._watched: dict[str, _Watched] = {}
        self._lock = threading.Lock()  # of the dict

    def feed(self, device: str, watts: float, *, at: datetime, now: datetime) -> None:
        if not self._devices.knows(device):
            raise Unknown(f"unknown device {device!r}")
        with self._lock:
            if device not in self._watched:
                meter = Meter(idle_w=self._idle.get(device, 0.0))
                self._watched[device] = _Watched(meter)
            watched = self._watched[device]

        def reading(meter: Meter) -> Run | None:
            if watts > meter.on_w and not meter.is_on and watched.need:
                if self._devices.is_loaded_again(watched.need, now):
                    self._cut(device, watched, now)
            return meter.feed(at, watts)

        with watched.lock:
            newest = watched.meter.newest
            if newest is not None and at <= newest:
                return  # late or twice
            watched.is_live = now - at <= BIN
            if watts > watched.meter.on_w:
                watched.was_live |= watched.is_live
            self._step(device, watched, reading, now)

    def forget(self, device: str) -> None:
        """Removed: another machine may get its name."""
        with self._lock:
            self._watched.pop(device, None)
        self._keep_idle(device, 0.0)

    def _keep_idle(self, device: str, watts: float) -> None:
        with self._lock:  # two machines may find theirs at the same moment
            before = self._idle.get(device, 0.0)
            if abs(watts - before) <= 0.1 * before:
                return
            self._idle = self._idle | {device: watts}
            if self._path is None:
                return
            try:
                write_json(self._path, self._idle)
            except OSError as exc:  # it is found out again
                log.error("what %s draws at rest cannot be kept: %s", device, exc)

    @contextlib.contextmanager
    def at_rest(self, device: str, now: datetime) -> Iterator["EndRun | None"]:
        """For somebody who says that the machine is loaded: how to end the run its meter
        has seen, when the machine has done nothing for a while, else None. No reading
        comes in between."""
        with self._lock:
            watched = self._watched.get(device)
        if watched is None:
            yield None
            return
        with watched.lock:
            rests = watched.need and watched.meter.rests_for(now) >= PAUSE
            end = functools.partial(self._cut, device, watched)
            yield EndRun(watched.need, end) if rests else None

    def draws(self, device: str) -> bool:
        """Does a run draw power, as far as its meter knows? The last reading holds as long
        as for the end of a run; not when it has been on for longer than any program."""
        with self._lock:
            watched = self._watched.get(device)
        if watched is None:
            return False
        with watched.lock:
            meter = watched.meter
            return meter.is_running and meter.is_on and not meter.endless

    def _cut(
        self, device: str, watched: _Watched, now: datetime, at: datetime | None = None
    ) -> Run | None:
        """See Meter.cut. The caller holds the lock."""
        if run := watched.meter.cut(now, at):
            self._ended(device, watched, run, now)
        return run

    def tick(self, now: datetime) -> None:
        """What time alone decides: meters that only send changes say nothing after the
        end of a run."""
        with self._lock:
            known = self._devices.knows
            self._watched = {k: w for k, w in self._watched.items() if known(k)}
            watched = list(self._watched.items())
        for device, one in watched:
            with one.lock:
                self._step(device, one, lambda meter: self._decide(one, now), now)
                # also in a pause: nobody knows yet whether it is the end
                if one.need and one.meter.is_running:
                    self._runs_on(one, now)

    @staticmethod
    def _decide(watched: _Watched, now: datetime) -> Run | None:
        """When the time of its program is up, a short rest is the end."""
        meter, over_at = watched.meter, watched.over_at
        if over_at and now >= over_at and meter.rests_for(now) >= BIN:
            return meter.cut(now)
        return meter.tick(now)

    def _step(
        self,
        device: str,
        watched: _Watched,
        move: Callable[[Meter], Run | None],
        now: datetime,
    ) -> None:
        """The caller holds the lock."""
        meter, rested = watched.meter, watched.meter.rested_since
        ended = move(meter)
        self._keep_idle(device, round(meter.idle_w))
        if ended is not None:
            # so short that it was over before it was one for certain
            if watched.was_live and watched.reported != ended.start:
                self._report(device, watched, ended.start, rested, now)
            watched.was_live = False
            self._ended(device, watched, ended, now)
        runs = watched.is_live and meter.is_running and meter.is_on
        if runs and watched.reported != meter.start:
            self._report(device, watched, meter.start, meter.rested_since, now)
        if runs and watched.need:
            self._compare(device, watched, now)

    def _report(self, device: str, watched: _Watched, since, rested, now) -> None:
        watched.reported = since
        try:
            need = self._devices.seen_running(
                device, SOURCE, since, rested_since=rested, now=now
            )
            watched.need = need.id
        except Refused as exc:
            log.warning("%s runs, says its meter, but: %s", device, exc)

    def _compare(self, device: str, watched: _Watched, now: datetime) -> None:
        """A new BIN can say something new, a new reading alone does not."""
        meter = watched.meter
        bins = (now - meter.start) // BIN
        if bins == watched.compared:
            return
        watched.compared, watched.over_at = bins, None
        course = meter.seen_until_now(now)
        before = course and meter.next_load(now)
        with contextlib.suppress(Refused):
            if (
                before
                and self._devices.is_next_load(watched.need, *before, course, now=now)
                and (run := self._cut(device, watched, now, before[0].end))
            ):
                if meter.start and meter.is_running:
                    self._report(device, watched, meter.start, run.end, now)
                return
        if course:
            seen = {"begun": meter.rested_since is not None, "blur_wh": meter.blur_wh()}
            with contextlib.suppress(Refused):  # the need is too old to be kept
                watched.over_at = self._devices.compare(
                    watched.need, meter.start, course, **seen, now=now
                )

    def _runs_on(self, watched: _Watched, now: datetime) -> None:
        meter = watched.meter
        with contextlib.suppress(Refused):  # the need is too old to be kept
            course = [] if meter.endless else meter.so_far(now)
            self._devices.runs_on(watched.need, meter.start, course, now=now)

    def _ended(self, device: str, watched: _Watched, run: Run, now: datetime) -> None:
        need, watched.need = watched.need, None
        watched.compared, watched.over_at = 0, None
        try:
            self._devices.seen_to_end(device, need, run, now=now)
        except Refused as exc:  # removed a moment ago
            log.warning("a run of %s is lost: %s", device, exc)
