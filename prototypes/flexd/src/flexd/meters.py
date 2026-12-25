"""Readings of power meters, turned into what the household would otherwise report: the
machine runs, the machine is done. And into profiles (flexd.learned)."""

import contextlib
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from flexd.devices import DeviceManager
from flexd.errors import Refused, Unknown
from flexd.metering import BIN, Meter, Run

log = logging.getLogger(__name__)

SOURCE = "meter"


@dataclass
class _Watched:
    meter: Meter = field(default_factory=Meter)
    need: str | None = None  # the need this run was reported for
    reported: datetime | None = None  # the start of the last run that was
    # recorded readings can teach a program and say nothing about now
    is_live: bool = False
    # start and end must reach the registry in their order
    lock: threading.Lock = field(default_factory=threading.Lock)


class Meters:
    def __init__(self, devices: DeviceManager):
        self._devices = devices
        self._watched: dict[str, _Watched] = {}
        self._lock = threading.Lock()  # of the dict

    def feed(self, device: str, watts: float, *, at: datetime, now: datetime) -> None:
        if not self._devices.knows(device):
            raise Unknown(f"unknown device {device!r}")
        with self._lock:
            watched = self._watched.setdefault(device, _Watched())

        def reading(meter: Meter) -> Run | None:
            if watts > meter.on_w and not meter.is_on and watched.need:
                if self._devices.is_loaded_again(watched.need, now):
                    if run := meter.cut():
                        self._ended(device, watched, run, now)
            return meter.feed(at, watts)

        with watched.lock:
            watched.is_live = now - at <= BIN
            self._step(device, watched, reading, now)

    def tick(self, now: datetime) -> None:
        """What time alone decides: meters that only send changes say nothing after the
        end of a run."""
        with self._lock:
            known = self._devices.knows
            self._watched = {k: w for k, w in self._watched.items() if known(k)}
            watched = list(self._watched.items())
        for device, one in watched:
            with one.lock:
                self._step(device, one, lambda meter: meter.tick(now), now)
                if one.need and one.meter.is_running and one.meter.is_on:
                    self._runs_on(one, now)

    def _step(
        self,
        device: str,
        watched: _Watched,
        move: Callable[[Meter], Run | None],
        now: datetime,
    ) -> None:
        """The caller holds the lock."""
        meter = watched.meter
        ended = move(meter)
        if ended is not None:
            self._ended(device, watched, ended, now)
        runs = watched.is_live and meter.is_running and meter.is_on
        if not runs or watched.reported == meter.start:
            return
        watched.reported = meter.start
        try:
            need = self._devices.seen_running(
                device, SOURCE, meter.start, rested_since=meter.rested_since, now=now
            )
            watched.need = need.id
        except Refused as exc:
            log.warning("%s runs, says its meter, but: %s", device, exc)

    def _runs_on(self, watched: _Watched, now: datetime) -> None:
        meter = watched.meter
        with contextlib.suppress(Refused):  # the need is too old to be kept
            course = [] if meter.endless else meter.so_far(now)
            self._devices.runs_on(watched.need, meter.start, course, now=now)

    def _ended(self, device: str, watched: _Watched, run: Run, now: datetime) -> None:
        need, watched.need = watched.need, None
        try:
            self._devices.seen_to_end(device, need, run, now=now)
        except Refused as exc:  # removed a moment ago
            log.warning("a run of %s is lost: %s", device, exc)
