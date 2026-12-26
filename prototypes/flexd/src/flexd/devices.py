"""The machines of a household: announce a need, take a time, report what happened.

A device is described in flexd.yaml or was saved by a client; each has one owner, and what
the file describes is only changed there. Needs live in the registry (flexd.needs). Any client
may report on any device: they are the household's, and a machine that runs is running
whoever says so. `source` records who announced it.
"""

import contextlib
import hashlib
import json
import logging
import threading
from collections.abc import Container
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from flexd.config import DeadlineRule, DeviceDefinition, TemplateDefinition
from flexd.device_types import ATTENDED, SMALL_LOADS
from flexd.errors import ChangedSince, Conflict, Invalid, Unknown
from flexd.joint import Shown
from flexd.learned import Group, Learned, SeenRun, choose, is_like, recognise
from flexd.localtime import (
    RuleConflict,
    absences,
    match_rule,
    next_local,
    parse_when,
    rule_times,
)
from flexd.metering import BIN, MAX_BINS, QUIET, Run
from flexd.models import Demand, parse_generated_at
from flexd.needs import (
    ANY,
    JUST_NOW,
    PLANNING,
    Program,
    ProgramNeed,
    State,
    dated_quiet,
    in_machine,
    is_taken,
    queue_of,
    turns,
    suggested,
)
from flexd.registry import KEEP_ENDED
from flexd.storage import read_json, write_json

log = logging.getLogger(__name__)

MAX_AHEAD = timedelta(days=7)
MAX_DEVICES = 100
# a client may repeat "it runs" a little longer than the program should take
STILL_THE_SAME = timedelta(minutes=30)
MAX_QUEUED = 10  # loads that wait for one machine
DOUBLE_PRESS = timedelta(seconds=5)  # "one more load" twice in this time is one
# Who can take out the washing when nobody has said when somebody is at home; and how long
# it may lie in the drum before.
BY_DAY = ["06:00-22:00"]
MAY_LIE = timedelta(minutes=45)
# a load whose turn comes too late for its "ready by" is late, and not forgotten
LATE = timedelta(hours=2)


class TemplateRunWithdrawn(Conflict):
    """The run was withdrawn while it was being triggered again. Trigger once more."""


def as_json(device: DeviceDefinition) -> dict:
    return device.model_dump(mode="json", exclude_none=True)


