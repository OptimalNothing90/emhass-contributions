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
from collections.abc import Callable, Container, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter, ValidationError

from flexd import journal
from flexd.config import DeadlineRule, DeviceDefinition
from flexd.device_types import ATTENDED, SMALL_LOADS
from flexd.errors import ChangedSince, Conflict, Invalid, Refused, Unknown
from flexd.household import (
    NO_TIME,
    REMIND_MIN,
    Exceptions,
    for_the_household,
    no_time_since,
    reminders,
)
from flexd.joint import Placement, Shown
from flexd.learned import Group, Learned, SeenRun, choose, is_like, recognise
from flexd.localtime import (
    absences,
    at_local,
    match_rule,
    parse_when,
    rule_times,
)
from flexd.metering import BIN, MAX_BINS, QUIET, Run
from flexd.models import parse_generated_at
from flexd.needs import (
    ANY,
    JUST_NOW,
    PLANNING,
    Program,
    ProgramNeed,
    State,
    dated_quiet,
    follower_of,
    in_machine,
    is_taken,
    queue_of,
    linked,
    settle,
    turns,
    suggested,
    would_cycle,
)
from flexd.registry import KEEP_ENDED
from flexd.storage import read_json, write_json
from flexd.words import Language, Words

log = logging.getLogger(__name__)

MAX_AHEAD = timedelta(days=7)
MAX_DEVICES = 100
# a client may repeat "it runs" a little longer than the program should take
STILL_THE_SAME = timedelta(minutes=30)
STILL_TRUE = timedelta(minutes=10)  # so long after it was set a timer shows about that
MAX_QUEUED = 10  # loads that wait for one machine
DOUBLE_PRESS = timedelta(seconds=5)  # "one more load" twice in this time is one
# Who can take out the washing when nobody has said when somebody is at home; and how long
# it may lie in the drum before.
BY_DAY = ["06:00-22:00"]
MAY_LIE = timedelta(minutes=45)
# a load whose turn comes too late for its "ready by" is late, and not forgotten
LATE, HOUR = timedelta(hours=2), timedelta(hours=1)
TIMES = (
    "ready_by",
    "not_before",
    "quiet",
    "unattended",
    "wished",
    "late_until",
)  # what a new date changes
WHAT = "program", "options"  # which a new date can change as well
RUN_FIELDS = {  # of a need: what became of it
    "state",
    "chosen_start",
    "actual_start",
    "ended_at",
    "reported_done",
    "taken_out",
    "remind_at",
    "execution_unknown",
    "seen",
    "maybe",
    "announced_as",
}
LIES_AT_MOST = timedelta(days=1)  # a drum that nobody has emptied since is no news


def lies_since(need: ProgramNeed) -> datetime:
    return max(need.ended_at, need.remind_at or need.ended_at)


_FILE = TypeAdapter(dict[str, str])
_NUMBERS = TypeAdapter(dict[str, dict[str, int]])


ASKS = "question"  # the source of a need that is in no registry
SAY_BOTH = "to report a machine flexd does not know, say power_w and duration_min"


def _numbers(raw: object) -> dict[str, dict[str, int]]:
    """device -> program -> its number; ValueError when two have the same."""
    found = _NUMBERS.validate_python(raw)
    for known in found.values():
        if len({*known.values()}) < len(known) or min(known.values(), default=1) < 1:
            raise ValueError("two programs with one number")
    return found


def _said(ready_by: str | None, not_before: str | None) -> list[str]:
    """What the rules of the house may not change any more."""
    times = {"ready_by": ready_by, "not_before": not_before}
    return [name for name, value in times.items() if value is not None]


Which = Literal["this", "new"]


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


@contextmanager
def refusing():
    try:
        yield
    except ValidationError as exc:
        raise Invalid(in_short(exc)) from exc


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


