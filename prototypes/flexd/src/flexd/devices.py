"""The machines of a household: announce a need, take a time, report what happened.

Devices come from flexd.yaml, their needs live in the registry (flexd.needs). Any client
may report on any device: they are the household's, and a machine that runs is running
whoever says so. `source` records who announced it.
"""

import logging
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from flexd.config import DeadlineRule, DeviceDefinition, TemplateDefinition
from flexd.errors import Conflict, Invalid, Unknown
from flexd.localtime import (
    RuleConflict,
    match_rule,
    next_local,
    parse_when,
    rule_times,
)
from flexd.models import Demand, parse_generated_at
from flexd.needs import JUST_NOW, Program, ProgramNeed, State, dated_quiet

log = logging.getLogger(__name__)

MAX_AHEAD = timedelta(days=7)
# a client may repeat "it runs" a little longer than the program should take
STILL_THE_SAME = timedelta(minutes=30)


class TemplateRunWithdrawn(Conflict):
    """The run was withdrawn while it was being triggered again. Trigger once more."""


class DeviceManager:
    def __init__(
        self,
        definitions: list[DeviceDefinition],
        *,
        tz: str,
        registry,
        templates: list[TemplateDefinition] = [],  # noqa: B006 - only read
        default_ttl_s: int = 3600,
        deadline_rules: list[DeadlineRule] = [],  # noqa: B006 - only read
        planner=None,
        on_change=None,
    ):
        self._defs = {d.id: d for d in definitions}
        self._tz = ZoneInfo(tz)
        self._registry = registry
        self._templates, self._ttl_s = {t.id: t for t in templates}, default_ttl_s
        self._rules = deadline_rules
        self._planner = planner  # flexd.joint; None: no times are suggested
        self._on_change = on_change  # called when there is something new to plan
        # find-then-write must be one step: a button pressed twice is two requests
        self._lock = threading.Lock()

    @contextmanager
    def _changing(self, now: datetime):
        """One change at a time; a new solve when it concerns the plan."""
        with self._lock:
            before = self._registry.snapshot(now).generation
            yield
            changed = self._registry.snapshot(now).generation != before
        if changed and self._on_change is not None:
            self._on_change()

    # -- announce ----------------------------------------------------------------------
    def announce(
        self,
        device_id: str,
        *,
        source: str,
        now: datetime,
        program: str | None = None,
        ready_by: str | None = None,
        not_before: str | None = None,
    ) -> tuple[ProgramNeed, bool]:
        """(need, is it new). Times are ISO 8601 with an offset or HH:MM. While the device
        has a need that has not ended, pressing again changes nothing."""
        with self._changing(now):
            defn = self._device(device_id)
            chosen = self._program(defn, program)
            last = self._newest(device_id, now)
            if last is not None and last.is_live:
                return last, False
            opens, finish = self._times(defn, ready_by, not_before, now)
            need = self._new(
                defn, chosen, source, now, ready_by=finish, not_before=opens
            )
            if need.latest_start is None:
                raise Invalid(
                    f"{chosen.id} takes {chosen.duration} and does not fit between "
                    f"not_before {self.iso(opens)} and ready_by {self.iso(finish)}"
                    + (" outside the quiet windows" if need.quiet else "")
                )
            too_late = need.latest_start < now
            if too_late and last is not None and last.state is State.MISSED:
                if last.ready_by == need.ready_by:
                    return last, False  # pressed again, and still too late
            return self._registry.add_program_need(need, now, self._defs), True

    def _device(self, device_id: str) -> DeviceDefinition:
        try:
            return self._defs[device_id]
        except KeyError:
            raise Unknown(f"unknown device {device_id!r}") from None

    @staticmethod
    def _program(defn: DeviceDefinition, name: str | None) -> Program:
        name = name or defn.default_program
        for program in defn.programs:
            if program.id == name:
                return program
        raise Unknown(f"device {defn.id} has no program {name!r}")

    def _times(
        self,
        defn: DeviceDefinition,
        ready_by: str | None,
        not_before: str | None,
        now: datetime,
    ) -> tuple[datetime | None, datetime]:
        opens = None
        if ready_by is not None:
            finish = parse_when(ready_by, now, self._tz)
        else:
            rule = match_rule(
                self._rules if defn.deadline_rules is None else defn.deadline_rules,
                now,
                self._tz,
            )
            if rule is None:
                raise Invalid(
                    f"device {defn.id} has no deadline rule for this time of day; say "
                    "ready_by"
                )
            opens, finish = rule_times(rule, now, self._tz)
        if not_before is not None:
            opens = parse_when(not_before, now, self._tz)
        if finish > now + MAX_AHEAD:
            raise Invalid("ready_by is more than 7 days ahead")
        return opens, finish

    def _new(self, defn, program, source, now, *, ready_by, not_before=None, **state):
        return ProgramNeed(
            id=defn.id,  # the registry gives each run its own
            device=defn.id,
            source=source,
            program=program.model_copy(deep=True),
            ready_by=ready_by,
            not_before=not_before,
            quiet=dated_quiet(defn.quiet, self._tz, now, ready_by),
            announced_at=now,
            **state,
        )

    # -- templates, the way before devices --------------------------------------------
    def start_template(self, template_id: str, *, source: str, now: datetime) -> Demand:
        """A demand with the times its rules give. While its run is still pending, a
        trigger only keeps it alive: a flapping signal must not move the deadline."""
        try:
            defn = self._templates[template_id]
        except KeyError:
            raise Unknown(f"unknown template {template_id!r}") from None
        run = self._registry.get(template_id)
        if run is not None and min(run.deadline, run.expires_at) > now:
            try:
                return self._registry.refresh(template_id, source=source, now=now)
            except Unknown as exc:
                raise TemplateRunWithdrawn(
                    f"template run {template_id!r} was withdrawn while being "
                    "re-triggered; trigger again to start a new run"
                ) from exc
        rule = match_rule(defn.deadline_rules, now, self._tz)
        opens, deadline = None, now + timedelta(hours=defn.default_finish_in_h)
        if rule is not None:
            try:
                opens, deadline = rule_times(rule, now, self._tz)
            except RuleConflict as exc:
                log.warning("template %s: %s; ignored", defn.id, exc)
                deadline = next_local(rule.finish_by, now, self._tz)
        demand = Demand(
            id=template_id,
            source=source,
            type=defn.type,
            energy_target_wh=defn.energy_wh,
            nominal_power_w=defn.nominal_power_w,
            interruptible=defn.interruptible,
            modulating=defn.modulating,
            window_start=opens,
            deadline=deadline,
            expires_at=deadline + timedelta(seconds=self._ttl_s),
            ttl_s=self._ttl_s,  # what a refresh adds, not the time to the deadline
        )
        return self._registry.upsert(demand, now=now)

    # -- reports -----------------------------------------------------------------------
    def _newest(
        self, device_id: str, now: datetime, house: list[ProgramNeed] | None = None
    ) -> ProgramNeed | None:
        """The one that is live, else the last one."""
        if house is None:
            house = self._registry.program_needs(now)
        needs = [n for n in house if n.device == device_id]
        return max(needs, key=lambda n: (n.is_live, n.revision), default=None)

    def _find(self, target: str, now: datetime) -> ProgramNeed | None:
        """The newest one of a device, or by the id of a need; None when a known device
        has none."""
        if target in self._defs:
            return self._newest(target, now)
        for need in self._registry.program_needs(now):
            if need.id == target:
                return need
        raise Unknown(f"no need or device {target!r}")

    def _require(self, target: str, now: datetime) -> ProgramNeed:
        need = self._find(target, now)
        if need is None:
            raise Unknown(f"device {target!r} has announced nothing")
        return need

    def set(self, target: str, *, start: str, now: datetime) -> ProgramNeed:
        """The household has taken this time, for instance as the machine's own delay."""
        with self._changing(now):
            need = self._require(target, now)
            if need.state not in (State.OPEN, State.SET, State.MISSED):
                raise Conflict(f"{need.id} is {need.state}; its start cannot be set")
            newest = self._newest(need.device, now)
            if newest.id != need.id and newest.is_live:
                raise Conflict(f"{need.id} has ended; {newest.id} is the one to set")
            at = now if start == "now" else parse_when(start, now, self._tz)
            if at < now - JUST_NOW:
                raise Invalid(
                    f"{self.iso(at)} has passed; report the machine as running instead"
                )
            if at > now + MAX_AHEAD:
                raise Invalid("start is more than 7 days ahead")
            return self._registry.update_program_need(
                need.id,
                now,
                state=State.SET,
                chosen_start=at,
                execution_unknown=False,
                ended_at=None,
            )

    def running(
        self,
        target: str,
        *,
        source: str,
        now: datetime,
        started_at: str | None = None,
        program: str | None = None,
    ) -> ProgramNeed:
        """It runs, since `started_at` or now. Always accepted, also after `missed` and
        without an announcement: a registry that says otherwise is wrong. Repeating the
        report changes nothing."""
        with self._changing(now):
            at = now
            if started_at is not None:
                try:
                    at = parse_generated_at(started_at, field="started_at")
                    at = at.astimezone(UTC)
                except OverflowError as exc:
                    raise Invalid(f"started_at {started_at!r} is out of range") from exc
                if at > now + JUST_NOW:
                    raise Invalid("started_at lies in the future")
            need = self._find(target, now)
            if need is not None:
                # one machine, one run: a report on an old need is about the current one
                newest = self._newest(need.device, now)
                need = newest if newest.is_live else need
                if self._is_repeated(need, now, None if started_at is None else at):
                    return need
                over = need.state is State.DONE and not need.execution_unknown
                if over or need.state is State.CANCELLED:
                    target, need = need.device, None  # it has been started again
                elif at + need.program.duration < need.announced_at:
                    raise Invalid(
                        f"started_at {self.iso(at)} belongs to an earlier run than "
                        f"{need.id}"
                    )
            if need is None:
                defn = self._device(target)
                chosen = self._program(defn, program)
                try:
                    _, finish = self._times(defn, None, None, now)
                except Invalid:  # nobody said by when
                    finish = at + chosen.duration
                run = {"state": State.RUNNING, "chosen_start": at, "actual_start": at}
                need = self._new(defn, chosen, source, now, ready_by=finish, **run)
                return self._registry.add_program_need(need, now, self._defs)
            return self._registry.update_program_need(
                need.id,
                now,
                state=State.RUNNING,
                actual_start=at,
                execution_unknown=False,
                ended_at=None,
            )

    @staticmethod
    def _is_repeated(need: ProgramNeed, now: datetime, at: datetime | None) -> bool:
        """The same report once more: this start is known, or no start is named while the
        machine runs, or shortly after its time was up without anybody saying `done`."""
        if need.actual_start is None or need.state is State.CANCELLED:
            return False
        if at is not None:
            return abs(at - need.actual_start) <= JUST_NOW
        by_clock = need.state is State.DONE and need.ended_at == need.end
        return need.state is State.RUNNING or (
            by_clock and now - need.end < STILL_THE_SAME
        )

    def done(self, target: str, *, now: datetime) -> ProgramNeed:
        with self._changing(now):
            need = self._require(target, now)
            if need.state is State.CANCELLED:
                raise Conflict(f"{need.id} is cancelled")
            if need.state is State.DONE and not need.execution_unknown:
                return need
            return self._registry.update_program_need(
                need.id,
                now,
                state=State.DONE,
                ended_at=need.ended_at or now,
                execution_unknown=False,
            )

    def cancel(self, target: str, *, now: datetime) -> ProgramNeed:
        with self._changing(now):
            need = self._require(target, now)
            if need.state is State.CANCELLED:
                return need
            if not need.is_live:
                raise Conflict(f"{need.id} is {need.state}")
            return self._registry.update_program_need(
                need.id, now, state=State.CANCELLED, ended_at=now
            )

    # -- what clients see --------------------------------------------------------------
    def devices(self, now: datetime) -> list[dict]:
        house = self._registry.program_needs(now)
        times = self._start_times(house, now)
        return [
            {
                "id": d.id,
                "name": d.name or d.id,
                "programs": [p.id for p in d.programs],
                "default_program": d.default_program,
                "need": need and self.describe(need, now, times),
            }
            for d in self._defs.values()
            for need in [self._newest(d.id, now, house)]
        ]

    def newest(self, device_id: str, now: datetime) -> dict | None:
        self._device(device_id)
        need = self._newest(device_id, now)
        return None if need is None else self.describe(need, now)

    def describe_all(
        self, house: list[ProgramNeed], now: datetime, *, ended: bool = False
    ) -> list[dict]:
        times = self._start_times(house, now)
        return [self.describe(n, now, times) for n in house if ended or n.is_live]

    def describe(
        self, need: ProgramNeed, now: datetime, times: dict | None = None
    ) -> dict:
        """`times` from _start_times; an answer about several needs has to read them once,
        so that all are from one plan."""
        program, latest = need.program, need.latest_start
        if times is None:
            times = self._start_times(self._registry.program_needs(now), now)
        start, reason = times.get(need.id) or (
            need.start if need.is_live else None,
            self._reason(need, now),
        )
        return {
            "id": need.id,
            "device": need.device,
            "source": need.source,
            "state": need.state,
            # while open the suggestion, then the time that was taken or reported
            "start_at": self.iso(start),
            "ready_at": self.iso(start and start + program.duration),
            "latest_start": self.iso(latest),
            "ready_by": self.iso(need.ready_by),
            "not_before": self.iso(need.not_before),
            "chosen_start": self.iso(need.chosen_start),
            "actual_start": self.iso(need.actual_start),
            "misses_ready_by": need.misses_ready_by,
            "execution_unknown": need.execution_unknown,
            "estimate": program.is_estimate,
            "reason": reason,
            "requirement": {
                "kind": "program",
                "program": program.id,
                "duration_min": program.duration / timedelta(minutes=1),
                "origin": program.origin,
                **program.model_dump(
                    include={"profile_w", "step_min", "energy_wh", "peak_w"},
                    exclude_none=True,
                ),
            },
        }

    def _start_times(self, house: list[ProgramNeed], now: datetime) -> dict:
        return {} if self._planner is None else self._planner.times(house, now)

    def _reason(self, need: ProgramNeed, now: datetime) -> str | None:
        if need.state is State.OPEN:
            return "no start time planned yet"
        if need.state is State.MISSED:
            return (
                f"the last start to be ready by {self.iso(need.ready_by)} was "
                f"{self.iso(need.latest_start)}; started now it would be ready at "
                f"{self.iso(now + need.program.duration)}"
            )
        if need.is_live and need.misses_ready_by:
            return f"ready at {self.iso(need.end)}, after {self.iso(need.ready_by)}"
        return None

    def iso(self, at: datetime | None) -> str | None:
        """Dated, with the offset of the household's clock: never a bare time of day."""
        if at is None:
            return None
        return at.astimezone(self._tz).isoformat(timespec="seconds")
