"""What the household and the power meters report about its machines, and what follows: a load
is announced, waits, gets its start, runs and is over.

Which machines there are is in flexd.device_catalog, when a load may run in flexd.house_rules,
and how it is all shown in flexd.device_view. Loads live in the registry (flexd.needs). Any
client may report on any machine: they are the household's, and a machine that runs is running
whoever says so. `source` records who announced it.
"""

import contextlib
import threading
from collections.abc import Callable, Container, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo


from flexd import journal
from flexd.config import DeadlineRule, DeviceDefinition
from flexd.device_catalog import (
    DeviceCatalog,
    refusing,
)
from flexd.errors import Conflict, Invalid, Refused, Unknown
from flexd.house_rules import MAX_AHEAD, HouseRules
from flexd.household import NO_TIME, Exceptions
from flexd.joint import Placement, Shown
from flexd.learned import Learned, SeenRun, choose, is_like, recognise
from flexd.localtime import parse_when
from flexd.metering import BIN, MAX_BINS, QUIET, Run
from flexd.models import parse_generated_at, plain
from flexd.needs import (
    JUST_NOW,
    PLANNING,
    Program,
    ProgramNeed,
    State,
    follower_of,
    in_machine,
    is_taken,
    linked,
    queue_of,
    settle,
    suggested,
    turns,
    would_cycle,
)
from flexd.registry import KEEP_ENDED
from flexd.words import Language

# a client may repeat "it runs" a little longer than the program should take
STILL_THE_SAME = timedelta(minutes=30)
STILL_TRUE = timedelta(minutes=10)  # so long after it was set a timer shows about that
MAX_DEVICES = 100
MAX_ON_TRIAL = 5  # machines that only a report has named
MAX_QUEUED = 10  # loads that wait for one machine
DOUBLE_PRESS = timedelta(seconds=5)  # "one more load" twice in this time is one
# of a need: what a new date changes, and what it can change as well
TIMES = "ready_by", "not_before", "quiet", "unattended", "wished", "late_until"
DATED = *TIMES, "program", "options"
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
ASKS = "question"  # the source of a need that is in no registry
SAY_BOTH = "to report a machine flexd does not know, say power_w and duration_min"
Which = Literal["this", "new"]


def lies_since(need: ProgramNeed) -> datetime:
    return max(need.ended_at, need.remind_at or need.ended_at)


def _said(ready_by: str | None, not_before: str | None) -> list[str]:
    """What the rules of the house may not change any more."""
    times = {"ready_by": ready_by, "not_before": not_before}
    return [name for name, value in times.items() if value is not None]


def _bins_before(need: ProgramNeed, since: datetime) -> int:
    """How much of the run nobody measured, because flexd or the meter was away."""
    return max(round((since - need.actual_start) / BIN), 0)