def version_of(device: DeviceDefinition) -> str:
    """Another one after every change."""
    text = json.dumps(as_json(device), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def in_short(exc: ValidationError) -> str:
    """Where and what, without repeating the input."""
    return "; ".join(
        f"{'.'.join(map(str, e['loc'])) or 'device'}: {e['msg']}" for e in exc.errors()
    )


def programs_in_short(definition: dict) -> list[dict]:
    """How long and how much, instead of whole profiles."""
    return [
        {
            "id": p.id,
            "duration_min": round(p.duration / timedelta(minutes=1)),
            "energy_wh": round(p.mean_w * (p.duration / timedelta(hours=1))),
            "estimate": p.is_estimate,
        }
        for p in DeviceDefinition.model_validate(definition).programs
    ]


def said_state(need: ProgramNeed) -> str:
    """The state for people: `done` only when somebody or a meter has said so. For the plan
    the machine is free either way."""
    if not need.ended_by_clock:
        return need.state
    return "unconfirmed" if need.execution_unknown else "probably-done"


def _phase(
    need: ProgramNeed, start: datetime | None, reason: str | None, now: datetime
) -> str:
    """The state, and for a machine that waits what it waits for: `planning`, `no-time`,
    `suggested`, `now`, or `unconfirmed` when a time that was taken has come and nobody
    said that it runs."""
    if need.execution_unknown:
        return "unconfirmed"
    if need.state is not State.OPEN:
        return said_state(need)
    if start is None:
        return "planning" if reason == PLANNING else "no-time"
    return "suggested" if start > now else "now"


# A machine that flexd has not seen running yet. The run goes on for as long as the meter
# says so (DeviceManager.runs_on); nobody can tell its end.
UNKNOWN = Program(
    id="unknown", energy_wh=100, duration_min=QUIET / JUST_NOW, origin="unknown"
)


def _bins_before(need: ProgramNeed, since: datetime) -> int:
    """How much of the run nobody measured, because flexd or the meter was away."""
    return max(round((since - need.actual_start) / BIN), 0)


def past_instant(value: str, field: str, now: datetime) -> datetime:
    """When something was, as a client says it."""
    try:
        at = parse_generated_at(value, field=field).astimezone(UTC)
    except OverflowError as exc:
        raise Invalid(f"{field} {value!r} is out of range") from exc
    if at > now + JUST_NOW:
        raise Invalid(f"{field} lies in the future")
    return at


class DeviceManager:
    def __init__(
        self,
        definitions: list[DeviceDefinition],
        *,
        tz: str,
        registry,
        templates: list[TemplateDefinition] = [],  # noqa: B006 - only read
        path: Path | None = None,
        reserved: Container[str] = (),
        default_ttl_s: int = 3600,
        deadline_rules: list[DeadlineRule] = [],  # noqa: B006 - only read
        at_home: list[str] = [],  # noqa: B006 - only read
        planner=None,
        on_change=None,
        learned: Learned | None = None,
    ):
        self.learned = learned or Learned(None)
        self._from_file = {d.id: d for d in definitions}
        self._path = path  # None: nothing can be saved
        self._reserved = reserved  # ids of templates and standing demands
        self._saved = self._load()
        self._tz = ZoneInfo(tz)
        self._registry = registry
        self._templates, self._ttl_s = {t.id: t for t in templates}, default_ttl_s
        self._rules, self._at_home = deadline_rules, at_home
        registry.at_its_turn = self._at_its_turn
        self._planner = planner  # flexd.joint; None: no times are suggested
        self._on_change = on_change  # called when there is something new to plan
        # find-then-write must be one step: a button pressed twice is two requests
        self._lock = threading.Lock()
        self.learned.check_names(self._misnamed)

    def _misnamed(self, device_id: str, group: Group) -> bool:
        """It has the name of an estimate, takes its place, and cannot be it."""
        defn = self._defs.get(device_id)
        # what was learned may be as wrong as this
        own = {p.id: p for p in defn.programs} if defn else {}
        if group.id not in own or not own[group.id].is_estimate:
            return False
        return not group.typical.is_rightly(group.id, own)

    @property
    def _defs(self) -> dict[str, DeviceDefinition]:
        free = {k: d for k, d in self._saved.items() if k not in self._reserved}
        return free | self._from_file

    def knows(self, device_id: str) -> bool:
        return device_id in self._defs

    # -- the machines themselves -------------------------------------------------------
    def _load(self) -> dict[str, DeviceDefinition]:
        def check(raw: object) -> dict[str, DeviceDefinition]:
            if not isinstance(raw, list):
                raise TypeError("not a list of devices")
            found: dict[str, DeviceDefinition] = {}
            for entry in raw:
                try:
                    device = DeviceDefinition.model_validate(entry)
                except ValidationError as exc:
                    log.error("saved device skipped: %s", in_short(exc))
                    continue
                if device.id in found:
                    raise ValueError(f"device {device.id} is in it twice")
                found[device.id] = device
            return found

        saved = {} if self._path is None else read_json(self._path, check) or {}
        for name in saved:
            if name in self._from_file or name in self._reserved:
                log.error("saved device %s: flexd.yaml uses this id and counts", name)
        return saved

    def _write(self, saved: dict[str, DeviceDefinition]) -> None:
        if self._path is None:
            raise Conflict("flexd has no place to save devices")
        kept = [as_json(d) for d in saved.values()]
        for device in kept:  # the version before can read what nobody has set
            if device["attended"] == ATTENDED.get(device.get("type"), "no"):
                del device["attended"]
        write_json(self._path, kept, backup=True)
        self._saved = saved

    def _check_saved(self, device_id: str) -> None:
        if device_id in self._from_file:
            raise Conflict(
                f"device {device_id!r} is described in flexd.yaml; change it there"
            )

    def save_device(
        self,
        device_id: str,
        definition: dict,
        *,
        now: datetime,
        keep: bool = False,
        only_new: bool = False,
        version: str | None = None,
    ) -> tuple[dict, bool]:
        """(device, is it new). Takes the place of the one before, or with `only_new` of
        none; `keep`: what is left out stays as it is instead of going back to its
        default. `version`: the one that was read before it was changed; ChangedSince when
        there is another by now. A need that is under way keeps the program it was
        announced with."""
        with self._lock:
            self._check_saved(device_id)
            if only_new and device_id in self._saved:
                raise Conflict(f"there is a device {device_id!r} already")
            there = self._saved.get(device_id)
            if version is not None and (there is None or version != version_of(there)):
                raise ChangedSince(
                    f"{device_id} was changed by somebody else meanwhile; read it again"
                )
            if keep and device_id in self._saved:
                before = as_json(self._saved[device_id])
                other_type = definition.get("type", before.get("type")) != before.get(
                    "type"
                )
                if other_type:  # brings its own programs, and times nobody has changed
                    before.pop("programs", None)
                    before.pop("any_programs", None)
                    kind, usual = before.get("type"), {"quiet": []}
                    if kind:
                        usual = as_json(DeviceDefinition(type=kind))
                    for key in ("quiet", "deadline_rules"):
                        if before.get(key) == usual.get(key):
                            before.pop(key, None)
                if other_type or "programs" in definition:
                    before.pop("default_program", None)
                definition = before | definition
            if definition.get("id", device_id) != device_id:
                raise Invalid(
                    "an id cannot change; save a new device, remove the old one"
                )
            try:
                defn = DeviceDefinition.model_validate(definition | {"id": device_id})
            except ValidationError as exc:
                raise Invalid(in_short(exc)) from exc
            runs = {n.id for n in self._registry.program_needs(now)}
            if (
                device_id in self._reserved
                or device_id in runs
                or self._registry.get(device_id)
            ):
                raise Conflict(
                    f"{device_id!r} is the id of a demand, a template or a run"
                )
            if device_id not in self._saved and len(self._defs) >= MAX_DEVICES:
                raise Conflict(f"flexd keeps at most {MAX_DEVICES} devices")
            if self._planner is not None:
                self._planner.check_fits(device_id, defn)
            for need in self._registry.program_needs(now) if defn.watch_only else ():
                waits = need.state in (State.QUEUED, State.OPEN, State.SET)
                if need.device == device_id and waits:
                    raise Conflict(f"{need.id} waits for its start; cancel it first")
            is_new = device_id not in self._saved
            self._write(self._saved | {device_id: defn})
            return self._describe_device(defn), is_new

    def remove_device(self, device_id: str, *, now: datetime) -> None:
        with self._lock:
            self._check_saved(device_id)
            self._device(device_id)
            house = self._registry.program_needs(now)
            own = [n for n in house if n.device == device_id and not n.is_over]
            if need := own[0] if own else None:
                raise Conflict(
                    f"device {device_id!r} has a need that is {need.state}; report it "
                    "done or cancel it first"
                )
            self._write({k: d for k, d in self._saved.items() if k != device_id})
            self.learned.forget(device_id)

    def _describe_device(self, d: DeviceDefinition) -> dict:
        groups = self.learned.of(d.id)  # once: somebody may name one meanwhile
        programs = self._programs(d, groups)
        return {
            "id": d.id,
            "name": d.name or d.id,
            "programs": list(programs),
            "default_program": d.default_program,
            "any_programs": [p.id for p in self._any_programs(d, groups)],
            "watch_only": d.watch_only,
            # from its power meter (flexd.learned); `used`: flexd plans with it
            "learned": [
                {
                    "id": g.id,
                    # nobody has said yet which program it was
                    "needs_name": not g.named,
                    "runs": len(g.runs),
                    "duration_min": round(g.typical.minutes),
                    "energy_wh": round(g.typical.energy_wh),
                    "last_seen": self.iso(g.runs[-1].ended_at),
                    "used": programs[g.id].origin == "learned",
                }
                for g in groups
            ],
            # "file": described in flexd.yaml and read-only here
            "origin": "file" if d.id in self._from_file else "saved",
            "definition": as_json(d),
            "version": version_of(d),
            "safety": d.safety,
        }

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
        after: str | None = None,
        transfer_min: float | None = None,
        instead_of: str | None = None,
        load: str | None = None,
        another: bool = False,
    ) -> tuple[ProgramNeed, str]:
        """(need, "new", "changed" or "unchanged"). Times are ISO 8601 with an offset or
        HH:MM. `after`: it is loaded with what comes out of that device or need,
        `transfer_min` later. While the device has a need that waits, announcing again
        changes what is said this time; the button pressed twice says nothing new. What
        somebody has decided on stays. `another`: one more load, which gets its times when
        the ones before it are done; `load`: what is in it. `instead_of`: the run whose
        place this one takes, because its meter says that the machine rests."""
        with self._changing(now):
            defn = self._device(device_id)
            if defn.watch_only:
                raise Conflict(f"{device_id} is started by hand; flexd only watches it")
            options = self._options(defn, program)
            chosen = options[0] if options else self._program(defn, program)
            last = self._newest(device_id, now)
            first = after and self._before(device_id, after, now, last, another)
            said: dict = {} if load is None else {"load": load}
            if program is not None:
                said |= {"program": chosen, "options": options, "chosen": not options}
            if first:
                said["after"] = first.id
            if transfer_min is not None:
                said["transfer_min"] = transfer_min
            over = last is not None and last.id == instead_of
            house = self._registry.program_needs(now)
            own = [n for n in house if n.device == device_id and not n.is_over]
            # one more, or the machine rests and nobody has said that the run is over
            waits = bool(queue_of(own)) and (another or over)
            waits |= another and is_taken(last) and not over
            if own and not waits and not over and last.state is not State.MISSED:
                return self._announce_again(
                    last, said, first, ready_by, not_before, now
                )
            waits |= bool(first) and first.state is State.QUEUED
            try:
                opens, finish = self._times(defn, ready_by, not_before, now)
            except Invalid:
                if not waits or ready_by or not_before:
                    raise
                opens, finish = None, now + timedelta(days=1)
            times = {"ready_by": ready_by, "not_before": not_before}
            said["said"] = [k for k, v in times.items() if v is not None]
            more = {k: v for k, v in said.items() if k not in ("program", "options")}
            with self._refusing():
                need = self._new(
                    defn,
                    chosen,
                    source,
                    now,
                    ready_by=finish,
                    not_before=opens,
                    options=options,
                    **more,
                )
            if waits:
                return self._enqueue(need, own, now)
            times = self._by_the_rules(need, first or None, now)
            need = self._if_attended(need.model_copy(update=times), now)
            self._check_possible(need, now)
            too_late = need.latest_start < now
            if too_late and last is not None and last.state is State.MISSED:
                if last.ready_by == need.ready_by:
                    return last, "unchanged"  # pressed again, and still too late
            added = self._registry.add_program_need(
                need, now, self._defs, instead_of=instead_of if over else None
            )
            return added, "new"

    def _enqueue(
        self, need: ProgramNeed, own: list[ProgramNeed], now: datetime
    ) -> tuple[ProgramNeed, str]:
        """`own`: what the machine has, and what waits for it."""
        last = max(own, key=lambda n: n.revision, default=None)
        if last is not None and now - last.announced_at < DOUBLE_PRESS:
            same = ("source", "load", "after", "transfer_min", "program", "options")
            times = [k for k in ("ready_by", "not_before") if k in need.said]
            keys = (*same, "said", *times)
            if all(getattr(last, k) == getattr(need, k) for k in keys):
                return last, "unchanged"
        if len(queue_of(own)) >= MAX_QUEUED:
            raise Conflict(f"{need.device} has {MAX_QUEUED} loads that wait already")
        if "ready_by" in need.said:
            self._check_possible(need, now)
        need = need.model_copy(update={"state": State.QUEUED})
        return self._registry.add_program_need(need, now, self._defs), "new"

    def _at_its_turn(
        self, need: ProgramNeed, first: ProgramNeed | None, now: datetime
    ) -> ProgramNeed:
        """The need with the times for this hour: those somebody has said, else by the
        rules. When they leave no time, as soon as it can be."""
        if need.device not in self._defs:
            return need
        defn, opens = self._device(need.device), now
        if first is not None and first.state is not State.CANCELLED:
            opens = max(now, self._over(first, now) + need.transfer)
        with contextlib.suppress(Invalid):  # no rule for this hour
            times = self._by_the_rules(need, first, now)
            times = times or self._windows(defn, now, need.ready_by)
            need = self._if_attended(need.model_copy(update=times), now)
        if need.latest_start is None or need.latest_start < opens:
            finish = need.earliest_from(opens) + need.program.duration + LATE
            late = {"ready_by": finish} | self._windows(defn, now, finish)
            need = self._if_attended(need.model_copy(update=late), now)
        return need

    def go_first(self, target: str, *, now: datetime) -> ProgramNeed:
        """This load before the others that wait, also before the one in the machine as long
        as nobody has decided on its start."""
        with self._changing(now):
            need = self._require(target, now)
            if need.state is not State.QUEUED:
                raise Conflict(f"{need.id} is {need.state}; it does not wait its turn")
            house = self._registry.program_needs(now)
            turn, last = self._front_turn(need, house), in_machine(house, need.device)
            first = next((n for n in house if n.id == need.after), None)
            can_run = first is None or first.state is not State.QUEUED
            others = {}
            if can_run and last and last.state in (State.OPEN, State.MISSED):
                others[last.id] = self._back(turn + 1)
            changes = {"others": others, "turn": turn}
            return self._registry.update_program_need(need.id, now, **changes)

    @staticmethod
    def _front_turn(need: ProgramNeed, house: list[ProgramNeed]) -> int:
        """Before all others, with room for the one that gives way."""
        return min(n.turn for n in house if n.device == need.device) - 2

    @staticmethod
    def _back(turn: int) -> dict:
        """What changes in a load that goes back into the queue."""
        return {
            "state": State.QUEUED,
            "turn": turn,
            "chosen_start": None,
            "ended_at": None,
            "execution_unknown": False,
        }

    def _put_in(self, need: ProgramNeed, now: datetime) -> tuple[ProgramNeed, dict]:
        """(the need, what changes with its start) for a load that waited, and somebody has
        started it or set its time. The one before is done, or it was not in the machine.
        Nothing is written yet: what somebody says may be refused."""
        house = self._registry.program_needs(now)
        first = next((n for n in house if n.id == need.after), None)
        opened = {"state": State.OPEN, "announced_at": now, "has_waited": True}
        need = self._at_its_turn(need.model_copy(update=opened), first, now)
        times = ("ready_by", "not_before", "quiet", "unattended")
        changes = opened | {k: getattr(need, k) for k in times}
        last = in_machine(house, need.device)
        if is_taken(last):
            back = self._back(self._front_turn(need, house))
            over = {"state": State.DONE, "ended_at": now, "reported_done": True}
            ran = last.state is State.RUNNING
            changes["others"] = {last.id: over if ran else back}
        return need, changes

    def _windows(self, defn: DeviceDefinition, now: datetime, finish: datetime) -> dict:
        """When it must not run, and when it must not end."""
        day = timedelta(days=1)
        since, until = now - day, max(finish, now) + day
        away = absences(self._at_home or BY_DAY, self._tz, since, until)
        quiet = dated_quiet(defn.quiet, self._tz, now, finish)
        if defn.attended == "run" and self._at_home:
            quiet += away
        unattended = [(a, b - MAY_LIE) for a, b in away if b - a > MAY_LIE]
        ends = defn.attended == "end"
        return {"quiet": quiet, "unattended": unattended if ends else []}

    @staticmethod
    def _if_attended(need: ProgramNeed, now: datetime) -> ProgramNeed:
        """Whoever wants it at an hour when nobody is there gets it all the same."""
        latest = need.latest_start
        if need.unattended and (latest is None or latest < now):
            return need.model_copy(update={"unattended": []})
        return need

    def _announce_again(
        self,
        last: ProgramNeed,
        said: dict,
        first: ProgramNeed | None,
        ready_by: str | None,
        not_before: str | None,
        now: datetime,
    ) -> tuple[ProgramNeed, str]:
        if ready_by is not None:
            _, said["ready_by"] = self.times(ready_by, None, now)
        if not_before is not None:
            said["not_before"] = parse_when(not_before, now, self._tz)
        if last.blocked and first is None:
            said["after"] = None  # announced again: it waits for that one no more
        times = ["ready_by", "not_before"]
        said["said"] = [k for k in times if k in said or k in last.said]
        with self._refusing():
            ProgramNeed.model_validate(last.model_dump() | said)
        new = {k: v for k, v in said.items() if getattr(last, k) != v}
        if "options" in new:  # the one that is shown is not the one that is stored
            new["program"] = said["program"]
        elif said.get("options"):
            new.pop("program", None)  # flexd has chosen another one of them
        if last.state not in (State.OPEN, State.QUEUED) or not new:
            return last, "unchanged"
        # the usual one, or the usual hour, by name
        if new.keys() <= {"chosen", "said"}:
            return self._registry.update_program_need(last.id, now, **new), "unchanged"
        finish = new.get("ready_by", last.ready_by)
        new |= self._windows(self._device(last.device), now, finish)
        with self._refusing():
            need = ProgramNeed.model_validate(last.model_dump() | new)
        first = first or need.after and self._find(need.after, now)
        if first or self._at_home:
            new |= self._by_the_rules(need, first or None, now)
        need = need.model_copy(update=new)
        need = self._if_attended(need, now)
        new["unattended"] = need.unattended
        self._check_possible(need, now)
        return self._registry.update_program_need(last.id, now, **new), "changed"

    def _by_the_rules(
        self, need: ProgramNeed, first: ProgramNeed | None, now: datetime
    ) -> dict:
        """The times of a need as far as nobody has said them: by the rule for the hour it
        was announced at, and when they do not leave it the time, for the hour at which it
        is loaded with what comes out of `first`."""
        if "ready_by" in need.said:
            return {}
        defn, tried = self._device(need.device), []
        loaded = self._over(first, now) + need.transfer if first else now

        def leave_time(times: dict) -> bool:
            latest = need.model_copy(update=times).latest_start
            return latest is not None and latest >= loaded

        for hour in dict.fromkeys((need.announced_at, loaded)):
            opens, finish = self._times(defn, None, None, hour)
            if "not_before" in need.said:
                opens = need.not_before
            times = {"not_before": opens, "ready_by": finish}
            tried.append(times | self._windows(defn, now, finish))
            if leave_time(tried[-1]):
                return tried[-1]
        if self._at_home and defn.attended != "no":  # when somebody is there next
            times = {"ready_by": now + MAX_AHEAD, "not_before": tried[-1]["not_before"]}
            away = need.model_copy(
                update=times | self._windows(defn, now, now + MAX_AHEAD)
            )
            finish = away.earliest_from(loaded) + need.program.duration + LATE
            times |= {"ready_by": finish} | self._windows(defn, now, finish)
            if leave_time(times):
                return times
        for times in tried:
            if leave_time(times | {"unattended": []}):
                return times
        return tried[-1]

    @staticmethod
    @contextmanager
    def _refusing():
        try:
            yield
        except ValidationError as exc:
            raise Invalid(in_short(exc)) from exc

    def _check_possible(self, need: ProgramNeed, now: datetime) -> None:
        if need.latest_start is not None:
            return
        what = (
            f"none of {', '.join(p.id for p in need.options)} fits"
            if need.options
            else f"{need.program.id} takes {need.program.duration} and does not fit"
        )
        raise Invalid(
            f"{what} between not_before {self.iso(need.not_before)} and ready_by "
            f"{self.iso(need.ready_by)}"
            + (" outside the quiet windows" if need.quiet else "")
            + self._way_out(need, now)
        )

    @staticmethod
    def _over(need: ProgramNeed, now: datetime) -> datetime:
        """When it can be over at the earliest."""
        if need.ended_at or need.end:
            return need.ended_at or need.end
        ends = [v.earliest_from(now) + v.program.duration for v in need.variants]
        return min(ends)

    def _before(
        self,
        device_id: str,
        target: str,
        now: datetime,
        last: ProgramNeed | None,
        another: bool,
    ) -> ProgramNeed:
        """The need that has to be over first. By the name of a device its load that was
        announced last, and that no other one waits for."""
        first = self._require(target, now)
        house = {n.id: n for n in self._registry.program_needs(now)}
        changed = None if another or last is None or last.is_over else last.id
        if target in self._defs:
            live = [n for n in house.values() if not n.is_over]
            awaited = {n.after for n in live if n.id != changed}
            free = [n for n in live if n.device == target and n.id not in awaited]
            first = max(free, key=lambda n: n.revision, default=first)
        if first.state in (State.CANCELLED, State.MISSED):
            raise Invalid(f"{first.device} was {first.state}; announce it first")
        chain, need = set(), first
        while need is not None and need.id not in chain:
            chain.add(need.id)
            need = house.get(need.after)
        if first.device == device_id or changed in chain:
            raise Invalid(f"{device_id} would wait for itself")
        return first

    def _device(self, device_id: str) -> DeviceDefinition:
        try:
            return self._defs[device_id]
        except KeyError:
            known = ", ".join(sorted(self._defs)) or "none yet"
            raise Unknown(f"unknown device {device_id!r}; known: {known}") from None

    @staticmethod
    def _programs(defn: DeviceDefinition, groups: list[Group]) -> dict[str, Program]:
        """Those of the definition, then those only a meter has seen. A learned course of
        power takes the place of an estimate, never of one that somebody wrote."""
        seen = {g.id: g.program for g in groups}
        own = {p.id: p for p in defn.programs}
        better = {k: p for k, p in seen.items() if k not in own or own[k].is_estimate}
        return own | better

    def _known(self, defn: DeviceDefinition) -> dict[str, Program]:
        return self._programs(defn, self.learned.of(defn.id))

    def _program(self, defn: DeviceDefinition, name: str | None) -> Program:
        groups = self.learned.of(defn.id)
        name = name or defn.default_program
        if name is None:  # only watched: what it has shown most often
            if not groups:
                return UNKNOWN
            name = max(groups, key=lambda g: len(g.runs)).id
        programs = self._programs(defn, groups)
        if name in programs:
            return programs[name]
        known = ", ".join(programs)
        raise Unknown(f"device {defn.id} has no program {name!r}; it has: {known}")

    def _any_programs(
        self, defn: DeviceDefinition, groups: list[Group]
    ) -> list[Program]:
        """What `any` may use, the default first: a tie goes to it."""
        nameless = {g.id for g in groups if not g.named}
        there = self._programs(defn, groups)
        wanted = defn.any_programs
        if wanted is None:
            wanted = [k for k in there if k not in nameless | SMALL_LOADS]
        found = [there[k] for k in dict.fromkeys(wanted) if k in there]
        return sorted(found, key=lambda p: p.id != defn.default_program)

    def _options(self, defn: DeviceDefinition, name: str | None) -> list[Program]:
        """[] when `name` is that of a program, or nobody has said one."""
        if name != ANY or ANY in (p.id for p in defn.programs):
            return []
        if found := self._any_programs(defn, self.learned.of(defn.id)):
            return found
        raise Invalid(f"device {defn.id} has none of the programs in its any_programs")

    def _others_fitting(self, need: ProgramNeed, now: datetime) -> list[ProgramNeed]:
        """The need with each other program that is allowed and still in time."""
        try:
            defn = self._device(need.device)
        except Unknown:  # removed since
            return []
        return [
            variant
            for program in self._any_programs(defn, self.learned.of(defn.id))
            if program.id != need.program.id
            for variant in need.on(program).still_fitting(now)
        ]

    def _way_out(self, need: ProgramNeed, now: datetime) -> str:
        """For a sentence that says why its own program does not fit."""
        fits = [
            f"{v.program.id} still fits, started by {self.iso(v.latest_start)}"
            for v in self._others_fitting(need, now)
        ]
        return "; " + "; ".join(fits) if fits else ""

    def _named(self, need: ProgramNeed, name: str | None) -> dict:
        """The program for a decision of the household: the one it names, as it was offered
        when it was, else the one it was shown."""
        offered = {p.id: p for p in (*need.options, need.program)}
        program = offered.get(name or need.program.id)
        if program is None:
            program = self._program(self._device(need.device), name)
        chosen = need.chosen or bool(name)
        said = {"program": program, "options": [], "chosen": chosen}
        if name:  # what the meter made of it counts no more
            said |= {"seen": None, "maybe": {}, "announced_as": None}
        return said

    def _times(
        self,
        defn: DeviceDefinition,
        ready_by: str | None,
        not_before: str | None,
        now: datetime,
    ) -> tuple[datetime | None, datetime]:
        if ready_by is not None:
            return self.times(ready_by, not_before, now)
        rules = self._rules if defn.deadline_rules is None else defn.deadline_rules
        rule = match_rule(rules, now, self._tz)
        if rule is None:
            raise Invalid(
                f"device {defn.id} has no deadline rule for this time of day; say "
                "ready_by"
            )
        opens, finish = rule_times(rule, now, self._tz)
        if not_before is not None:
            opens = parse_when(not_before, now, self._tz)
        return opens, finish

    def times(
        self, ready_by: str, not_before: str | None, now: datetime
    ) -> tuple[datetime | None, datetime]:
        """(not_before, ready_by) as instants, on the household's clock."""
        opens = parse_when(not_before, now, self._tz) if not_before else None
        finish = parse_when(ready_by, now, self._tz)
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
            announced_at=now,
            **self._windows(defn, now, ready_by),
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
        """The one in the machine, else the next one, else the last one."""
        if house is None:
            house = self._registry.program_needs(now)
        last = in_machine(house, device_id)
        queue = queue_of([n for n in house if n.device == device_id])
        return last if is_taken(last) or not queue else queue[0]

    def _find(self, target: str, now: datetime) -> ProgramNeed | None:
        """The newest one of a device, or by the id of a need; None when a known device
        has none."""
        if target in self._defs:
            return self._newest(target, now)
        for need in self._registry.program_needs(now):
            if need.id == target:
                return need
        raise Unknown(
            f"no need or device {target!r}; devices: {', '.join(sorted(self._defs))}"
        )

    def _that_ran(self, target: str, now: datetime) -> ProgramNeed:
        """The need that somebody means with "done". By the name of the machine it is not a
        load that has just got its turn: that one cannot be done yet."""
        need = self._require(target, now)
        waits = need.state is State.QUEUED or need.has_just_turned
        later = need.has_waited and need.state is State.SET and need.chosen_start > now
        if target not in self._defs or not (waits or later):
            return need
        last = self._last_run(need.device, now)
        soonest = min(v.program.duration for v in need.variants)
        cannot_be = later or not need.has_waited or now < need.announced_at + soonest
        return last if last and (cannot_be or last.ended_by_clock) else need

    def _last_run(self, device_id: str, now: datetime) -> ProgramNeed | None:
        ran = [
            n
            for n in self._registry.program_needs(now)
            if n.device == device_id and n.state is State.DONE
        ]
        return max(ran, key=lambda n: n.ended_at, default=None)

    def _require(self, target: str, now: datetime) -> ProgramNeed:
        need = self._find(target, now)
        if need is None:
            raise Unknown(f"device {target!r} has announced nothing; announce it first")
        return need

    def set(
        self, target: str, *, start: str, now: datetime, program: str | None = None
    ) -> ProgramNeed:
        """The household has taken this time, for instance as the machine's own delay, and
        the program that was suggested with it, unless it names another one."""
        with self._changing(now):
            need = self._require(target, now)
            self._device(need.device)  # may have been removed since
            changes = {}
            if need.state is State.QUEUED:
                need, changes = self._put_in(need, now)
            if need.state not in (State.OPEN, State.SET, State.MISSED):
                raise Conflict(f"{need.id} is {need.state}; its start cannot be set")
            newest = self._newest(need.device, now)
            if newest.id != need.id and newest.is_live and not changes:
                raise Conflict(f"{need.id} has ended; {newest.id} is the one to set")
            if start == "suggested":
                at = (shown := self._start_and_reason(need, now)).start
                if at is None:
                    raise Conflict(f"{need.id} has no suggested start: {shown.reason}")
            elif start == "now":
                at = now
            else:  # the minute that has just begun is meant, not the same one tomorrow
                at = parse_when(start, now - JUST_NOW, self._tz)
            if at < now - JUST_NOW:
                raise Invalid(
                    f"{self.iso(at)} has passed; report the machine as running instead"
                )
            if at > now + MAX_AHEAD:
                raise Invalid("start is more than 7 days ahead")
            changes |= {"state": State.SET, "chosen_start": at, "ended_at": None}
            changes["execution_unknown"] = False
            # it was told the program with the time
            changes |= self._named(need, program or (need.options and need.program.id))
            return self._registry.update_program_need(need.id, now, **changes)

    def running(
        self,
        target: str,
        *,
        source: str,
        now: datetime,
        started_at: datetime | None = None,
        program: str | None = None,
    ) -> ProgramNeed:
        """It runs, since `started_at` or now. Always accepted, also after `missed` and
        without an announcement: a registry that says otherwise is wrong. Repeating the
        report changes nothing but the program, when it names another one."""
        with self._changing(now):
            at, changes = started_at or now, {}
            if at <= now - KEEP_ENDED:
                raise Invalid(f"started_at {self.iso(at)} is too long ago")
            need = self._find(target, now)
            if need and need.has_just_turned and target in self._defs:
                # the run before it may take longer than its program
                last = self._last_run(need.device, now)
                if last and self._is_repeated(last, now, started_at):
                    need = last
            if need is not None and need.state is State.QUEUED:
                if target in self._defs:
                    need = None  # a run that nobody has announced
                else:
                    self._check_start(need, at, program, now)
                    need, changes = self._put_in(need, now)
            if need is not None:
                self._device(need.device)  # may have been removed since
                # one machine, one run: a report on an old need is about the current one
                newest = self._newest(need.device, now)
                if newest.is_live and not (changes or newest.has_just_turned):
                    need = newest
                if self._is_repeated(need, now, None if started_at is None else at):
                    if started_at is None and need.ended_by_clock:
                        # it takes longer than its program, says who stands beside it
                        course = need.program.on_grid(BIN)
                        more = self._with_more_time(
                            need, need.actual_start, [round(w, 1) for w in course], now
                        )
                        need = self._registry.update_program_need(
                            need.id,
                            now,
                            state=State.RUNNING,
                            ended_at=None,
                            program=more,
                        )
                    if program is None or need.chosen and program == need.program.id:
                        return need
                    # another one may last longer, unless somebody has said that it is over
                    again = {"state": State.RUNNING, "ended_at": None}
                    if need.reported_done:
                        again = {}
                    return self._registry.update_program_need(
                        need.id, now, **again, **self._named(need, program)
                    )
                # what was suggested when it started, and not what has been since
                then = need.model_copy(update={"state": State.OPEN})
                # whoever started it has acted on what was shown a moment before
                before, programs = at - JUST_NOW, self._registry.suggested_programs
                then = suggested(then, programs(at) | programs(before), before)
                need = need.model_copy(update={"program": then.program})
                over = need.state is State.DONE and not need.execution_unknown
                if over or need.state is State.CANCELLED:
                    target, need = need.device, None  # it has been started again
                elif not changes:
                    self._check_start(need, at, program, now)
            if need is None:
                defn = self._device(target)
                chosen = self._program(defn, program)
                try:
                    _, finish = self._times(defn, None, None, now)
                except Invalid:  # nobody said by when
                    finish = at + chosen.duration
                run = {"state": State.RUNNING, "chosen_start": at, "actual_start": at}
                run["chosen"] = program is not None
                need = self._new(defn, chosen, source, now, ready_by=finish, **run)
                return self._registry.add_program_need(need, now, self._defs)
            changes |= {"state": State.RUNNING, "actual_start": at, "ended_at": None}
            changes |= {"execution_unknown": False} | self._named(need, program)
            return self._registry.update_program_need(need.id, now, **changes)

    def _check_start(
        self, need: ProgramNeed, at: datetime, program: str | None, now: datetime
    ) -> None:
        """A run that was over before it was announced, or that began before the one in the
        machine, is another one."""
        last = in_machine(self._registry.program_needs(now), need.device)
        before = last and last.id != need.id and last.is_live and last.actual_start
        over = at + self._named(need, program)["program"].duration
        if over < need.announced_at or before and at < before:
            raise Invalid(
                f"started_at {self.iso(at)} belongs to an earlier run than {need.id}"
            )

    @staticmethod
    def _is_repeated(need: ProgramNeed, now: datetime, at: datetime | None) -> bool:
        """The same report once more: this start is known, or no start is named while the
        machine runs, or shortly after its time was up without anybody saying `done`."""
        if need.actual_start is None or need.state is State.CANCELLED:
            return False
        if at is not None:
            return abs(at - need.actual_start) <= JUST_NOW
        return need.state is State.RUNNING or (
            need.ended_by_clock and now - need.end < STILL_THE_SAME
        )

    # what a power meter says about a run (flexd.meters)

    def seen_running(
        self,
        device_id: str,
        source: str,
        since: datetime,
        *,
        rested_since: datetime | None,
        now: datetime,
    ) -> ProgramNeed:
        """The need a run belongs to that a meter has seen from `since` on. That can be
        later than its start, when flexd or the meter was away; not when the machine had
        been at rest before, which ended the run before it."""
        known = self._newest(device_id, now)
        if known is not None and known.actual_start is not None:
            late = known.state is State.RUNNING or known.ended_by_clock
            if late and rested_since and known.actual_start < rested_since:
                self._end_run(known.id, rested_since, now)
            elif late and known.actual_start <= since <= known.end + STILL_THE_SAME:
                return known
        return self.running(device_id, source=source, now=now, started_at=since)

    def compare(
        self,
        need_id: str,
        since: datetime,
        course: list[float],
        *,
        begun: bool,
        blur_wh: float,
        now: datetime,
    ) -> datetime | None:
        """Which program is it? `course`: what the meter has seen from `since` on, mean
        watts per BIN, and `blur_wh` how exactly; `begun`: the run began there. A program
        that somebody has named counts until the readings clearly say otherwise. Answers
        when the time of the only possible program is up, None when that is open."""
        with self._changing(now):
            need = self._require(need_id, now)
            if need.state is not State.RUNNING:
                return None
            if not begun and since <= need.actual_start:
                return None  # it ran before anybody looked, and nobody knows how long
            defn, offset = self._device(need.device), _bins_before(need, since)
            known = self._known(defn)
            first = {need.program.id: 0, defn.default_program: 1}
            programs = sorted(known.values(), key=lambda p: first.get(p.id, 2))
            found = recognise(course, offset, programs, blur_wh=blur_wh)
            change = self._recognised(need, found, self._program(defn, None))
            if need.chosen:
                named = known.get(need.program.id, need.program)
                if is_like(course, offset, named, blur_wh=blur_wh, doubt=1.5):
                    return self._surely_over(need, [named])
                change["seen"] = change["seen"] or "unknown"
                change |= {"announced_as": need.program.id, "chosen": False}
                change.setdefault("program", self._program(defn, None))
            if program := change.get("program"):
                if need.actual_start + program.duration <= now + BIN:
                    # it has taken longer, and no moment may see it as over
                    then = need.model_copy(update={"program": program})
                    change["program"] = self._with_more_time(then, since, course, now)
            if any(getattr(need, name) != value for name, value in change.items()):
                self._registry.update_program_need(need_id, now, **change)
            return self._surely_over(need, found or [])

    @staticmethod
    def _surely_over(need: ProgramNeed, possible: list[Program]) -> datetime | None:
        """Only when there is no other choice, and never by an estimate: a pause may not be
        taken for the end."""
        if len(possible) != 1 or possible[0].is_estimate:
            return None
        return need.actual_start + possible[0].duration

    @staticmethod
    def _recognised(
        need: ProgramNeed, found: list[Program] | None, usual: Program
    ) -> dict:
        """What changes in the need."""
        if found is None:  # the one that was announced can have been ruled out
            seen = "unknown" if need.announced_as else None
            return {"seen": seen, "maybe": {}}
        likely = choose(found, need.program.id) if found else usual
        others = {p.id: p.duration / JUST_NOW for p in found if p.id != likely.id}
        others = dict(sorted(others.items(), key=lambda o: (o[1], o[0])))
        change = {"seen": "known" if found else "unknown", "maybe": others}
        same = likely.id == need.program.id  # it may have got more time meanwhile
        return change if same else change | {"program": likely}

    def runs_on(
        self, need_id: str, since: datetime, course: list[float], *, now: datetime
    ) -> None:
        """It draws power, or pauses, and nobody knows that it is over. When the time of its
        program is up all the same, the run gets what was measured since then as its
        course, and a little more time: what waits for it may not begin."""
        with self._changing(now):
            need = self._require(need_id, now)
            due = need.state is State.RUNNING and need.end <= now + BIN
            newest = self._newest(need.device, now)
            other = newest.id != need_id and not newest.has_just_turned
            if other or not (due or need.ended_by_clock):
                return
            program = self._with_more_time(need, since, course, now)
            if program is not need.program:
                changed = {"state": State.RUNNING, "ended_at": None}
                changed["program"] = program
                self._registry.update_program_need(need_id, now, **changed)

    @staticmethod
    def _with_more_time(
        need: ProgramNeed, since: datetime, course: list[float], now: datetime
    ) -> Program:
        """Its program with what was measured from `since` on, and a little more time."""
        course = [round(need.program.mean_w, 1)] * _bins_before(need, since) + course
        unknown = need.program.origin == "unknown"
        # a plan for every twenty minutes of it would be too many
        ahead = 2 * QUIET if unknown else QUIET
        wanted = -(-(now + ahead - need.actual_start) // BIN)
        course += course[-1:] * (wanted - len(course))
        if not any(course) or len(course) > MAX_BINS:
            return need.program
        return Program(
            id=need.program.id,
            profile_w=course,
            step_min=BIN / timedelta(minutes=1),
            origin="unknown" if unknown else "typical",
        )

    def is_loaded_again(self, need_id: str, now: datetime) -> bool:
        """The run of this need is over for the household, which has announced another."""
        with contextlib.suppress(Unknown):
            need = self._require(need_id, now)
            newest = self._newest(need.device, now)
            return not need.is_live and newest.id != need_id and newest.is_live
        return False

    def seen_to_end(
        self, device_id: str, need_id: str | None, run: Run, *, now: datetime
    ) -> None:
        """`need_id`: the need this run was reported for. None: it belongs to none that
        flexd knows, and must not end another."""
        defn, program = self._device(device_id), None
        if need_id is not None and run.end_seen:  # else its time decides
            need = self._end_run(need_id, run.end, now)
            if need.state is State.CANCELLED:
                return  # it was stopped on the way
            program = self._program_of(need, run)
        self.learned.add(defn.id, run, program)

    def is_next_load(
        self,
        need_id: str,
        run: Run,
        resumed: datetime,
        course: list[float],
        *,
        now: datetime,
    ) -> bool:
        """Was `run`, the first part of `course`, a whole program, so that what came after
        its rest is another load? Not when it was `resumed` while a longer program could
        still be under way."""
        need, seen = self._require(need_id, now), SeenRun.of(run)
        known = self._known(self._device(need.device))
        if need.chosen and need.program.id in known:
            known = {need.program.id: known[need.program.id]}
        longer = [
            p
            for p in known.values()
            if p.duration > resumed - run.start and is_like(course, 0, p)
        ]
        return not longer and any(seen.is_whole(p) for p in known.values())

    def _end_run(self, need_id: str, at: datetime, now: datetime) -> ProgramNeed:
        """What somebody has said about it stays. Answers what it was until now."""
        with self._changing(now):  # nobody can report anything in between
            need = self._require(need_id, now)
            if need.is_live or need.ended_by_clock:
                self._registry.update_program_need(
                    need_id,
                    now,
                    state=State.DONE,
                    ended_at=at,
                    reported_done=True,
                    execution_unknown=False,
                )
            return need

    def _program_of(self, need: ProgramNeed, run: Run) -> str | None:
        """The program of a run, if somebody named it or the user has described only one,
        and if it can have been that one: neither stopped on the way nor more like
        another. The usual one that was merely assumed is no answer."""
        defn, name = self._device(need.device), need.program.id
        only = [p.id for p in defn.programs] == [name] and need.seen != "unknown"
        known = self._known(defn)
        if not (need.chosen or only) or name not in known or not run.whole:
            return None
        return name if SeenRun.of(run).is_rightly(name, known) else None

    def name_learned(self, device_id: str, learned: str, program: str) -> dict:
        defn = self._device(device_id)
        self.learned.name(device_id, learned, program)
        return self._describe_device(defn)

    def forget_learned(self, device_id: str, learned: str) -> None:
        self._device(device_id)
        self.learned.forget(device_id, learned)

    def done(self, target: str, *, now: datetime) -> ProgramNeed:
        with self._changing(now):
            need = self._that_ran(target, now)
            if need.state is State.CANCELLED:
                raise Conflict(f"{need.id} is cancelled")
            if need.state is State.DONE and not need.ended_by_clock:
                return need
            # after its time was up it has taken longer, and what waits for it waits too
            return self._registry.update_program_need(
                need.id,
                now,
                state=State.DONE,
                ended_at=now,
                reported_done=True,
                execution_unknown=False,
                **self._named(need, None),
            )

    def cancel(self, target: str, *, now: datetime) -> ProgramNeed:
        with self._changing(now):
            need = self._require(target, now)
            if need.state is State.CANCELLED:
                return need
            if need.state is State.DONE and not need.ended_by_clock:
                raise Conflict(f"{need.id} is {need.state}")
            over = {
                "state": State.CANCELLED,
                "ended_at": now,
                "execution_unknown": False,
            }
            return self._registry.update_program_need(
                need.id, now, **over, **self._named(need, None)
            )

    # -- what clients see --------------------------------------------------------------
    def devices(self, now: datetime) -> list[dict]:
        house = self._registry.program_needs(now)
        times = self._start_times(house, now)
        return [
            {
                **self._describe_device(d),
                "need": need and self.describe(need, now, times),
                # the loads that wait for it, the next one first
                "queue": [
                    self.describe(n, now, times)
                    for n in queue_of(house)
                    if n.device == d.id and n is not need
                ],
            }
            for d in self._defs.values()
            for need in [self._newest(d.id, now, house)]
        ]

    def find(self, target: str, now: datetime) -> ProgramNeed:
        """By the id of a need, or of a device for its newest one."""
        return self._require(target, now)

    @property
    def timezone(self) -> str:
        return self._tz.key

    def names(self) -> dict[str, str]:
        return {d.id: d.name or d.id for d in self._defs.values()}

    def newest(self, device_id: str, now: datetime) -> dict | None:
        self._device(device_id)
        need = self._newest(device_id, now)
        return None if need is None else self.describe(need, now)

    def describe_all(
        self, house: list[ProgramNeed], now: datetime, *, ended: bool = False
    ) -> list[dict]:
        times = self._start_times(house, now)
        return [self.describe(n, now, times) for n in house if ended or not n.is_over]

    def _start_and_reason(
        self, need: ProgramNeed, now: datetime, times: dict | None = None
    ) -> Shown:
        if times is None:
            # as it was read: with another program since, it has no time until it is read again
            house = self._registry.program_needs(now)
            house = [need if n.id == need.id else n for n in house]
            times = self._start_times(house, now)
        return times.get(need.id) or Shown(
            need.start if need.is_live else None, self._reason(need, now)
        )

    def describe(
        self, need: ProgramNeed, now: datetime, times: dict | None = None
    ) -> dict:
        """`times` from _start_times; an answer about several needs has to read them once,
        so that all are from one plan."""
        program, latest = need.program, self._last_moment(need, now)
        shown = self._start_and_reason(need, now, times)
        start, reason, others = shown.start, shown.reason, shown.others
        waits = need.state is State.QUEUED
        about, start = (start, None) if waits else (None, start)
        defn = self._defs.get(need.device)
        watched = defn is not None and defn.watch_only  # nobody waits for it
        # the rules say it when its turn comes
        undated = need.state is State.QUEUED and "ready_by" not in need.said
        return {
            "id": need.id,
            "device": need.device,
            "name": self.names().get(need.device, need.device),
            # chosen at the machine before its delay is set
            "program": program.id,
            "source": need.source,
            "load": need.load,
            "state": said_state(need),
            "phase": _phase(need, start, reason, now),
            # while open the suggestion, then the time that was taken or reported
            "start_at": self.iso(start),
            "ready_at": self.iso(
                start + program.duration
                if start and program.origin != "unknown"
                else None
            ),
            # about when its turn comes; nothing to start a machine by
            "expected_start": self.iso(about),
            "latest_start": None if watched or undated else self.iso(latest),
            "ready_by": None if watched or undated else self.iso(need.ready_by),
            "not_before": self.iso(need.not_before),
            "after": need.after,
            "transfer_min": need.transfer_min,
            # its start holds only when this device is done by then and it is loaded
            "waits_for": need.waits_for,
            "chosen_start": self.iso(need.chosen_start),
            "actual_start": self.iso(need.actual_start),
            "ended_at": self.iso(need.ended_at),
            "misses_ready_by": need.misses_ready_by and not watched,
            "execution_unknown": need.execution_unknown,
            # by its power meter: "certain", "likely" or "unknown" program, what it can
            # still be instead, and which one was announced when it is another
            "seen": self._how_sure(need),
            "maybe": [
                {"program": name, "ready_at": self.iso(need.start + lasts)}
                for name, lasts in need.still_possible.items()
                if need.start + lasts > now
            ],
            "announced_as": need.announced_as,
            "estimate": program.is_estimate,
            "reason": reason,
            "waiting_saves": shown.saves,  # against starting as soon as it can
            # somebody waits for the machine, and its timer could be cut short
            "better_now": shown.better_now,
            "programs": self._describe_programs(need, others, now),
            "requirement": {
                "kind": "program",
                "program": program.id,
                "duration_min": program.duration / timedelta(minutes=1),
                "mean_w": round(program.mean_w),
                "origin": program.origin,
                **program.model_dump(
                    include={"profile_w", "step_min", "energy_wh", "peak_w"},
                    exclude_none=True,
                ),
            },
        }

    @staticmethod
    def _how_sure(need: ProgramNeed) -> str | None:
        if need.state is not State.RUNNING or need.seen != "known":
            return need.seen if need.state is State.RUNNING else None
        return "likely" if need.maybe else "certain"

    @staticmethod
    def _last_moment(need: ProgramNeed, now: datetime) -> datetime | None:
        """latest_start; the one that also leaves the next in the chain its time, for as
        long as there is one."""
        useful = need.due and need.latest_useful
        in_time = useful and useful >= max(now, need.earliest or now)
        return useful if in_time else need.latest_start

    def _describe_programs(
        self, need: ProgramNeed, known: dict, now: datetime
    ) -> list[dict]:
        """What flexd chooses from, the suggested one first: until when each is possible,
        its best time, and what the house would pay more. For a need that was missed the
        programs that still fit. Else empty."""
        if need.state is State.MISSED:
            found = self._others_fitting(need, now)
        elif need.state is State.OPEN and need.options:
            found = need.still_fitting(now)
            found.sort(key=lambda v: v.program.id != need.program.id)
        else:
            return []
        out = []
        for v in found:
            at, extra = known.get(v.program.id, (None, None))
            out.append(
                {
                    "program": v.program.id,
                    "duration_min": v.program.duration / timedelta(minutes=1),
                    "latest_start": self.iso(self._last_moment(v, now)),
                    "start_at": self.iso(at),
                    "ready_at": self.iso(at and at + v.program.duration),
                    "extra_cost": extra,
                }
            )
        return out

    def _start_times(self, house: list[ProgramNeed], now: datetime) -> dict:
        planner = self._planner
        times = {} if planner is None else planner.times(house, now)
        for need in house:
            later = need.state is State.SET and need.start > now + JUST_NOW
            if later and need.is_awaited and need.may_start(now):
                fits = planner is None or planner.fits_beside(need, now, house, now)
                times[need.id] = Shown(need.start, better_now=fits)
        starts = {name: shown.start for name, shown in times.items()}
        waiting = turns(house, starts, now)
        return times | {
            n.id: Shown(waiting.get(n.id), n.blocked or "another load comes first")
            for n in queue_of(house)
        }

    def _reason(self, need: ProgramNeed, now: datetime) -> str | None:
        if need.state is State.OPEN:
            return PLANNING
        if need.state is State.MISSED:
            return (
                f"the last start to be ready by {self.iso(need.ready_by)} was "
                f"{self.iso(need.latest_start)}; started now it would be ready at "
                f"{self.iso(now + need.program.duration)}{self._way_out(need, now)}"
            )
        if need.is_live and need.misses_ready_by:
            return f"ready at {self.iso(need.end)}, after {self.iso(need.ready_by)}"
        return None

    def iso(self, at: datetime | None) -> str | None:
        """Dated, with the offset of the household's clock: never a bare time of day."""
        if at is None:
            return None
        return at.astimezone(self._tz).isoformat(timespec="seconds")