def _to_its_end(
    defn: DeviceDefinition, described: Program | None, group: Group
) -> Program:
    """A learned program for planning. Dishes dry at the end with next to no power, and a
    meter takes that for the end: it is not ready before the described program is over. A
    typical one counts only when the runs can have been that."""
    seen = group.program
    if defn.type != "dishwasher" or described is None:
        return seen
    if described.origin == "typical" and not group.typical.may_be(described):
        return seen
    dries = max(0, -(-(described.duration - seen.duration) // BIN))
    return seen.model_copy(update={"profile_w": [*seen.profile_w, *[0.0] * dries]})


class DeviceManager:
    def __init__(
        self,
        definitions: list[DeviceDefinition],
        *,
        tz: str,
        registry,
        path: Path | None = None,
        reserved: Container[str] = (),
        deadline_rules: list[DeadlineRule] = [],  # noqa: B006 - only read
        at_home: list[str] = [],  # noqa: B006 - only read
        planner=None,
        on_change=None,
        learned: Learned | None = None,
        exceptions: Exceptions | None = None,
        language: Language = "en",
        choices_path: Path | None = None,
        numbers_path: Path | None = None,
    ):
        self.words = Words(language)
        self._exceptions = exceptions or Exceptions(None)
        # what the demands in the plan draw, for the power limits; flexd.actions knows it
        self.loads: Callable[[datetime], list[tuple]] = lambda now: []
        # until when the plan in force may be acted on, None when it may not be
        self.plan_holds: Callable[[datetime], datetime | None] = lambda now: None
        self._numbers_path = numbers_path  # of programs, see program_numbers()
        self._numbers: dict[str, dict[str, int]] = {}
        if numbers_path is not None and numbers_path.exists():
            found = read_json(numbers_path, _numbers)
            if found is None:
                # Nobody knows any more which number was which. None of them may mean
                # another program now, so all new ones are far away, also after the next
                # time; the entry without a name says from where on.
                days = (datetime.now(UTC) - datetime(2026, 1, 1, tzinfo=UTC)).days
                found = {"": {"": 1000 * (days + 1) + 1}}
            self._numbers = found
        self._choices_path = choices_path
        self._choices: dict[str, str] = (
            choices_path and read_json(choices_path, _FILE.validate_python)
        ) or {}
        # something that clients show has changed
        self.on_shown: Callable[[], None] = lambda: None
        # since when flexd has said "start it now", by need; see messages()
        self._start_since: dict[str, datetime] = {}
        self.learned = learned or Learned(None)
        self._from_file = {d.id: d for d in definitions}
        self._path = path  # None: nothing can be saved
        self._reserved = reserved  # ids of standing demands
        self._saved = self._load()
        self._tz = ZoneInfo(tz)
        self._registry = registry
        self._rules, self._at_home = deadline_rules, at_home
        registry.at_its_turn = self._at_its_turn
        self._planner = planner  # flexd.joint; None: no times are suggested
        self._on_change = on_change  # called when there is something new to plan
        # find-then-write must be one step: a button pressed twice is two requests
        self._lock = threading.RLock()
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
            if "delay" not in device:
                del device["delay_step_min"]
        write_json(self._path, kept, backup=True)
        self._saved = saved
        self.on_shown()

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
                before.pop("on_trial", None)  # whoever changes it wants it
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
                raise Conflict(f"{device_id!r} is the id of a demand or a run")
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

    def take_in(
        self,
        device_id: str,
        *,
        name: str | None,
        program: str | None,
        power_w: float | None,
        duration_min: float | None,
        now: datetime,
    ) -> None:
        """Somebody reports the run of a machine and says what it draws and for how long. When
        nobody has described it, flexd knows it from now on, on trial. What is described
        counts for more than what a report says."""
        with self._lock:
            if there := self._defs.get(device_id):
                need = self.current(device_id, now)
                if not there.on_trial or need and need.state is State.RUNNING:
                    return
            if power_w is None or duration_min is None:
                raise Invalid(f"{device_id} is not described: {SAY_BOTH}")
            if duration_min < 1:
                raise Invalid("duration_min: at least 1")
            what = {"id": program} if program else {}
            what |= {"energy_wh": power_w * duration_min / 60}
            what |= {"duration_min": duration_min}
            definition = {"name": name, "programs": [what], "on_trial": True}
            self.save_device(device_id, definition, now=now)

    def forget_past_trial(self, now: datetime) -> list[str]:
        """The machines nobody has described or kept go a week after their last run."""
        with self._lock:
            on_trial = [d.id for d in self._saved.values() if d.on_trial]
            known = on_trial and {n.device for n in self._registry.program_needs(now)}
            gone = [name for name in on_trial if name not in known]
            for name in gone:
                self.remove_device(name, now=now)
        return gone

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
            self._keep_choice(device_id, None)

    def describe_device(self, device_id: str) -> dict:
        """The machine without its needs."""
        return self._describe_device(self._device(device_id))

    def _describe_device(self, d: DeviceDefinition) -> dict:
        groups = self.learned.of(d.id)  # once: somebody may name one meanwhile
        programs = self._programs(d, groups)
        any_programs = [p.id for p in self._any_programs(d, groups)]
        return {
            "id": d.id,
            "name": self._name(d),
            "programs": list(programs),
            # what somebody can choose from
            "choices": self._choices_of(d, groups),
            "default_program": d.default_program,
            # what is announced without a program
            "next_program": self._next_program(d) or d.default_program,
            "any_programs": any_programs,
            "watch_only": d.watch_only,
            "on_trial": bool(d.on_trial),
            # from its power meter (flexd.learned); `used`: flexd plans with it
            "learned": [
                {
                    "id": g.id,
                    # nobody has said yet which program it was
                    "needs_name": g.is_nameless,
                    "runs": len(g.runs),
                    "duration_min": round(g.typical.minutes),
                    "energy_wh": round(g.typical.energy_wh),
                    "last_seen": self.iso(g.runs[-1].ended_at),
                    "used": programs[g.id].origin == "learned",
                }
                for g in groups
            ],
            # is what the meter saw that program? See name_learned()
            "asks": self._question(d, groups),
            # "file": described in flexd.yaml and read-only here
            "origin": "file" if d.id in self._from_file else "saved",
            "definition": as_json(d),
            "version": version_of(d),
            "safety": d.safety,
        }

    def _usual_ready_by(self, d: DeviceDefinition, now: datetime) -> datetime | None:
        with contextlib.suppress(Invalid):
            return self._times(d, None, None, now)[1]
        return None

    def _choices_of(
        self, d: DeviceDefinition, groups: list[Group] | None = None
    ) -> list[str]:
        groups = self.learned.of(d.id) if groups is None else groups
        names = [*self._programs(d, groups)]
        # a program of the machine that has this name counts as itself
        if len(self._any_programs(d, groups)) > 1 and ANY not in names:
            names.append(ANY)
        return names

    @staticmethod
    def _question(d: DeviceDefinition, groups: list[Group]) -> dict | None:
        """When what was seen last can have been exactly one of the programs that are
        described, and nobody has said so."""
        known = {g.id for g in groups if g.named}
        for group in reversed([g for g in groups if not g.named]):
            can_be = [p.id for p in d.programs if group.typical.may_be(p)]
            if len(can_be) == 1 and can_be[0] not in known:
                return {"learned": group.id, "program": can_be[0]}
        return None

    def held(self) -> threading.RLock:
        """Nobody changes a need meanwhile."""
        return self._lock

    @contextmanager
    def _changing(self, now: datetime, tell: bool = True):
        """One change at a time; a new solve when it concerns the plan, unless whoever makes
        it knows that the plan stays as it is."""
        with self._lock:
            before = self._registry.snapshot(now).generation
            yield
            changed = self._registry.snapshot(now).generation != before
        if changed:
            self.on_shown()
        if changed and tell and self._on_change is not None:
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
        take: bool = False,
        loaded: bool = False,
    ) -> tuple[ProgramNeed, str]:
        """(need, "new", "changed" or "unchanged"). Times are ISO 8601 with an offset or
        HH:MM. `after`: it is loaded with what comes out of that device or need,
        `transfer_min` later. While the device has a need that waits, announcing again
        changes what is said this time; the button pressed twice says nothing new. What
        somebody has decided on stays. `another`: one more load, which gets its times when
        the ones before it are done; `load`: what is in it. `take`: whoever says so
        does what flexd says, and the first time it finds is taken. `loaded`: it is in the
        machine now, for a load that has had to wait for that. `instead_of`: the run whose
        place this one takes, because its meter says that the machine rests."""
        with self._changing(now):
            defn = self._to_announce(device_id)
            chosen, options = self._pick(defn, program)
            last = self._newest(device_id, now)
            first = after and self._before(device_id, after, now, last, another)
            said: dict = {} if load is None else {"load": load}
            said["followed_at"] = now if take else None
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
            # nor is it in the machine while the one before has not been taken out
            is_full = device_id in self.full(now, house)
            waits |= another and is_full
            if own and not waits and not over and last.state is not State.MISSED:
                is_in = loaded and self._is_in(last, now)
                new = self._what_changes(last, said, first, ready_by, not_before, now)
                # the usual one, or the usual hour, by name
                same = new.keys() <= {"chosen", "said", "followed_at"}
                if new:
                    last = self._registry.update_program_need(last.id, now, **new)
                return last, "changed" if is_in or not same else "unchanged"
            if program is None and (program := self._next_program(defn)):
                chosen, options = self._pick(defn, program)
                said["chosen"] = not options
            waits |= bool(first) and first.state is State.QUEUED
            waits_for_it = waits or bool(first) and not first.is_over
            said["is_in"] = not waits_for_it and (loaded or not (first or another))
            try:
                opens, finish = self._times(defn, ready_by, not_before, now)
            except Invalid:
                if not waits or ready_by or not_before:
                    raise
                opens, finish = None, now + timedelta(days=1)
            said["said"] = _said(ready_by, not_before)
            more = {k: v for k, v in said.items() if k not in ("program", "options")}
            with refusing():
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
            need = self._dated(need, first or None, now)
            too_late = need.latest_start < now
            if too_late and last is not None and last.state is State.MISSED:
                if last.ready_by == need.ready_by:
                    return last, "unchanged"  # pressed again, and still too late
            added = self._registry.add_program_need(
                need, now, self._defs, instead_of=instead_of if over else None
            )
            if is_full:  # what was in there is out
                emptied: dict = {}
                self._makes_room(added, emptied, now)
                self._registry.update_program_need(added.id, now, **emptied)
            return added, "new"

    def _dated(
        self, need: ProgramNeed, first: ProgramNeed | None, now: datetime
    ) -> ProgramNeed:
        """Its times by every rule of the house, for a new load."""
        times = self._by_the_rules(need, first, now)
        need = self._if_attended(need.model_copy(update=times), now)
        need = self._after_the_exception(need, first, now)
        self._check_possible(need, now)
        return need

    def as_if_announced(
        self,
        device_id: str,
        there: ProgramNeed | None,
        *,
        program: str | None,
        ready_by: str | None,
        not_before: str | None,
        now: datetime,
    ) -> ProgramNeed:
        """What announce() would make of the load that is `there`, or of an empty machine, for
        a question."""
        defn = self._to_announce(device_id)
        wanted = program if there else program or self._next_program(defn)
        chosen, options = self._pick(defn, wanted)
        what = {"options": options, "chosen": bool(wanted) and not options}
        if there:
            said = what | {"program": chosen} if program else {}
            new = self._what_changes(there, said, None, ready_by, not_before, now)
            return settle(there.model_copy(update=new), now)
        opens, due = self._times(defn, ready_by, not_before, now)
        what["said"] = _said(ready_by, not_before)
        with refusing():
            need = self._new(
                defn, chosen, ASKS, now, ready_by=due, not_before=opens, **what
            )
        (need,) = linked([self._dated(need, None, now)])
        return settle(need, now)

    def _is_in(self, need: ProgramNeed, now: datetime) -> bool:
        """Now it is in the machine, and what it takes over is not in the other one any more.
        False when that is no news, or cannot be yet."""
        first = need.after and self._find(need.after, now)
        if need.is_in or need.state not in (State.OPEN, State.SET):
            return False
        if first and not first.is_over:
            return False
        changes: dict = {"has_waited": False, "is_in": True}
        self._makes_room(need, changes, now)
        if first and first.state is State.DONE and not first.taken_out:
            others = changes.get("others", {})
            changes["others"] = others | {first.id: self._emptied(first, now)}
        self._registry.update_program_need(need.id, now, **changes)
        return True

    def _next_program(self, defn: DeviceDefinition) -> str | None:
        """Chosen for the next load, as long as the machine has it."""
        wanted = self._choices.get(defn.id)
        with contextlib.suppress(Refused):
            if wanted and self._pick(defn, wanted):
                return wanted
        return None

    def _keep_choice(self, device_id: str, program: str | None) -> None:
        choices = {k: p for k, p in self._choices.items() if k != device_id}
        if program is not None:
            choices[device_id] = program
        if choices != self._choices and self._choices_path is not None:
            write_json(self._choices_path, choices)
        self._choices = choices

    def numbered(self, device_id: str) -> dict[int, str]:
        """number -> program, for clients that know nothing but numbers. A program keeps its
        number for good: whatever is added gets the next one, and that of one that is gone is
        not used again, not even when the machine is removed and comes back."""
        with self._lock:
            names = self._choices_of(self._device(device_id))
            known = self._numbers.get(device_id, {})
            if new := [name for name in names if name not in known]:
                begins = self._numbers.get("", {}).get("", 1)
                first = max(known.values(), default=begins - 1) + 1
                known = known | {name: i for i, name in enumerate(new, first)}
                numbers = self._numbers | {device_id: known}
                if self._numbers_path is not None:
                    write_json(self._numbers_path, numbers)
                self._numbers = numbers
            return dict(sorted((known[name], name) for name in names))

    def number_of(self, device_id: str, program: str | None) -> int:
        """None: the one that is announced without a program. 0: there is none."""
        defn = self._device(device_id)
        name = program or self._next_program(defn) or defn.default_program
        with self._lock:  # also one that runs, and the machine has it no more
            self.numbered(device_id)
            return self._numbers.get(device_id, {}).get(name, 0)

    def program_of(self, device_id: str, number: int) -> str | None:
        """None for 0; what a radio button gives when nothing is chosen."""
        named = self.numbered(device_id)
        if number and number not in named:
            known = ", ".join(f"{n} = {name}" for n, name in named.items())
            raise Invalid(f"{device_id} has no program {number}; it has {known}")
        return named.get(number)

    def choose(self, device_id: str, program: str, *, source: str, now: datetime):
        """For somebody whose button says "loaded" and no more: the program of the load that
        waits, and of those that are announced without one."""
        with self._changing(now):
            self._pick(self._device(device_id), program)  # refused when there is none
            need = self._newest(device_id, now)
            if need is not None and need.state is State.OPEN:
                self.announce(device_id, source=source, program=program, now=now)
            self._keep_choice(device_id, program)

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

    def _after_the_exception(
        self, need: ProgramNeed, first: ProgramNeed | None, now: datetime
    ) -> ProgramNeed:
        """When it could be in time but for an exception, it gets a later one."""

        def in_time(quiet: list) -> bool:
            latest = need.model_copy(update={"quiet": quiet}).latest_start
            return latest is not None and latest >= now

        closed = self._exceptions.without_machines(now)
        usual = [span for span in need.quiet if tuple(span) not in closed]
        if in_time(usual) and not in_time(need.quiet):
            return self._at_its_turn(need, first, now)
        return need

    def _at_its_turn(
        self, need: ProgramNeed, first: ProgramNeed | None, now: datetime
    ) -> ProgramNeed:
        """The need with the times for this hour: those somebody has said, else by the
        rules. When they leave no time, as soon as it can be."""
        if need.device not in self._defs:
            return need
        opens, defn = now, self._defs[need.device]
        wished = "ready_by" in need.said and (need.wished or need.ready_by) or None
        if first is not None and first.state is not State.CANCELLED:
            opens = max(now, self._over(first, now) + need.transfer)
        try:
            times = self._by_the_rules(need, first, now)
        except Invalid:  # no rule for this hour: its time stays, what is quiet may not
            times = self._windows(defn, now, need.bound)
        need = self._if_attended(need.model_copy(update=times), now)
        if need.latest_start is None or need.latest_start < opens:
            late = self._possible_next(need, opens, now) | {"wished": wished}
            need = self._if_attended(need.model_copy(update=late), now)
        return need

    def _possible_next(self, need: ProgramNeed, opens: datetime, now: datetime) -> dict:
        """The times for as soon as it can be from `opens` on, a little late."""
        defn = self._device(need.device)
        closed = self._exceptions.without_machines(now)
        far = max([now, opens, *(end for _, end in closed)]) + MAX_AHEAD
        times = {"ready_by": far} | self._windows(defn, now, far)
        begins = need.model_copy(update=times).earliest_from(opens)
        finish = begins + need.program.duration + LATE
        return {"ready_by": finish} | self._windows(defn, now, finish)

    def go_first(self, target: str, *, now: datetime) -> ProgramNeed:
        """Urgent: this load before the others that wait, also before the one in the machine as
        long as nobody has decided on its start, and as soon as it can run."""
        with self._changing(now):
            need = self._require(target, now)
            by_flexd = need.state is State.SET and need.take and need.start > now
            if need.state is State.OPEN or by_flexd:
                again = {"state": State.OPEN, "chosen_start": None, "urgent": True}
                if need.take:  # somebody is there again
                    again["followed_at"] = now
                if by_flexd:  # an exception may have begun since
                    dated = need.model_copy(update=again)
                    first = need.after and self._find(need.after, now)
                    dated = self._at_its_turn(dated, first or None, now)
                    again |= {k: getattr(dated, k) for k in (*TIMES, *WHAT)}
                return self._registry.update_program_need(need.id, now, **again)
            if need.state is not State.QUEUED:
                raise Conflict(f"{need.id} is {need.state}; it does not wait its turn")
            house = self._registry.program_needs(now)
            turn, last = self._front_turn(need, house), in_machine(house, need.device)
            first = next((n for n in house if n.id == need.after), None)
            can_run = first is None or first.state is not State.QUEUED
            others = {}
            if can_run and last and last.state in (State.OPEN, State.MISSED):
                others[last.id] = self._back(turn + 1)
            changes = {"others": others, "turn": turn, "urgent": True}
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
        changes = opened | {k: getattr(need, k) for k in TIMES}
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
        away = self._nobody_there(since, until, now)
        quiet = dated_quiet(defn.quiet, self._tz, now, finish)
        quiet += self._exceptions.without_machines(now)
        if defn.attended == "run" and self._at_home:
            quiet += away
        unattended = [(a, b - MAY_LIE) for a, b in away if b - a > MAY_LIE]
        ends = defn.attended == "end"
        return {"quiet": quiet, "unattended": unattended if ends else []}

    def _nobody_there(self, since: datetime, until: datetime, now: datetime) -> list:
        holidays = self._exceptions.at(now).get("holidays")
        return absences(self._at_home or BY_DAY, self._tz, since, until, holidays)

    @staticmethod
    def _if_attended(need: ProgramNeed, now: datetime) -> ProgramNeed:
        """Whoever wants it at an hour when nobody is there gets it all the same."""
        latest = need.latest_start
        if need.unattended and (latest is None or latest < now):
            return need.model_copy(update={"unattended": []})
        return need

    def check_follower(
        self, device_id: str, then: str, now: datetime, *, another: bool = False, **_
    ) -> dict | None:
        """May `then` take over a load of the other one? Gives what an announcement can
        change in the need that is there, to undo it."""
        if self._device(then).watch_only or then == device_id:
            raise Invalid(f"{then} cannot take over what comes out of {device_id}")
        house = self._registry.program_needs(now)
        need = None if another else self._newest(device_id, now, house)
        if need is None or need.is_over:
            return None
        known = follower_of(house, need.id)
        if known is not None and known.device != then:
            raise Conflict(f"it goes into {known.device} already; cancel that first")
        keys = "program", "options", "chosen", "followed_at", "load", "said"
        return {k: getattr(need, k) for k in (*keys, "after", "transfer_min", *TIMES)}

    def _what_changes(
        self,
        last: ProgramNeed,
        said: dict,
        first: ProgramNeed | None,
        ready_by: str | None,
        not_before: str | None,
        now: datetime,
    ) -> dict:
        """In a need that waits, when it is announced again with what is `said`."""
        if ready_by is not None:
            _, said["ready_by"] = self.times(ready_by, None, now)
            said["wished"] = None
        if not_before is not None:
            said["not_before"] = parse_when(not_before, now, self._tz)
        if last.blocked and first is None:
            said["after"] = None  # announced again: it waits for that one no more
        times = ["ready_by", "not_before"]
        said["said"] = [k for k in times if k in said or k in last.said]
        with refusing():
            ProgramNeed.model_validate(last.model_dump() | said)
        new = {k: v for k, v in said.items() if getattr(last, k) != v}
        if new.keys() == {"followed_at"} and not said["followed_at"]:
            del new["followed_at"]  # pressed again, by somebody who does not say so
        if "options" in new:  # the one that is shown is not the one that is stored
            new["program"] = said["program"]
        elif said.get("options"):
            new.pop("program", None)  # flexd has chosen another one of them
        if last.state not in (State.OPEN, State.QUEUED):
            return {}
        # a time that is said for one that is late counts, also when it is the usual one
        is_said = ready_by is not None and last.late_until
        if new.keys() <= {"chosen", "said", "followed_at"} and not is_said:
            return new
        finish = new.get("ready_by", last.ready_by)
        new |= self._windows(self._device(last.device), now, finish)
        with refusing():
            need = ProgramNeed.model_validate(last.model_dump() | new)
        first = first or need.after and self._find(need.after, now)
        if first or self._at_home or last.late_until:
            new |= self._by_the_rules(need, first or None, now)
        need = need.model_copy(update=new)
        need = self._if_attended(need, now)
        need = self._after_the_exception(need, first or None, now)
        new |= {k: getattr(need, k) for k in (*TIMES, *WHAT)}
        self._check_possible(need, now)
        return new

    def _by_the_rules(
        self, need: ProgramNeed, first: ProgramNeed | None, now: datetime
    ) -> dict:
        """The times of a need as far as nobody has said them: by the rule for the hour it
        was announced at, and when they do not leave it the time, for the hour at which it
        is loaded with what comes out of `first`."""
        defn = self._device(need.device)
        if "ready_by" in need.said:
            wished = need.wished or need.ready_by
            times = {"ready_by": wished, "wished": None, "late_until": None}
            return times | self._windows(defn, now, wished)
        loaded = self._over(first, now) + need.transfer if first else now

        def leave_time(times: dict) -> bool:
            latest = need.model_copy(update=times).latest_start
            return latest is not None and latest >= loaded

        tried = []
        # one that has just been late gets no other rule: it would wait for the next evening
        hours = [need.announced_at] + [loaded] * bool(first or need.has_waited)
        for hour in dict.fromkeys(hours):
            try:
                opens, finish = self._times(defn, None, None, hour)
            except Invalid:
                if not tried:
                    raise
                continue  # there need be none for the hour at which it is loaded
            if "not_before" in need.said:
                opens = need.not_before
            times = {"not_before": opens, "ready_by": finish, "late_until": None}
            tried.append(times | self._windows(defn, now, finish))
        others = [] if need.chosen else self._other_programs(defn, need)
        closed = self._exceptions.without_machines(now)
        # when nobody has said when somebody is at home, being in time counts for more
        is_strict = closed or self._at_home and defn.attended != "no"
        for relaxed in ({},) if is_strict else ({}, {"unattended": []}):
            for times in tried:
                if leave_time(times | relaxed):
                    return times
            for times in tried:
                if fitting := [
                    p
                    for p in others
                    if leave_time(times | relaxed | {"program": p, "options": []})
                ]:
                    return times | {"program": fitting[0], "options": fitting}
        if is_strict:
            for times in tried:
                usual = dated_quiet(defn.quiet, self._tz, now, times["ready_by"])
                if leave_time(times | {"quiet": usual, "unattended": []}):
                    # nobody is there, or somebody has said "quiet": when that is over
                    later = need.model_copy(update=times)
                    return times | self._possible_next(later, loaded, now)
        # late is better than tomorrow: as soon as it can be, with what is ready first
        times = {"not_before": tried[-1]["not_before"]}
        soon = [
            (self._possible_next(need.on(p).model_copy(update=times), loaded, now), p)
            for p in (need.program, *others)
        ]
        found, first_ready = min(soon, key=lambda one: one[0]["ready_by"])
        # a full hour: who asks again a minute later asks the same
        bound = found["ready_by"].replace(minute=0, second=0, microsecond=0) + HOUR
        # one that flexd has chosen is named, so that nobody starts the usual one
        is_choice = need.options or first_ready.id != need.program.id
        return {
            **times,
            "ready_by": tried[0]["ready_by"],
            "late_until": bound,
            "program": first_ready,
            "options": [first_ready] if is_choice else [],
            **self._windows(defn, now, bound),
        }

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
        if first.device == device_id or would_cycle(changed, first.id, house):
            raise Invalid(f"{device_id} would wait for itself")
        return first

    def _device(self, device_id: str) -> DeviceDefinition:
        try:
            return self._defs[device_id]
        except KeyError:
            known = ", ".join(sorted(self._defs)) or "none yet"
            raise Unknown(f"unknown device {device_id!r}; known: {known}") from None

    def _to_announce(self, device_id: str) -> DeviceDefinition:
        defn = self._device(device_id)
        if defn.watch_only:
            raise Conflict(f"{device_id} is started by hand; flexd only watches it")
        return defn

    @staticmethod
    def _programs(
        defn: DeviceDefinition, groups: list[Group], *, as_metered: bool = False
    ) -> dict[str, Program]:
        """Those of the definition, then those only a meter has seen. A learned course of
        power takes the place of an estimate, never of one that somebody wrote. To plan
        with, or `as_metered`, to compare readings with."""
        own = {p.id: p for p in defn.programs}
        seen = {
            g.id: g.program if as_metered else _to_its_end(defn, own.get(g.id), g)
            for g in groups
        }
        better = {k: p for k, p in seen.items() if k not in own or own[k].is_estimate}
        return own | better

    def _known(self, defn: DeviceDefinition) -> dict[str, Program]:
        return self._programs(defn, self.learned.of(defn.id), as_metered=True)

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
        nameless = {g.id for g in groups if g.is_nameless}
        there = self._programs(defn, groups)
        wanted = defn.any_programs
        if wanted is None:
            wanted = [k for k in there if k not in nameless | SMALL_LOADS]
        found = [there[k] for k in dict.fromkeys(wanted) if k in there]
        return sorted(found, key=lambda p: p.id != defn.default_program)

    def _other_programs(
        self, defn: DeviceDefinition, need: ProgramNeed
    ) -> list[Program]:
        allowed = self._any_programs(defn, self.learned.of(defn.id))
        return [p for p in allowed if p.id != need.program.id]

    def _pick(
        self, defn: DeviceDefinition, name: str | None
    ) -> tuple[Program, list[Program]]:
        """(the program, what flexd may choose from when it is `any`)"""
        if name != ANY or ANY in (p.id for p in defn.programs):
            return self._program(defn, name), []
        if found := self._any_programs(defn, self.learned.of(defn.id)):
            return found[0], found
        raise Invalid(f"device {defn.id} has none of the programs in its any_programs")

    def _others_fitting(self, need: ProgramNeed, now: datetime) -> list[ProgramNeed]:
        """The need with each other program that is allowed and still in time."""
        try:
            defn = self._device(need.device)
        except Unknown:  # removed since
            return []
        need = need.model_copy(update={"late_until": None})
        return [
            variant
            for program in self._other_programs(defn, need)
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
        sundays = self._exceptions.at(now).get("holidays")
        rule = match_rule(rules, now, self._tz, sundays)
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

    def _last_run(
        self, device_id: str, now: datetime, house: list[ProgramNeed] | None = None
    ) -> ProgramNeed | None:
        house = house or self._registry.program_needs(now)
        ran = [n for n in house if n.device == device_id and n.state is State.DONE]
        return max(ran, key=lambda n: n.ended_at, default=None)

    def _require(self, target: str, now: datetime) -> ProgramNeed:
        need = self._find(target, now)
        if need is None:
            raise Unknown(f"device {target!r} has announced nothing; announce it first")
        return need

    def set(
        self,
        target: str,
        *,
        start: str,
        now: datetime,
        program: str | None = None,
        by_flexd: ProgramNeed | None = None,
        tell: bool = True,
    ) -> ProgramNeed:
        """The household has taken this time, for instance as the machine's own delay, and
        the program that was suggested with it, unless it names another one. `by_flexd`: for
        somebody who does what it says, the need as it was when flexd found the time."""
        with self._changing(now, tell):
            need = self._require(target, now)
            self._device(need.device)  # may have been removed since
            changes = {}
            if by_flexd is not None and need != by_flexd:
                raise Conflict(f"{need.id} has changed meanwhile")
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
            self._makes_room(need, changes, now)
            changes |= {"state": State.SET, "chosen_start": at, "ended_at": None}
            followed = by_flexd and by_flexd.followed_at
            changes |= {"execution_unknown": False, "followed_at": followed}
            # it was told the program with the time
            changes |= self._named(need, program or (need.options and need.program.id))
            return self._registry.update_program_need(need.id, now, **changes)

    def loaded(self, target: str, *, now: datetime) -> ProgramNeed:
        """A load that waited is in the machine, and its time will be taken."""
        with self._changing(now):
            need, changes, apart = self._require(target, now), {}, None
            if need.state is State.DONE and need.has_waited:
                apart, need = self._was_another(need, now)
            if need.state is State.QUEUED:
                need, changes = self._put_in(need, now)
            if need.state is not State.OPEN:
                raise Conflict(f"{need.id} is {need.state}; it does not wait")
            self._makes_room(need, changes, now)
            changes |= {"followed_at": now, "has_waited": False, "is_in": True}
            if apart:
                again = {
                    k: getattr(need, k) for k in (*RUN_FIELDS, "program", "chosen")
                }
                changes = again | changes | {"apart": apart, "reserved": self._defs}
            need = self._registry.update_program_need(need.id, now, **changes)
        self.take_times(now)  # there may be one already
        return self._require(need.id, now)

    def _was_another(
        self, need: ProgramNeed, now: datetime
    ) -> tuple[ProgramNeed, ProgramNeed]:
        """The machine ran when it was this load's turn, and nobody had said that it was in.
        It goes in only now, so somebody has washed something else. (That run as a need of
        its own, this one as it waited before); nothing is written yet."""
        defn = self._device(need.device)
        run = self._new(
            defn,
            need.program,
            need.source,
            need.actual_start or need.ended_at,
            ready_by=need.ready_by,
            **{k: getattr(need, k) for k in RUN_FIELDS} | {"taken_out": True},
        )
        fresh = {k: ProgramNeed.model_fields[k].get_default() for k in RUN_FIELDS}
        named = self._known(defn).get(need.announced_as)
        if named:  # the meter has taken it for another program, too
            named = self._program(defn, named.id)
            fresh |= {"program": named, "chosen": True}
        return run, need.model_copy(update=fresh | {"state": State.QUEUED})

    def take_times(self, now: datetime) -> None:
        """The times of those who do what flexd says, at the step their machine can be set
        to. Not for a load whose turn has come meanwhile: nobody stands beside it."""
        asked: set[str] = set()
        while True:  # one by one: the next one keeps clear of the one before
            house = self._registry.program_needs(now)
            wanted = [n for n in house if n.state is State.OPEN and n.take]
            wanted = [n for n in wanted if not n.has_waited and n.id not in asked]
            if not wanted:
                return
            need = wanted[0]
            asked.add(need.id)
            shown = self._start_times(house, now).get(need.id) or Shown(None)
            if shown.start is None:
                continue
            told = shown.to_set or {"how": None, "start_at": shown.start, "minutes": 0}
            at = told["start_at"]
            if told["how"] == "none":
                is_there = self.is_anybody_there(at)
            else:  # the timer has such a step, and somebody still stands beside it
                has_step = told["how"] == "clock" or told["minutes"] is not None
                is_there = has_step and now - need.followed_at < NO_TIME
            if not is_there:
                continue  # the household is told, and decides
            start = "now" if at <= now else at.isoformat()
            # the plan in force has it there already, unless time or its timer has moved it
            planned = self._planner and self._planner.schedule.starts.get(need.id)
            tell = planned is None or abs(max(at, now) - planned) > JUST_NOW
            with contextlib.suppress(Refused), journal.follows():  # somebody was faster
                self.set(need.id, start=start, now=now, by_flexd=need, tell=tell)

    def running(
        self,
        target: str,
        *,
        source: str,
        now: datetime,
        started_at: datetime | None = None,
        program: str | None = None,
        which: Which | None = None,
    ) -> ProgramNeed:
        """It runs, since `started_at` or now. Always accepted, also after `missed` and
        without an announcement: a registry that says otherwise is wrong. Repeating the
        report changes nothing but the program, when it names another one. `which`: somebody
        means "this" load and no other, or a "new" one, whatever flexd believes."""
        with self._changing(now):
            at, changes = started_at or now, {}
            if at <= now - KEEP_ENDED:
                raise Invalid(f"started_at {self.iso(at)} is too long ago")
            need = self._find(target, now)
            if which == "this" and need is not None:
                self._check_this(need, now)
            if which == "new" and need is not None:
                target, need = need.device, None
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
                # by its id it is this very run, however long its time has been up
                is_this = target == need.id and started_at is None
                still = is_this and need.ended_by_clock and not need.execution_unknown
                # one machine, one run: a report on an old need is about the current one
                newest = self._newest(need.device, now)
                if newest.is_live and not (changes or newest.has_just_turned):
                    if still and newest.id != need.id:
                        raise Conflict(f"{need.device} has another load since")
                    need = newest
                if still or self._is_repeated(need, now, started_at and at):
                    if started_at is None and need.ended_by_clock:
                        # it takes longer than its program, says who stands beside it
                        course = need.program.on_grid(BIN)
                        more = self._with_more_time(
                            need, need.actual_start, [round(w, 1) for w in course], now
                        )
                        if need.actual_start + more.duration <= now:
                            raise Conflict(f"{need.id} would run for more than a day")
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
                wanted = program or self._next_program(defn)
                chosen, _ = self._pick(defn, wanted)
                try:
                    _, finish = self._times(defn, None, None, now)
                except Invalid:  # nobody said by when
                    finish = at + chosen.duration
                run = {"state": State.RUNNING, "chosen_start": at, "actual_start": at}
                run["chosen"] = program is not None
                need = self._new(defn, chosen, source, now, ready_by=finish, **run)
                return self._registry.add_program_need(need, now, self._defs)
            # what it takes over is not in the other machine any more
            first = need.after and self._find(need.after, now)
            self._makes_room(need, changes, now)
            begun = first and first.is_fixed and first.start <= now
            if begun or first and first.state is State.DONE:
                others = changes.get("others", {})
                changes["others"] = others | {first.id: self._emptied(first, now)}
            changes |= {"state": State.RUNNING, "actual_start": at, "ended_at": None}
            changes |= {"execution_unknown": False} | self._named(need, program)
            return self._registry.update_program_need(need.id, now, **changes)

    def _check_this(self, need: ProgramNeed, now: datetime) -> None:
        """An old card or message must not start what has taken its place."""
        newest = self._newest(need.device, now)
        other = newest.id != need.id and newest.is_live and not newest.has_just_turned
        if other or need.reported_done or need.state is State.CANCELLED:
            raise Conflict(f"{need.id} is over, or another load is in the machine")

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
            groups = self.learned.of(defn.id)  # once: somebody may name one meanwhile
            known = self._programs(defn, groups, as_metered=True)
            planned = self._programs(defn, groups)
            first = {need.program.id: 0, defn.default_program: 1}
            programs = sorted(known.values(), key=lambda p: first.get(p.id, 2))
            found = recognise(course, offset, programs, blur_wh=blur_wh)
            shown = found and [planned[p.id] for p in found]
            change = self._recognised(need, shown, self._program(defn, None))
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
        """`program` the same as `learned`: it is none of those that are described."""
        defn = self._device(device_id)
        self.learned.name(device_id, learned, program)
        return self._describe_device(defn)

    def forget_learned(self, device_id: str, learned: str) -> None:
        self._device(device_id)
        self.learned.forget(device_id, learned)

    def take_back(self, noted: dict[journal.PutBack, journal.Changes], now) -> None:
        with self._changing(now):
            for put_back, changes in noted.items():
                for before, _ in changes.values():
                    if isinstance(before, ProgramNeed) and not self.knows(
                        before.device
                    ):
                        raise Conflict(f"{before.device} is not there any more")
                put_back(changes, now)
            # there may be another exception since
            self._date_anew(now, {key for changes in noted.values() for key in changes})

    def done(
        self, target: str, *, now: datetime, if_running: bool = False
    ) -> ProgramNeed:
        """`if_running`: for somebody who only sees that the machine rests; a need that waits
        stays as it is."""
        with self._changing(now):
            need = self._that_ran(target, now)
            ran = need.ended_by_clock and not need.execution_unknown
            if if_running and not (need.state is State.RUNNING or ran):
                return need
            if need.state is State.CANCELLED:
                raise Conflict(f"{need.id} is cancelled")
            if need.state is State.DONE and not need.ended_by_clock:
                return need
            # after its time was up it has taken longer, and what waits for it waits too
            changes = self._is_done(need, now)
            return self._registry.update_program_need(need.id, now, **changes)

    def _is_done(self, need: ProgramNeed, at: datetime) -> dict:
        over = {"state": State.DONE, "ended_at": at, "reported_done": True}
        return over | {"execution_unknown": False} | self._named(need, None)

    def _emptied(self, need: ProgramNeed, now: datetime) -> dict:
        return self._is_done(need, need.ended_at or now) | {"taken_out": True}

    def _makes_room(self, need: ProgramNeed, changes: dict, now: datetime) -> None:
        """This load is in the machine, so the one before is not any more."""
        last = self._last_run(need.device, now)
        others = changes.get("others", {})
        if last and last.id != need.id and not last.taken_out and last.id not in others:
            changes["others"] = others | {last.id: {"taken_out": True}}

    def note_drum(self, need: ProgramNeed, now: datetime) -> None:
        """`need` is a new load in the machine. That the one before is out is written down
        later, when it gets its time, and belongs to it all the same."""
        last = self._last_run(need.device, now)
        if need.state is State.OPEN and last and not last.taken_out:
            journal.note(self._registry.take_back, last.id, last, last)

    def full(self, now: datetime, house: list[ProgramNeed] | None = None) -> dict:
        """device -> the need whose load is still in it, for machines whose load does not
        keep. Another load in the machine says that it is out."""
        house = house or self._registry.program_needs(now)
        found = {}
        for defn in self._defs.values():
            last = self._last_run(defn.id, now, house)
            if defn.attended != "end" or last is None or last.taken_out:
                continue
            newer = any(
                n.is_fixed or n.state is State.OPEN and not n.has_waited
                for n in house
                if n.device == defn.id
            )
            if not newer and now - lies_since(last) < LIES_AT_MOST:
                found[defn.id] = last
        return found

    def _ran(self, target: str, now: datetime) -> ProgramNeed:
        """The run whose load is meant, by its id or as the last one of the machine."""
        need = self._require(target, now)
        begun = need.state is State.RUNNING or need.execution_unknown
        if target in self._defs and not begun:
            need = self._last_run(target, now) or need
        if not (begun or need.state is State.DONE):
            raise Conflict(f"{need.id} is {need.state}; it has not run")
        return need

    def taken_out(self, target: str, *, now: datetime) -> ProgramNeed:
        """Somebody has emptied the machine, and so it was done."""
        with self._changing(now):
            need = self._ran(target, now)
            changes = self._emptied(need, now)
            return self._registry.update_program_need(need.id, now, **changes)

    def remind(self, target: str, *, in_min: float, now: datetime) -> ProgramNeed:
        """Say once more, so many minutes from now, that the machine is full."""
        with self._changing(now):
            need = self._ran(target, now)
            at = now + timedelta(minutes=in_min)
            return self._registry.update_program_need(need.id, now, remind_at=at)

    # -- exceptions, and what the household is told ------------------------------------
    def set_exception(
        self, kind: str, *, until: str | None, since: str | None, now: datetime
    ) -> dict:
        """`until` None: it is over. What waits gets new times; what somebody has decided on
        stays."""
        with self._changing(now):
            span = None
            if until is not None:
                begins = parse_when(since, now, self._tz) if since else now
                span = begins, self._until(until, begins)
            self._except(kind, span, now)
        return self.exceptions(now)

    def _except(self, kind: str, span: tuple | None, now: datetime) -> None:
        before = self._exceptions.set(kind, span, now)
        journal.note(self._put_back_exception, kind, before, span)
        self._date_anew(now)

    def _date_anew(self, now: datetime, only: Container[str] | None = None) -> None:
        """What waits, by the exceptions of now."""
        house = {n.id: n for n in self._registry.program_needs(now)}
        changes = {}
        for need in house.values():
            waits = need.state in (State.OPEN, State.QUEUED)
            if waits and (only is None or need.id in only):
                dated = self._at_its_turn(need, house.get(need.after), now)
                changes[need.id] = {k: getattr(dated, k) for k in (*TIMES, *WHAT)}
        if changes:
            one, its = changes.popitem()
            with journal.follows():
                self._registry.update_program_need(one, now, others=changes, **its)

    def _put_back_exception(self, changes: journal.Changes, now: datetime) -> None:
        for kind, (before, after) in changes.items():
            if self._exceptions.at(now).get(kind) != after:
                raise Conflict("somebody has changed it since")
            self._except(kind, before, now)

    def is_anybody_there(self, at: datetime) -> bool:
        day = timedelta(days=1)
        away = self._nobody_there(at - day, at + day, at)
        return not any(a <= at < b for a, b in away)

    def _until(self, value: str, begins: datetime) -> datetime:
        """A time as everywhere, or a date: until that day is over."""
        try:
            day = date.fromisoformat(value) if len(value) == 10 else None
        except ValueError:
            day = None
        if day is None:
            return parse_when(value, begins, self._tz)
        return at_local(day + timedelta(days=1), "00:00", self._tz)[0]

    def exceptions(self, now: datetime) -> dict:
        return {
            kind: {"since": self.iso(a), "until": self.iso(b)}
            for kind, (a, b) in self._exceptions.at(now).items()
        }

    def messages(self, now: datetime, *, starts: bool = False) -> list[dict]:
        """What the household has to know now (flexd.household). `starts`: also that the
        best start of a machine has come, for those who want to be told."""
        if self._is_away(now):
            return []
        house = self._registry.program_needs(now)
        full, started, without = self._to_do(now, house)
        said = [(n, n.chosen_start) for n in started]
        if starts:
            said += self._best_starts(now, house)

        def clock(at: datetime) -> str:
            return self.words.at(at.astimezone(self._tz), now.astimezone(self._tz))

        kinds = {d.id: d.type for d in self._defs.values()}
        told = self.names(), kinds, self._there(now), now, clock, self.words
        return for_the_household(full, said, without, *told)

    def _there(self, now: datetime) -> Callable[[datetime], datetime]:
        """The first moment from a time on at which somebody is at home and awake."""
        day = timedelta(days=1)
        away = self._nobody_there(now - 2 * day, now + 8 * day, now)
        return lambda at: next((b for a, b in away if a <= at < b), at)

    def _best_starts(self, now: datetime, house: list[ProgramNeed]) -> list[tuple]:
        """(need, since when flexd says so). When it changes its mind, the next time is
        another message."""
        times, since = self._start_times(house, now), {}
        for need in house:
            shown = times.get(need.id)
            if need.state is State.OPEN and shown:
                if self._start_now_until(need, shown.start, now):
                    since[need.id] = self._start_since.get(need.id, now)
        self._start_since = since
        return [(n, since[n.id]) for n in house if n.id in since]

    def _is_away(self, now: datetime) -> bool:
        away = self._exceptions.at(now).get("away")
        return away is not None and away[0] <= now

    def _to_do(self, now: datetime, house: list[ProgramNeed]) -> tuple[list, ...]:
        """What for_the_household() is about."""
        full = [
            (n, then)
            for n in self.full(now, house).values()
            for then in [follower_of(house, n.id)]
            # the dryer is still busy, and whoever filled it knows
            if then is None or then.state is not State.QUEUED
        ]
        # any time that could be taken has been, see take_times()
        without = [
            n for n in house if n.state is State.OPEN and n.take and not n.has_waited
        ]
        started = [
            n
            for n in house
            if n.state is State.SET and n.chosen_start <= now and self._is_by_hand(n)
        ]
        return full, started, without

    def at_a_glance(self, now: datetime) -> dict:
        """For a display that everybody can see: what somebody has to do now, and what runs.
        Nothing about later, and nothing at all while the house is empty: that it is empty
        is nobody's business."""
        if self._is_away(now):
            return {"tasks": [], "running": []}
        house = self._registry.program_needs(now)

        def about(need: ProgramNeed) -> dict:
            defn = self._defs.get(need.device)
            named = {"name": defn and defn.name, "type": defn and defn.type}
            # another one of the kind has no name either
            named["twin"] = defn is not None and self._has_twin(defn)
            return {"id": need.device, **named, "load": need.load}

        full, to_start, without = self._to_do(now, house)
        tasks = [
            {
                "kind": "empty",
                **about(need),
                "since": self.iso(need.ended_at),
                "is_known": need.reported_done,
                "then": then and about(then),
            }
            for need, then in full
        ]
        waiting = [n for n in without if no_time_since(n) <= now]
        tasks += [
            {"kind": "start", **about(n), "program": n.program.id} for n in to_start
        ]
        tasks += [
            {"kind": "no-time", **about(n), "latest_start": self.iso(n.last_call)}
            for n in waiting
        ]
        running = [
            {
                **about(n),
                "ready_at": self.iso(n.end) if n.program.origin != "unknown" else None,
                "latest_end": self.iso(self._last_end(n)),
                "is_typical": n.program.origin == "typical",
            }
            for n in house
            if n.state is State.RUNNING
        ]
        return {"tasks": tasks, "running": running}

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
        times, full = self._start_times(house, now), self.full(now, house)
        there = self._there(now) if full else None
        return [
            {
                **self._describe_device(d),
                # when it is ready when nobody says a time; None: somebody has to
                "usual_ready_by": self.iso(self._usual_ready_by(d, now)),
                # its load is still in the drum, as far as anybody has said
                "to_empty": self._describe_full(full.get(d.id), house, now, there),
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

    def _describe_full(
        self, need: ProgramNeed | None, house: list, now: datetime, there
    ) -> dict | None:
        if need is None:
            return None
        then = follower_of(house, need.id)
        # as in _to_do(): nobody is told while the dryer is busy
        is_told = then is None or then.state is not State.QUEUED
        reminds_at = self._next_reminder(need, now, there) if is_told else None
        return {
            "need": need.id,
            "load": need.load,
            "since": self.iso(need.ended_at),
            "is_known": need.reported_done,  # else only its time is up
            "is_started": not need.execution_unknown,  # else a start was only planned
            "planned_for": self.iso(need.chosen_start),
            # the need that takes it over, when its machine is free
            "then": then and then.state is not State.QUEUED and then.id or None,
            "remind_min": REMIND_MIN,
            # the next message about it, which waits until somebody is awake; None: none
            "reminds_at": self.iso(reminds_at),
        }

    def _next_reminder(
        self, need: ProgramNeed, now: datetime, there
    ) -> datetime | None:
        """When messages() will say next that this load has to come out."""
        away = self._exceptions.at(now).get("away")
        for at in reminders(need, there):
            if away and away[0] <= at < away[1]:
                at = away[1]  # it says nothing until then
            if at > now and at - lies_since(need) < LIES_AT_MOST:
                return at
        return None

    def find(self, target: str, now: datetime) -> ProgramNeed:
        """By the id of a need, or of a device for its newest one."""
        return self._require(target, now)

    @property
    def timezone(self) -> str:
        return self._tz.key

    def names(self) -> dict[str, str]:
        return {d.id: self._name(d) for d in self._defs.values()}

    def _name(self, defn: DeviceDefinition) -> str:
        return defn.name or self.words.machine(
            defn.type, defn.id, not self._has_twin(defn)
        )

    def _has_twin(self, defn: DeviceDefinition) -> bool:
        """Another one of the kind has no name either."""
        others = (d for d in self._defs.values() if d.id != defn.id)
        return any(d.type == defn.type and not d.name for d in others)

    def current(self, device_id: str, now: datetime) -> ProgramNeed | None:
        """The load the machine has to do with now, None when there is none."""
        self._device(device_id)
        need = self._newest(device_id, now)
        return None if need is None or need.is_over else need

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
        if start and need.state is State.OPEN and need.late_until:
            reason = (
                f"ready at {self.iso(start + program.duration)}, after "
                f"{self.iso(need.ready_by)}, when the rule of the house wants it"
                f"{self._way_out(need, now)}"
            )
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
            # where its meter still sees several programs: when the longest of them ends
            "latest_end": self.iso(self._last_end(need)),
            # about when its turn comes; nothing to start a machine by
            "expected_start": self.iso(about),
            "latest_start": None if watched or undated else self.iso(latest),
            # that is for the next one in the chain as well, not only for `ready_by`
            "latest_for_next": self._last_useful(need.on(program), now) is not None,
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
            # what its own timer has to be set to (`delay` of the device)
            "to_set": shown.to_set
            and {
                k: self.iso(v) if isinstance(v, datetime) else v
                for k, v in shown.to_set.items()
            },
            # "start it now", and for how long that holds; for whatever can start a machine
            "start_now_until": self.iso(self._start_now_until(need, start, now)),
            "urgent": need.urgent,
            # its turn has come, and nobody has said that it is in the machine
            "just_turned": need.has_just_turned,
            "take": need.take,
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
    def _last_end(need: ProgramNeed) -> datetime | None:
        """Of a run that may last longer than its likeliest program."""
        is_known = need.state is State.RUNNING and need.program.origin != "unknown"
        return need.latest_end if is_known and need.latest_end > need.end else None

    def _is_by_hand(self, need: ProgramNeed) -> bool:
        """The machine has no timer: somebody has to start it at its time."""
        defn = self._defs.get(need.device)
        return defn is not None and defn.delay == "none"

    def _start_now_until(
        self, need: ProgramNeed, start: datetime | None, now: datetime
    ) -> datetime | None:
        """A recommendation to start the machine at once: it is loaded, its best start has
        come, and it may run now. For as long as it may start without a break and the plan
        behind it holds. Something may follow it with nobody there, so whatever is not known
        counts as no. Not for one that runs by its own timer."""
        defn, holds = self._defs.get(need.device), self.plan_holds(now)
        waits = need.state is State.OPEN
        waits |= need.state is State.SET and self._is_by_hand(need)
        if defn is None or defn.watch_only or not (waits and need.is_in and holds):
            return None
        if start is None or start > now:
            return None
        until = self.by_the_rules_of(now, need).may_start_until(now)
        return until and min(holds, until)

    def by_the_rules_of(self, now: datetime, need: ProgramNeed) -> ProgramNeed:
        """Also when it must not run since somebody has said "quiet", after its time was
        taken."""
        closed = self._windows(self._device(need.device), now, need.bound)
        both = {k: [*getattr(need, k), *windows] for k, windows in closed.items()}
        return need.model_copy(update=both)

    @staticmethod
    def _how_sure(need: ProgramNeed) -> str | None:
        if need.state is not State.RUNNING or need.seen != "known":
            return need.seen if need.state is State.RUNNING else None
        return "likely" if need.maybe else "certain"

    @staticmethod
    def _last_useful(need: ProgramNeed, now: datetime) -> datetime | None:
        """The one that also leaves the next in the chain its time, for as long as there is
        one."""
        useful = need.due and not need.late_until and need.latest_useful
        return useful if useful and useful >= max(now, need.earliest or now) else None

    def _last_moment(self, need: ProgramNeed, now: datetime) -> datetime | None:
        return self._last_useful(need, now) or need.last_call

    def _describe_programs(
        self, need: ProgramNeed, known: dict, now: datetime
    ) -> list[dict]:
        """What flexd chooses from, the suggested one first: until when each is possible,
        its best time, and what the house would pay more. For a need that was missed or
        is late the programs that still fit. Else empty."""
        if need.state is State.MISSED:
            found = self._others_fitting(need, now)
        elif need.state is State.OPEN and need.late_until:
            others = self._others_fitting(need, now)
            found = [need, *others] if others or need.options else []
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
        placed = self.placement(house, now)
        times = placed.shown if placed else {}
        for need in house:
            later = need.state is State.SET and need.start > now + JUST_NOW
            shown, defn = times.get(need.id), self._defs.get(need.device)
            if later:
                shown = Shown(need.start)
                if need.is_awaited and need.may_start(now):
                    fits = placed is None or placed.fits_beside(need, now)
                    shown = shown._replace(better_now=fits)
            if (later or need.state is State.OPEN) and shown and shown.start:
                if defn is not None and defn.delay:
                    told = self._to_set(need, defn, shown.start, now, placed)
                    shown = shown._replace(to_set=told)
                times[need.id] = shown
        starts = {name: shown.start for name, shown in times.items()}
        waiting = turns(house, starts, now)
        return times | {
            n.id: Shown(waiting.get(n.id), n.blocked or "another load comes first")
            for n in queue_of(house)
        }

    def _to_set(
        self,
        need: ProgramNeed,
        defn: DeviceDefinition,
        start: datetime,
        now: datetime,
        placed: Placement | None,
    ) -> dict:
        """What to do at the machine. `minutes` None: its timer has no step that fits, or it
        has none."""
        minutes = None
        if start <= now + JUST_NOW:
            minutes, start = 0, now
        elif defn.delay in ("start-in", "ready-in"):
            step = timedelta(minutes=defn.delay_step_min)
            to_end = defn.delay == "ready-in"
            if need.state is State.SET:  # as long as it can still be read off
                length = need.program.duration if to_end else timedelta(0)
                exact = start - now + length
                near = round(exact / step) * step
                if near and abs(near - exact) <= STILL_TRUE:
                    minutes = near / timedelta(minutes=1)
            else:
                minutes = self.delay(
                    need, start, step, now, placed, to_end=to_end, loads=self.loads(now)
                )
            if minutes is not None and need.state is not State.SET:
                start = now + timedelta(minutes=minutes)
                start -= need.program.duration if to_end else timedelta(0)
        return {
            "how": defn.delay,
            "minutes": minutes,
            "start_at": start,
            "ready_at": start + need.program.duration,
        }

    def placement(self, house: list[ProgramNeed], now: datetime) -> Placement | None:
        return self._planner and self._planner.placement(house, now)

    @staticmethod
    def delay(
        need: ProgramNeed,
        start: datetime,
        step: timedelta,
        now: datetime,
        placed: Placement | None,
        *,
        to_end: bool = False,
        loads: Sequence[tuple] = (),  # read once for each step that is tried
    ) -> float | None:
        """The minutes to set at a timer with such steps for the start nearest to `start` at
        which it may run; it counts to the start or `to_end`."""
        length = need.program.duration if to_end else timedelta(0)
        exact = max(start - now, timedelta(0)) + length
        below = exact // step
        for k in sorted((below, below + 1), key=lambda k: abs(k * step - exact)):
            at = now + k * step - length
            if at >= now and (placed is None or placed.fits_beside(need, at, loads)):
                return k * (step / timedelta(minutes=1))
        return None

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
