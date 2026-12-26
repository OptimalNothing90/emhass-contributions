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
from flexd.device_types import SMALL_LOADS
from flexd.errors import ChangedSince, Conflict, Invalid, Unknown
from flexd.learned import Group, Learned, SeenRun, choose, is_like, recognise
from flexd.localtime import (
    RuleConflict,
    earliest_start,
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
    suggested,
)
from flexd.storage import read_json, write_json

log = logging.getLogger(__name__)

MAX_AHEAD = timedelta(days=7)
MAX_DEVICES = 100
# a client may repeat "it runs" a little longer than the program should take
STILL_THE_SAME = timedelta(minutes=30)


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
        self._rules = deadline_rules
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
            waiting = self._newest(device_id, now) if defn.watch_only else None
            if waiting and waiting.state in (State.OPEN, State.SET):
                raise Conflict(f"{waiting.id} waits for its start; cancel it first")
            is_new = device_id not in self._saved
            self._write(self._saved | {device_id: defn})
            return self._describe_device(defn), is_new

    def remove_device(self, device_id: str, *, now: datetime) -> None:
        with self._lock:
            self._check_saved(device_id)
            self._device(device_id)
            need = self._newest(device_id, now)
            if need is not None and need.is_live:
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
    ) -> tuple[ProgramNeed, str]:
        """(need, "new", "changed" or "unchanged"). Times are ISO 8601 with an offset or
        HH:MM. `after`: it is loaded with what comes out of that device or need,
        `transfer_min` later. While the device has a need that waits, announcing again
        changes what is said this time; the button pressed twice says nothing new. What
        somebody has decided on stays. `instead_of`: the run whose place this one takes,
        because its meter says that the machine rests."""
        with self._changing(now):
            defn = self._device(device_id)
            if defn.watch_only:
                raise Conflict(f"{device_id} is started by hand; flexd only watches it")
            options = self._options(defn, program)
            chosen = options[0] if options else self._program(defn, program)
            first = after and self._before(device_id, after, now)
            last = self._newest(device_id, now)
            said: dict = {}
            if program is not None:
                said |= {"program": chosen, "options": options, "chosen": not options}
            if first:
                said["after"] = first.id
            if transfer_min is not None:
                said["transfer_min"] = transfer_min
            over = last is not None and last.id == instead_of
            if last is not None and last.is_live and not over:
                return self._announce_again(
                    last, said, first, ready_by, not_before, now
                )
            opens, finish = self._times(defn, ready_by, not_before, now)
            times = {"ready_by": ready_by, "not_before": not_before}
            said["said"] = [k for k, v in times.items() if v is not None]
            chain = {k: said[k] for k in ("after", "transfer_min", "said") if k in said}
            with self._refusing():
                need = self._new(
                    defn,
                    chosen,
                    source,
                    now,
                    ready_by=finish,
                    not_before=opens,
                    chosen=said.get("chosen", False),
                    options=options,
                    **chain,
                )
            if first:
                need = need.model_copy(update=self._by_the_rules(need, first, now))
            self._check_possible(need, now)
            too_late = need.latest_start < now
            if too_late and last is not None and last.state is State.MISSED:
                if last.ready_by == need.ready_by:
                    return last, "unchanged"  # pressed again, and still too late
            added = self._registry.add_program_need(
                need, now, self._defs, instead_of=instead_of if over else None
            )
            return added, "new"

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
        times = ["ready_by", "not_before"]
        said["said"] = [k for k in times if k in said or k in last.said]
        with self._refusing():
            ProgramNeed.model_validate(last.model_dump() | said)
        new = {k: v for k, v in said.items() if getattr(last, k) != v}
        if "options" in new:  # the one that is shown is not the one that is stored
            new["program"] = said["program"]
        elif said.get("options"):
            new.pop("program", None)  # flexd has chosen another one of them
        if last.state is not State.OPEN or not new:
            return last, "unchanged"
        if new.keys() <= {
            "chosen",
            "said",
        }:  # the usual one, or the usual hour, by name
            return self._registry.update_program_need(last.id, now, **new), "unchanged"
        quiet = self._device(last.device).quiet
        finish = new.get("ready_by", last.ready_by)
        new["quiet"] = dated_quiet(quiet, self._tz, now, finish)
        with self._refusing():
            need = ProgramNeed.model_validate(last.model_dump() | new)
        if first := first or need.after and self._find(need.after, now):
            new |= self._by_the_rules(need, first, now)
            need = need.model_copy(update=new)
        self._check_possible(need, now)
        return self._registry.update_program_need(last.id, now, **new), "changed"

    def _by_the_rules(
        self, need: ProgramNeed, first: ProgramNeed, now: datetime
    ) -> dict:
        """The times of a need that waits for `first`, as far as nobody has said them: by
        the rule for the hour it was announced at, and when they do not leave it the time,
        for the hour at which it is loaded with what comes out of `first`."""
        if "ready_by" in need.said:
            return {}
        defn, times = self._device(need.device), {}
        loaded = self._over(first, now) + need.transfer
        for hour in (need.announced_at, loaded):
            opens, finish = self._times(defn, None, None, hour)
            if "not_before" in need.said:
                opens = need.not_before
            quiet = dated_quiet(defn.quiet, self._tz, now, finish)
            times = {"not_before": opens, "ready_by": finish, "quiet": quiet}
            latest = need.model_copy(update=times).latest_start
            if latest is not None and latest >= loaded:
                break
        return times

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
        opens = max(now, need.earliest or now)
        lengths = [v.program.duration for v in need.variants]
        return min(earliest_start(opens, d, need.quiet) + d for d in lengths)

    def _before(self, device_id: str, target: str, now: datetime) -> ProgramNeed:
        """The need that has to be over first."""
        need = first = self._require(target, now)
        if first.state in (State.CANCELLED, State.MISSED):
            raise Invalid(f"{first.device} was {first.state}; announce it first")
        house = {n.id: n for n in self._registry.program_needs(now)}
        while need is not None:
            if need.device == device_id and (need.is_live or need is first):
                raise Invalid(f"{device_id} would wait for itself")
            need = house.get(need.after)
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
        raise Unknown(
            f"no need or device {target!r}; devices: {', '.join(sorted(self._defs))}"
        )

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
            if need.state not in (State.OPEN, State.SET, State.MISSED):
                raise Conflict(f"{need.id} is {need.state}; its start cannot be set")
            newest = self._newest(need.device, now)
            if newest.id != need.id and newest.is_live:
                raise Conflict(f"{need.id} has ended; {newest.id} is the one to set")
            if start == "suggested":
                at, why, _ = self._start_and_reason(need, now)
                if at is None:
                    raise Conflict(f"{need.id} has no suggested start: {why}")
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
            return self._registry.update_program_need(
                need.id,
                now,
                state=State.SET,
                chosen_start=at,
                execution_unknown=False,
                ended_at=None,
                # it was told the program with the time
                **self._named(need, program or (need.options and need.program.id)),
            )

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
            at = started_at or now
            need = self._find(target, now)
            if need is not None:
                self._device(need.device)  # may have been removed since
                # one machine, one run: a report on an old need is about the current one
                newest = self._newest(need.device, now)
                need = newest if newest.is_live else need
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
                elif at + self._named(need, program)["program"].duration < (
                    need.announced_at
                ):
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
                run["chosen"] = program is not None
                need = self._new(defn, chosen, source, now, ready_by=finish, **run)
                return self._registry.add_program_need(need, now, self._defs)
            return self._registry.update_program_need(
                need.id,
                now,
                state=State.RUNNING,
                actual_start=at,
                execution_unknown=False,
                ended_at=None,
                **self._named(need, program),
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
            if newest.id != need_id or not (due or need.ended_by_clock):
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
            need = self._require(target, now)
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
            if not (need.is_live or need.ended_by_clock):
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
        return [self.describe(n, now, times) for n in house if ended or n.is_live]

    def _start_and_reason(
        self, need: ProgramNeed, now: datetime, times: dict | None = None
    ) -> tuple[datetime | None, str | None, dict]:
        """(start, reason, what is known of each program)."""
        if times is None:
            # as it was read: with another program since, it has no time until it is read again
            house = self._registry.program_needs(now)
            house = [need if n.id == need.id else n for n in house]
            times = self._start_times(house, now)
        return times.get(need.id) or (
            need.start if need.is_live else None,
            self._reason(need, now),
            {},
        )

    def describe(
        self, need: ProgramNeed, now: datetime, times: dict | None = None
    ) -> dict:
        """`times` from _start_times; an answer about several needs has to read them once,
        so that all are from one plan."""
        program, latest = need.program, self._last_moment(need, now)
        start, reason, others = self._start_and_reason(need, now, times)
        defn = self._defs.get(need.device)
        watched = defn is not None and defn.watch_only  # nobody waits for it
        return {
            "id": need.id,
            "device": need.device,
            "name": self.names().get(need.device, need.device),
            # chosen at the machine before its delay is set
            "program": program.id,
            "source": need.source,
            "state": said_state(need),
            "phase": _phase(need, start, reason, now),
            # while open the suggestion, then the time that was taken or reported
            "start_at": self.iso(start),
            "ready_at": self.iso(
                start + program.duration
                if start and program.origin != "unknown"
                else None
            ),
            "latest_start": None if watched else self.iso(latest),
            "ready_by": None if watched else self.iso(need.ready_by),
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
        return {} if self._planner is None else self._planner.times(house, now)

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