def past_instant(value: str, field: str, now: datetime) -> datetime:
    """When something was, as a client says it."""
    at = parse_generated_at(value, field=field)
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
        self._lock = threading.RLock()  # find-then-write is one step, see _changing()
        self._exceptions = exceptions or Exceptions(None)
        self.catalog = DeviceCatalog(
            definitions,
            tz=ZoneInfo(tz),
            lock=self._lock,
            path=path,
            reserved=reserved,
            learned=learned or Learned(None),
            language=language,
            choices_path=choices_path,
            numbers_path=numbers_path,
        )
        self.rules = HouseRules(
            self.catalog,
            tz=ZoneInfo(tz),
            deadline_rules=deadline_rules,
            at_home=at_home,
            exceptions=self._exceptions,
        )
        self.registry = registry
        registry.at_its_turn = self.rules.at_its_turn
        self._planner = planner  # flexd.joint; None: no times are suggested
        self._on_change = on_change  # called when there is something new to plan
        # something that clients show has changed
        self.on_shown: Callable[[], None] = lambda: None
        # what the demands in the plan draw, for the power limits; flexd.actions knows it
        self.loads: Callable[[datetime], list[tuple]] = lambda now: []

    def held(self) -> threading.RLock:
        """Nobody changes a need meanwhile."""
        return self._lock

    @contextmanager
    def _changing(self, now: datetime, tell: bool = True):
        """One change at a time; a new solve when it concerns the plan, unless whoever makes
        it knows that the plan stays as it is."""
        with self._lock:
            before = self.registry.snapshot(now).generation
            yield
            changed = self.registry.snapshot(now).generation != before
        if changed:
            self.on_shown()
        if changed and tell and self._on_change is not None:
            self._on_change()

    # -- the machines themselves -------------------------------------------------------------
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
            defn = self.catalog.redescribed(
                device_id, definition, keep=keep, only_new=only_new, version=version
            )
            runs = {n.id for n in self.registry.program_needs(now)}
            if (
                device_id in self.catalog.reserved
                or device_id in runs
                or self.registry.get(device_id)
            ):
                raise Conflict(f"{device_id!r} is the id of a demand or a run")
            if (
                device_id not in self.catalog.saved
                and len(self.catalog.definitions) >= MAX_DEVICES
            ):
                raise Conflict(f"flexd keeps at most {MAX_DEVICES} devices")
            if self._planner is not None:
                self._planner.check_fits(device_id, defn)
            for need in self.registry.program_needs(now) if defn.watch_only else ():
                waits = need.state in (State.QUEUED, State.OPEN, State.SET)
                if need.device == device_id and waits:
                    raise Conflict(f"{need.id} waits for its start; cancel it first")
            is_new = device_id not in self.catalog.saved
            self.catalog.write(self.catalog.saved | {device_id: defn})
            self.on_shown()
            return self.catalog.describe(defn), is_new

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
            if there := self.catalog.definitions.get(device_id):
                need = self.current(device_id, now)
                if not there.on_trial or need and need.state is State.RUNNING:
                    return
            on_trial = sum(bool(d.on_trial) for d in self.catalog.saved.values())
            if there is None and on_trial >= MAX_ON_TRIAL:
                raise Conflict(
                    f"flexd knows {on_trial} machines by a report only, and takes in no "
                    "more; describe one of them, or this one"
                )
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
            on_trial = [d.id for d in self.catalog.saved.values() if d.on_trial]
            known = on_trial and {n.device for n in self.registry.program_needs(now)}
            gone = [name for name in on_trial if name not in known]
            for name in gone:
                self.remove_device(name, now=now)
        return gone

    def remove_device(self, device_id: str, *, now: datetime) -> None:
        with self._lock:
            self.catalog.check_saved(device_id)
            self.catalog.definition(device_id)
            house = self.registry.program_needs(now)
            own = [n for n in house if n.device == device_id and not n.is_over]
            if need := own[0] if own else None:
                raise Conflict(
                    f"device {device_id!r} has a need that is {need.state}; report it "
                    "done or cancel it first"
                )
            self.catalog.write(
                {k: d for k, d in self.catalog.saved.items() if k != device_id}
            )
            self.on_shown()
            self.catalog.learned.forget(device_id)
            self.catalog.keep_choice(device_id, None)

    def choose(self, device_id: str, program: str, *, source: str, now: datetime):
        """For somebody whose button says "loaded" and no more: the program of the load that
        waits, and of those that are announced without one."""
        with self._changing(now):
            defn = self.catalog.definition(device_id)
            self.catalog.pick(defn, program)  # refused when there is none
            need = self.current_or_last(device_id, now)
            if need is not None and need.state is State.OPEN:
                self.announce(device_id, source=source, program=program, now=now)
            self.catalog.keep_choice(device_id, program)

    # -- which load is meant -----------------------------------------------------------------
    def current_or_last(
        self, device_id: str, now: datetime, house: list[ProgramNeed] | None = None
    ) -> ProgramNeed | None:
        """The one in the machine, else the next one, else the last one."""
        if house is None:
            house = self.registry.program_needs(now)
        last = in_machine(house, device_id)
        queue = queue_of([n for n in house if n.device == device_id])
        return last if is_taken(last) or not queue else queue[0]

    def current(self, device_id: str, now: datetime) -> ProgramNeed | None:
        """The load the machine has to do with now, None when there is none."""
        self.catalog.definition(device_id)
        need = self.current_or_last(device_id, now)
        return None if need is None or need.is_over else need

    def _find_or_none(self, target: str, now: datetime) -> ProgramNeed | None:
        """The newest one of a device, or by the id of a need; None when a known device
        has none."""
        if target in self.catalog.definitions:
            return self.current_or_last(target, now)
        for need in self.registry.program_needs(now):
            if need.id == target:
                return need
        raise Unknown(
            f"no need or device {target!r}; devices: {', '.join(sorted(self.catalog.definitions))}"
        )

    def find(self, target: str, now: datetime) -> ProgramNeed:
        """By the id of a need, or of a device for its newest one."""
        need = self._find_or_none(target, now)
        if need is None:
            raise Unknown(f"device {target!r} has announced nothing; announce it first")
        return need

    def _last_run(
        self, device_id: str, now: datetime, house: list[ProgramNeed] | None = None
    ) -> ProgramNeed | None:
        house = house or self.registry.program_needs(now)
        ran = [n for n in house if n.device == device_id and n.state is State.DONE]
        return max(ran, key=lambda n: n.ended_at, default=None)

    def _that_ran(self, target: str, now: datetime) -> ProgramNeed:
        """The need that somebody means with "done". By the name of the machine it is not a
        load that has just got its turn: that one cannot be done yet."""
        need = self.find(target, now)
        waits = need.state is State.QUEUED or need.has_just_turned
        later = need.has_waited and need.state is State.SET and need.chosen_start > now
        if target not in self.catalog.definitions or not (waits or later):
            return need
        last = self._last_run(need.device, now)
        soonest = min(v.program.duration for v in need.variants)
        cannot_be = later or not need.has_waited or now < need.announced_at + soonest
        return last if last and (cannot_be or last.ended_by_clock) else need

    def _ran(self, target: str, now: datetime) -> ProgramNeed:
        """The run whose load is meant, by its id or as the last one of the machine."""
        need = self.find(target, now)
        begun = need.state is State.RUNNING or need.execution_unknown
        if target in self.catalog.definitions and not begun:
            need = self._last_run(target, now) or need
        if not (begun or need.state is State.DONE):
            raise Conflict(f"{need.id} is {need.state}; it has not run")
        return need

    # -- announce ----------------------------------------------------------------------------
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
            chosen, options = self.catalog.pick(defn, program)
            last = self.current_or_last(device_id, now)
            first = after and self._before(device_id, after, now, last, another)
            said: dict = {} if load is None else {"load": plain(load)}
            said["followed_at"] = now if take else None
            if program is not None:
                said |= {"program": chosen, "options": options, "chosen": not options}
            if first:
                said["after"] = first.id
            if transfer_min is not None:
                said["transfer_min"] = transfer_min
            over = last is not None and last.id == instead_of
            house = self.registry.program_needs(now)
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
                    last = self.registry.update_program_need(last.id, now, **new)
                return last, "changed" if is_in or not same else "unchanged"
            if program is None and (program := self.catalog.next_program(defn)):
                chosen, options = self.catalog.pick(defn, program)
                said["chosen"] = not options
            waits |= bool(first) and first.state is State.QUEUED
            waits_for_it = waits or bool(first) and not first.is_over
            said["is_in"] = not waits_for_it and (loaded or not (first or another))
            try:
                opens, finish = self.rules.deadline_for(defn, ready_by, not_before, now)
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
            need = self.rules.dated(need, first or None, now)
            too_late = need.latest_start < now
            if too_late and last is not None and last.state is State.MISSED:
                if last.ready_by == need.ready_by:
                    return last, "unchanged"  # pressed again, and still too late
            added = self.registry.add_program_need(
                need,
                now,
                self.catalog.definitions,
                instead_of=instead_of if over else None,
            )
            if is_full:  # what was in there is out
                emptied: dict = {}
                self._makes_room(added, emptied, now)
                self.registry.update_program_need(added.id, now, **emptied)
            return added, "new"

    def _to_announce(self, device_id: str) -> DeviceDefinition:
        defn = self.catalog.definition(device_id)
        if defn.watch_only:
            raise Conflict(f"{device_id} is started by hand; flexd only watches it")
        return defn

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
        wanted = program if there else program or self.catalog.next_program(defn)
        chosen, options = self.catalog.pick(defn, wanted)
        what = {"options": options, "chosen": bool(wanted) and not options}
        if there:
            said = what | {"program": chosen} if program else {}
            new = self._what_changes(there, said, None, ready_by, not_before, now)
            return settle(there.model_copy(update=new), now)
        opens, due = self.rules.deadline_for(defn, ready_by, not_before, now)
        what["said"] = _said(ready_by, not_before)
        with refusing():
            need = self._new(
                defn, chosen, ASKS, now, ready_by=due, not_before=opens, **what
            )
        (need,) = linked([self.rules.dated(need, None, now)])
        return settle(need, now)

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
            _, said["ready_by"] = self.rules.parse_times(ready_by, None, now)
            said["wished"] = None
        if not_before is not None:
            said["not_before"] = parse_when(not_before, now, self.rules.tz)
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
        new |= self.rules.windows(self.catalog.definition(last.device), now, finish)
        with refusing():
            need = ProgramNeed.model_validate(last.model_dump() | new)
        first = first or need.after and self._find_or_none(need.after, now)
        if first or self.rules.at_home or last.late_until:
            new |= self.rules.by_the_rules(need, first or None, now)
        need = need.model_copy(update=new)
        need = self.rules.if_attended(need, now)
        need = self.rules.after_the_exception(need, first or None, now)
        new |= {k: getattr(need, k) for k in DATED}
        self.rules.check_possible(need, now)
        return new

    def _new(self, defn, program, source, now, *, ready_by, not_before=None, **state):
        return ProgramNeed(
            id=defn.id,  # the registry gives each run its own
            device=defn.id,
            source=source,
            program=program.model_copy(deep=True),
            ready_by=ready_by,
            not_before=not_before,
            announced_at=now,
            **self.rules.windows(defn, now, ready_by),
            **state,
        )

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
        first = self.find(target, now)
        house = {n.id: n for n in self.registry.program_needs(now)}
        changed = None if another or last is None or last.is_over else last.id
        if target in self.catalog.definitions:
            live = [n for n in house.values() if not n.is_over]
            awaited = {n.after for n in live if n.id != changed}
            free = [n for n in live if n.device == target and n.id not in awaited]
            first = max(free, key=lambda n: n.revision, default=first)
        if first.state in (State.CANCELLED, State.MISSED):
            raise Invalid(f"{first.device} was {first.state}; announce it first")
        if first.device == device_id or would_cycle(changed, first.id, house):
            raise Invalid(f"{device_id} would wait for itself")
        return first

    def check_follower(
        self, device_id: str, then: str, now: datetime, *, another: bool = False, **_
    ) -> dict | None:
        """May `then` take over a load of the other one? Gives what an announcement can
        change in the need that is there, to undo it."""
        if self.catalog.definition(then).watch_only or then == device_id:
            raise Invalid(f"{then} cannot take over what comes out of {device_id}")
        house = self.registry.program_needs(now)
        need = None if another else self.current_or_last(device_id, now, house)
        if need is None or need.is_over:
            return None
        known = follower_of(house, need.id)
        if known is not None and known.device != then:
            raise Conflict(f"it goes into {known.device} already; cancel that first")
        keys = "program", "options", "chosen", "followed_at", "load", "said"
        return {k: getattr(need, k) for k in (*keys, "after", "transfer_min", *TIMES)}

    def _is_in(self, need: ProgramNeed, now: datetime) -> bool:
        """Now it is in the machine, and what it takes over is not in the other one any more.
        False when that is no news, or cannot be yet."""
        first = need.after and self._find_or_none(need.after, now)
        if need.is_in or need.state not in (State.OPEN, State.SET):
            return False
        if first and not first.is_over:
            return False
        changes: dict = {"has_waited": False, "is_in": True}
        self._makes_room(need, changes, now)
        if first and first.state is State.DONE and not first.taken_out:
            others = changes.get("others", {})
            changes["others"] = others | {first.id: self._emptied(first, now)}
        self.registry.update_program_need(need.id, now, **changes)
        return True

    # -- loads that wait for the machine -----------------------------------------------------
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
            self.rules.check_possible(need, now)
        need = need.model_copy(update={"state": State.QUEUED})
        return self.registry.add_program_need(
            need, now, self.catalog.definitions
        ), "new"

    def go_first(self, target: str, *, now: datetime) -> ProgramNeed:
        """Urgent: this load before the others that wait, also before the one in the machine as
        long as nobody has decided on its start, and as soon as it can run."""
        with self._changing(now):
            need = self.find(target, now)
            by_flexd = need.state is State.SET and need.take and need.start > now
            if need.state is State.OPEN or by_flexd:
                again = {"state": State.OPEN, "chosen_start": None, "urgent": True}
                if need.take:  # somebody is there again
                    again["followed_at"] = now
                if by_flexd:  # an exception may have begun since
                    dated = need.model_copy(update=again)
                    first = need.after and self._find_or_none(need.after, now)
                    dated = self.rules.at_its_turn(dated, first or None, now)
                    again |= {k: getattr(dated, k) for k in DATED}
                return self.registry.update_program_need(need.id, now, **again)
            if need.state is not State.QUEUED:
                raise Conflict(f"{need.id} is {need.state}; it does not wait its turn")
            house = self.registry.program_needs(now)
            turn, last = self._front_turn(need, house), in_machine(house, need.device)
            first = next((n for n in house if n.id == need.after), None)
            can_run = first is None or first.state is not State.QUEUED
            others = {}
            if can_run and last and last.state in (State.OPEN, State.MISSED):
                others[last.id] = self._back(turn + 1)
            changes = {"others": others, "turn": turn, "urgent": True}
            return self.registry.update_program_need(need.id, now, **changes)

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
        house = self.registry.program_needs(now)
        first = next((n for n in house if n.id == need.after), None)
        opened = {"state": State.OPEN, "announced_at": now, "has_waited": True}
        need = self.rules.at_its_turn(need.model_copy(update=opened), first, now)
        changes = opened | {k: getattr(need, k) for k in TIMES}
        last = in_machine(house, need.device)
        if is_taken(last):
            back = self._back(self._front_turn(need, house))
            over = {"state": State.DONE, "ended_at": now, "reported_done": True}
            ran = last.state is State.RUNNING
            changes["others"] = {last.id: over if ran else back}
        return need, changes

    # -- when to start -----------------------------------------------------------------------
    def start_times(self, house: list[ProgramNeed], now: datetime) -> dict:
        placed = self.placement(house, now)
        times = placed.shown if placed else {}
        for need in house:
            later = need.state is State.SET and need.start > now + JUST_NOW
            shown, defn = times.get(need.id), self.catalog.definitions.get(need.device)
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

    def start_and_reason(
        self, need: ProgramNeed, now: datetime, times: dict | None = None
    ) -> Shown:
        if times is None:
            # as it was read: with another program since, it has no time until it is read again
            house = self.registry.program_needs(now)
            house = [need if n.id == need.id else n for n in house]
            times = self.start_times(house, now)
        return times.get(need.id) or Shown(
            need.start if need.is_live else None, self._reason(need, now)
        )

    def _reason(self, need: ProgramNeed, now: datetime) -> str | None:
        if need.state is State.OPEN:
            return PLANNING
        if need.state is State.MISSED:
            return (
                f"the last start to be ready by {self.rules.iso(need.ready_by)} was "
                f"{self.rules.iso(need.latest_start)}; started now it would be ready at "
                f"{self.rules.iso(now + need.program.duration)}{self.rules.way_out(need, now)}"
            )
        if need.is_live and need.misses_ready_by:
            return f"ready at {self.rules.iso(need.end)}, after {self.rules.iso(need.ready_by)}"
        return None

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

    def placement(self, house: list[ProgramNeed], now: datetime) -> Placement | None:
        return self._planner and self._planner.placement(house, now)

    # -- its start is set, or it runs --------------------------------------------------------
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
            need = self.find(target, now)
            self.catalog.definition(need.device)  # may have been removed since
            changes = {}
            if by_flexd is not None and need != by_flexd:
                raise Conflict(f"{need.id} has changed meanwhile")
            if need.state is State.QUEUED:
                need, changes = self._put_in(need, now)
            if need.state not in (State.OPEN, State.SET, State.MISSED):
                raise Conflict(f"{need.id} is {need.state}; its start cannot be set")
            newest = self.current_or_last(need.device, now)
            if newest.id != need.id and newest.is_live and not changes:
                raise Conflict(f"{need.id} has ended; {newest.id} is the one to set")
            if start == "suggested":
                at = (shown := self.start_and_reason(need, now)).start
                if at is None:
                    raise Conflict(f"{need.id} has no suggested start: {shown.reason}")
            elif start == "now":
                at = now
            else:  # the minute that has just begun is meant, not the same one tomorrow
                at = parse_when(start, now - JUST_NOW, self.rules.tz)
            if at < now - JUST_NOW:
                raise Invalid(
                    f"{self.rules.iso(at)} has passed; report the machine as running instead"
                )
            if at > now + MAX_AHEAD:
                raise Invalid("start is more than 7 days ahead")
            self._makes_room(need, changes, now)
            changes |= {"state": State.SET, "chosen_start": at, "ended_at": None}
            followed = by_flexd and by_flexd.followed_at
            changes |= {"execution_unknown": False, "followed_at": followed}
            # it was told the program with the time
            changes |= self._named(need, program or (need.options and need.program.id))
            return self.registry.update_program_need(need.id, now, **changes)

    def take_times(self, now: datetime) -> None:
        """The times of those who do what flexd says, at the step their machine can be set
        to. Not for a load whose turn has come meanwhile: nobody stands beside it."""
        asked: set[str] = set()
        while True:  # one by one: the next one keeps clear of the one before
            house = self.registry.program_needs(now)
            wanted = [n for n in house if n.state is State.OPEN and n.take]
            wanted = [n for n in wanted if not n.has_waited and n.id not in asked]
            if not wanted:
                return
            need = wanted[0]
            asked.add(need.id)
            shown = self.start_times(house, now).get(need.id) or Shown(None)
            if shown.start is None:
                continue
            told = shown.to_set or {"how": None, "start_at": shown.start, "minutes": 0}
            at = told["start_at"]
            if told["how"] == "none":
                is_there = self.rules.is_anybody_there(at)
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

    def loaded(self, target: str, *, now: datetime) -> ProgramNeed:
        """A load that waited is in the machine, and its time will be taken."""
        with self._changing(now):
            need, changes, apart = self.find(target, now), {}, None
            if need.state is State.DONE and need.has_waited:
                apart, need = self._was_another(need)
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
                changes = (
                    again
                    | changes
                    | {"apart": apart, "reserved": self.catalog.definitions}
                )
            need = self.registry.update_program_need(need.id, now, **changes)
        self.take_times(now)  # there may be one already
        return self.find(need.id, now)

    def _was_another(self, need: ProgramNeed) -> tuple[ProgramNeed, ProgramNeed]:
        """The machine ran when it was this load's turn, and nobody had said that it was in.
        It goes in only now, so somebody has washed something else. (That run as a need of
        its own, this one as it waited before); nothing is written yet."""
        defn = self.catalog.definition(need.device)
        run = self._new(
            defn,
            need.program,
            need.source,
            need.actual_start or need.ended_at,
            ready_by=need.ready_by,
            **{k: getattr(need, k) for k in RUN_FIELDS} | {"taken_out": True},
        )
        fresh = {k: ProgramNeed.model_fields[k].get_default() for k in RUN_FIELDS}
        named = self.catalog.metered_programs(defn).get(need.announced_as)
        if named:  # the meter has taken it for another program, too
            named = self.catalog.program(defn, named.id)
            fresh |= {"program": named, "chosen": True}
        return run, need.model_copy(update=fresh | {"state": State.QUEUED})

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
                raise Invalid(f"started_at {self.rules.iso(at)} is too long ago")
            need = self._find_or_none(target, now)
            if which == "this" and need is not None:
                self._check_this(need, now)
            if which == "new" and need is not None:
                target, need = need.device, None
            if need and need.has_just_turned and target in self.catalog.definitions:
                # the run before it may take longer than its program
                last = self._last_run(need.device, now)
                if last and self._is_repeated(last, now, started_at):
                    need = last
            if need is not None and need.state is State.QUEUED:
                if target in self.catalog.definitions:
                    need = None  # a run that nobody has announced
                else:
                    self._check_start(need, at, program, now)
                    need, changes = self._put_in(need, now)
            if need is not None:
                self.catalog.definition(need.device)  # may have been removed since
                # by its id it is this very run, however long its time has been up
                is_this = target == need.id and started_at is None
                still = is_this and need.ended_by_clock and not need.execution_unknown
                # one machine, one run: a report on an old need is about the current one
                newest = self.current_or_last(need.device, now)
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
                        need = self.registry.update_program_need(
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
                    return self.registry.update_program_need(
                        need.id, now, **again, **self._named(need, program)
                    )
                # what was suggested when it started, and not what has been since
                then = need.model_copy(update={"state": State.OPEN})
                # whoever started it has acted on what was shown a moment before
                before, programs = at - JUST_NOW, self.registry.suggested_programs
                then = suggested(then, programs(at) | programs(before), before)
                need = need.model_copy(update={"program": then.program})
                over = need.state is State.DONE and not need.execution_unknown
                if over or need.state is State.CANCELLED:
                    target, need = need.device, None  # it has been started again
                elif not changes:
                    self._check_start(need, at, program, now)
            if need is None:
                defn = self.catalog.definition(target)
                wanted = program or self.catalog.next_program(defn)
                chosen, _ = self.catalog.pick(defn, wanted)
                try:
                    _, finish = self.rules.deadline_for(defn, None, None, now)
                except Invalid:  # nobody said by when
                    finish = at + chosen.duration
                run = {"state": State.RUNNING, "chosen_start": at, "actual_start": at}
                run["chosen"] = program is not None
                need = self._new(defn, chosen, source, now, ready_by=finish, **run)
                return self.registry.add_program_need(
                    need, now, self.catalog.definitions
                )
            # what it takes over is not in the other machine any more
            first = need.after and self._find_or_none(need.after, now)
            self._makes_room(need, changes, now)
            begun = first and first.is_fixed and first.start <= now
            if begun or first and first.state is State.DONE:
                others = changes.get("others", {})
                changes["others"] = others | {first.id: self._emptied(first, now)}
            changes |= {"state": State.RUNNING, "actual_start": at, "ended_at": None}
            changes |= {"execution_unknown": False} | self._named(need, program)
            return self.registry.update_program_need(need.id, now, **changes)

    def _check_this(self, need: ProgramNeed, now: datetime) -> None:
        """An old card or message must not start what has taken its place."""
        newest = self.current_or_last(need.device, now)
        other = newest.id != need.id and newest.is_live and not newest.has_just_turned
        if other or need.reported_done or need.state is State.CANCELLED:
            raise Conflict(f"{need.id} is over, or another load is in the machine")

    def _check_start(
        self, need: ProgramNeed, at: datetime, program: str | None, now: datetime
    ) -> None:
        """A run that was over before it was announced, or that began before the one in the
        machine, is another one."""
        last = in_machine(self.registry.program_needs(now), need.device)
        before = last and last.id != need.id and last.is_live and last.actual_start
        over = at + self._named(need, program)["program"].duration
        if over < need.announced_at or before and at < before:
            raise Invalid(
                f"started_at {self.rules.iso(at)} belongs to an earlier run than {need.id}"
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

    def _named(self, need: ProgramNeed, name: str | None) -> dict:
        """The program for a decision of the household: the one it names, as it was offered
        when it was, else the one it was shown."""
        offered = {p.id: p for p in (*need.options, need.program)}
        program = offered.get(name or need.program.id)
        if program is None:
            program = self.catalog.program(self.catalog.definition(need.device), name)
        chosen = need.chosen or bool(name)
        said = {"program": program, "options": [], "chosen": chosen}
        if name:  # what the meter made of it counts no more
            said |= {"seen": None, "maybe": {}, "announced_as": None}
        return said

    # -- what a power meter says about a run (flexd.meters) ----------------------------------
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
        known = self.current_or_last(device_id, now)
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
            need = self.find(need_id, now)
            if need.state is not State.RUNNING:
                return None
            if not begun and since <= need.actual_start:
                return None  # it ran before anybody looked, and nobody knows how long
            defn = self.catalog.definition(need.device)
            offset = _bins_before(need, since)
            # once: somebody may name one meanwhile
            groups = self.catalog.learned.of(defn.id)
            known = self.catalog.programs_of(defn, groups, as_metered=True)
            planned = self.catalog.programs_of(defn, groups)
            first = {need.program.id: 0, defn.default_program: 1}
            programs = sorted(known.values(), key=lambda p: first.get(p.id, 2))
            found = recognise(course, offset, programs, blur_wh=blur_wh)
            shown = found and [planned[p.id] for p in found]
            change = self._recognised(need, shown, self.catalog.program(defn, None))
            if need.chosen:
                named = known.get(need.program.id, need.program)
                if is_like(course, offset, named, blur_wh=blur_wh, doubt=1.5):
                    return self._surely_over(need, [named])
                change["seen"] = change["seen"] or "unknown"
                change |= {"announced_as": need.program.id, "chosen": False}
                change.setdefault("program", self.catalog.program(defn, None))
            if program := change.get("program"):
                if need.actual_start + program.duration <= now + BIN:
                    # it has taken longer, and no moment may see it as over
                    then = need.model_copy(update={"program": program})
                    change["program"] = self._with_more_time(then, since, course, now)
            if any(getattr(need, name) != value for name, value in change.items()):
                self.registry.update_program_need(need_id, now, **change)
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
            need = self.find(need_id, now)
            due = need.state is State.RUNNING and need.end <= now + BIN
            newest = self.current_or_last(need.device, now)
            other = newest.id != need_id and not newest.has_just_turned
            if other or not (due or need.ended_by_clock):
                return
            program = self._with_more_time(need, since, course, now)
            if program is not need.program:
                changed = {"state": State.RUNNING, "ended_at": None}
                changed["program"] = program
                self.registry.update_program_need(need_id, now, **changed)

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
            need = self.find(need_id, now)
            newest = self.current_or_last(need.device, now)
            return not need.is_live and newest.id != need_id and newest.is_live
        return False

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
        need, seen = self.find(need_id, now), SeenRun.of(run)
        known = self.catalog.metered_programs(self.catalog.definition(need.device))
        if need.chosen and need.program.id in known:
            known = {need.program.id: known[need.program.id]}
        longer = [
            p
            for p in known.values()
            if p.duration > resumed - run.start and is_like(course, 0, p)
        ]
        return not longer and any(seen.is_whole(p) for p in known.values())

    def seen_to_end(
        self, device_id: str, need_id: str | None, run: Run, *, now: datetime
    ) -> None:
        """`need_id`: the need this run was reported for. None: it belongs to none that
        flexd knows, and must not end another."""
        defn, program = self.catalog.definition(device_id), None
        if need_id is not None and run.end_seen:  # else its time decides
            need = self._end_run(need_id, run.end, now)
            if need.state is State.CANCELLED:
                return  # it was stopped on the way
            program = self._learned_as(need, run)
        self.catalog.learned.add(defn.id, run, program)

    def _end_run(self, need_id: str, at: datetime, now: datetime) -> ProgramNeed:
        """What somebody has said about it stays. Answers what it was until now."""
        with self._changing(now):  # nobody can report anything in between
            need = self.find(need_id, now)
            if need.is_live or need.ended_by_clock:
                self.registry.update_program_need(
                    need_id,
                    now,
                    state=State.DONE,
                    ended_at=at,
                    reported_done=True,
                    execution_unknown=False,
                )
            return need

    def _learned_as(self, need: ProgramNeed, run: Run) -> str | None:
        """The program of a run, if somebody named it or the user has described only one,
        and if it can have been that one: neither stopped on the way nor more like
        another. The usual one that was merely assumed is no answer."""
        defn, name = self.catalog.definition(need.device), need.program.id
        only = [p.id for p in defn.programs] == [name] and need.seen != "unknown"
        known = self.catalog.metered_programs(defn)
        if not (need.chosen or only) or name not in known or not run.whole:
            return None
        return name if SeenRun.of(run).is_rightly(name, known) else None

    # -- it is over --------------------------------------------------------------------------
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
            return self.registry.update_program_need(need.id, now, **changes)

    def cancel(self, target: str, *, now: datetime) -> ProgramNeed:
        with self._changing(now):
            need = self.find(target, now)
            if need.state is State.CANCELLED:
                return need
            if need.state is State.DONE and not need.ended_by_clock:
                raise Conflict(f"{need.id} is {need.state}")
            over = {
                "state": State.CANCELLED,
                "ended_at": now,
                "execution_unknown": False,
            }
            return self.registry.update_program_need(
                need.id, now, **over, **self._named(need, None)
            )

    def _is_done(self, need: ProgramNeed, at: datetime) -> dict:
        over = {"state": State.DONE, "ended_at": at, "reported_done": True}
        return over | {"execution_unknown": False} | self._named(need, None)

    def taken_out(self, target: str, *, now: datetime) -> ProgramNeed:
        """Somebody has emptied the machine, and so it was done."""
        with self._changing(now):
            need = self._ran(target, now)
            changes = self._emptied(need, now)
            return self.registry.update_program_need(need.id, now, **changes)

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
            journal.note(self.registry.take_back, last.id, last, last)

    def full(self, now: datetime, house: list[ProgramNeed] | None = None) -> dict:
        """device -> the need whose load is still in it, for machines whose load does not
        keep. Another load in the machine says that it is out."""
        house = house or self.registry.program_needs(now)
        found = {}
        for defn in self.catalog.definitions.values():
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

    def remind(self, target: str, *, in_min: float, now: datetime) -> ProgramNeed:
        """Say once more, so many minutes from now, that the machine is full."""
        with self._changing(now):
            need = self._ran(target, now)
            at = now + timedelta(minutes=in_min)
            return self.registry.update_program_need(need.id, now, remind_at=at)

    # -- exceptions, and undo ----------------------------------------------------------------
    def set_exception(
        self, kind: str, *, until: str | None, since: str | None, now: datetime
    ) -> dict:
        """`until` None: it is over. What waits gets new times; what somebody has decided on
        stays."""
        with self._changing(now):
            span = None
            if until is not None:
                begins = parse_when(since, now, self.rules.tz) if since else now
                span = begins, self.rules.until(until, begins)
            self._except(kind, span, now)
        return self.rules.exceptions(now)

    def _except(self, kind: str, span: tuple | None, now: datetime) -> None:
        before = self._exceptions.set(kind, span, now)
        journal.note(self._put_back_exception, kind, before, span)
        self._date_anew(now)

    def _date_anew(self, now: datetime, only: Container[str] | None = None) -> None:
        """What waits, by the exceptions of now."""
        house = {n.id: n for n in self.registry.program_needs(now)}
        changes = {}
        for need in house.values():
            waits = need.state in (State.OPEN, State.QUEUED)
            if waits and (only is None or need.id in only):
                dated = self.rules.at_its_turn(need, house.get(need.after), now)
                changes[need.id] = {k: getattr(dated, k) for k in DATED}
        if changes:
            one, its = changes.popitem()
            with journal.follows():
                self.registry.update_program_need(one, now, others=changes, **its)

    def _put_back_exception(self, changes: journal.Changes, now: datetime) -> None:
        for kind, (before, after) in changes.items():
            if self._exceptions.at(now).get(kind) != after:
                raise Conflict("somebody has changed it since")
            self._except(kind, before, now)

    def take_back(self, noted: dict[journal.PutBack, journal.Changes], now) -> None:
        with self._changing(now):
            for put_back, changes in noted.items():
                for before, _ in changes.values():
                    if isinstance(before, ProgramNeed) and not self.catalog.knows(
                        before.device
                    ):
                        raise Conflict(f"{before.device} is not there any more")
                put_back(changes, now)
            # there may be another exception since
            self._date_anew(now, {key for changes in noted.values() for key in changes})
