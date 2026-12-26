"""Programs flexd has seen on a power meter, per device, in learned.json.

Runs that are the same program are kept together: by the program somebody named, else by
length and energy. The typical one of a group is a run that has happened, the one with
the middle energy; an average of several would smear the heating peaks.
"""

import logging
import math
import re
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import cached_property
from itertools import takewhile
from pathlib import Path

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)

from flexd import journal
from flexd.errors import Conflict, Invalid, Unknown
from flexd.metering import BIN, BIN_H, STANDBY_W, Run, apart_wh, may_be_apart_wh
from flexd.models import ID_PATTERN
from flexd.needs import MAX_DURATION_MIN, Program
from flexd.storage import read_json, write_json

log = logging.getLogger(__name__)

RUNS = 5  # kept per group
# (times as long), (times as much energy) as a program. With little or much in the drum, and
# often against an estimate; one that was stopped is shorter:
SAID = (0.8, 1.35), (0.5, 2.0)
# without a word from anybody:
WHOLE = (0.9, 1.2), (0.6, 1.7)
NOISE_WH = 10.0  # less does not tell two programs apart
NEARLY_MIN = 10.0
MADE_UP = r"\d+min-\d+wh(--\d+)?"  # a name that flexd gave, see Learned._new_id
GROUPS = 20  # per device; the one not seen for longest makes room


def _apart(seen: list[float], offset: int, program: Program) -> float:
    course = program.on_grid(BIN)
    if program.profile_w is None:  # nobody said when it draws, only how much
        return max(0.0, (sum(seen) - sum(course)) * BIN_H)
    return apart_wh(seen, course[offset : offset + len(seen)])


def is_like(
    seen: list[float],
    offset: int,
    program: Program,
    *,
    blur_wh: float = 0.0,
    doubt: float = 1.0,
) -> bool:
    """Can a run that has drawn `seen` (mean watts per BIN), beginning `offset` BINs after
    its start, be this program? `blur_wh`: what the meter cannot tell. `doubt`: how much
    further than usual they may be apart. A typical program is only an estimate, so it
    may be apart twice as far."""
    most = may_be_apart_wh(sum(program.on_grid(BIN)) * BIN_H)
    most *= doubt * (2 if program.is_estimate else 1)
    return _apart(seen, offset, program) <= most + blur_wh


def recognise(
    seen: list[float], offset: int, programs: list[Program], *, blur_wh: float = 0.0
) -> list[Program] | None:
    """Which of the programs it can be, the most likely one first, [] for none of them.
    None when nothing can be said, because all of them are estimates: one can be ruled
    out, but none is the nearest. `programs`: the one to take first when several are
    equally near."""
    if programs and all(p.is_estimate for p in programs):
        return None
    near = []
    for program in programs:
        longest = max(1.1 * program.duration, program.duration + 2 * BIN)
        if (offset + len(seen)) * BIN > longest:
            continue
        if is_like(seen, offset, program, blur_wh=blur_wh):
            estimate = program.is_estimate
            far = 0 if estimate else _apart(seen, offset, program) // NOISE_WH
            near.append((estimate, far, program))
    return [program for *_, program in sorted(near, key=lambda n: n[:2])]


def choose(found: list[Program], now_as: str) -> Program:
    """The one to go on with. Another one that ends at about the same time is worth no new
    plan, unless the one before is only an estimate."""
    likely = found[0]
    same = next((p for p in found if p.id == now_as), likely)
    close = abs(same.duration - likely.duration) <= 3 * BIN
    return same if close and (likely.is_estimate or not same.is_estimate) else likely


class SeenRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ended_at: AwareDatetime
    minutes: float = Field(gt=0)
    profile_w: list[float]  # mean power per metering.BIN

    @property
    def energy_wh(self) -> float:
        return sum(self.profile_w) * BIN_H

    def is_like(self, other: "SeenRun") -> bool:
        """The same program, with other laundry and colder water: about as long, as much
        energy, and at no moment far apart in what they have drawn until then."""
        longer = max(self.minutes, other.minutes)
        more = max(self.energy_wh, other.energy_wh)
        apart = apart_wh(self.profile_w, other.profile_w)
        return (
            abs(self.minutes - other.minutes) <= max(10, 0.1 * longer)
            and abs(self.energy_wh - other.energy_wh) <= max(50, 0.15 * more)
            and apart <= may_be_apart_wh(more)
        )

    @classmethod
    def of(cls, run: Run) -> "SeenRun":
        minutes = (run.end - run.start) / timedelta(minutes=1)
        return cls(ended_at=run.end, minutes=minutes, profile_w=run.profile_w)

    def _times(self, program: Program) -> tuple[float, float]:
        """How many times as long and as much energy as the program says. An estimate has
        no course to compare."""
        hours = program.duration / timedelta(hours=1)
        return self.minutes / 60 / hours, self.energy_wh / (program.mean_w * hours)

    def _times_heard(self, program: Program) -> tuple[float, float]:
        """The same, for its name and never for whether it is over: a meter may take any
        moment of a quiet end for the end."""
        times, energy = self._times(program)
        course = program.profile_w or [program.mean_w]
        quiet = sum(1 for _ in takewhile(lambda w: w <= STANDBY_W, reversed(course)))
        whole = program.duration / timedelta(minutes=1)
        heard = whole * (1 - quiet / len(course))
        if 0 < quiet < len(course) and heard - NEARLY_MIN <= self.minutes <= whole:
            return 1.0, energy
        return times, energy

    @staticmethod
    def _within(times: tuple[float, float], limits: tuple) -> bool:
        return all(low <= t <= high for t, (low, high) in zip(times, limits))

    def may_be(self, program: Program) -> bool:
        """When somebody has said that it was this one."""
        if program.is_estimate:
            return self._within(self._times_heard(program), SAID)
        apart = apart_wh(self.profile_w, program.on_grid(BIN))
        most = 1.5 * may_be_apart_wh(self.energy_wh)
        return self._within(self._times_heard(program), SAID) and apart <= most

    def far_from(self, program: Program) -> float:
        return sum(
            abs(math.log(max(times, 0.01))) for times in self._times_heard(program)
        )

    def is_rightly(self, name: str, programs: dict[str, Program]) -> bool:
        """It can have been this one and is not nearer to another that it can have been.
        Of two that are about as near the name decides, because somebody has said it."""
        if not self.may_be(programs[name]):
            return False
        nearest = min(self.far_from(p) for p in programs.values() if self.may_be(p))
        return self.far_from(programs[name]) <= nearest + 0.1

    def is_whole(self, program: Program) -> bool:
        """Was that the whole program, from beginning to end?"""
        if program.is_estimate:
            return self._within(self._times(program), WHOLE)
        course = {"profile_w": program.on_grid(BIN)}
        course["minutes"] = program.duration / timedelta(minutes=1)
        return self.model_copy(update=course).is_like(self)

    def as_program(self, name: str) -> Program:
        step = BIN / timedelta(minutes=1)
        return Program(
            id=name, profile_w=self.profile_w, step_min=step, origin="learned"
        )

    @model_validator(mode="after")
    def _can_be_planned(self):
        self.as_program("check")  # also for a file somebody has edited
        return self


class Group(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=ID_PATTERN)  # the program's name once somebody gave one
    # somebody has said which program it is, or, with a name of flexd's, that it is none of
    # those that are described. No field of its own: 0.3.0 could not read the file
    named: bool = False
    runs: list[SeenRun] = Field(min_length=1)

    @property
    def is_nameless(self) -> bool:
        return not self.named or bool(re.fullmatch(MADE_UP, self.id))

    @cached_property
    def typical(self) -> SeenRun:
        by_energy = sorted(self.runs, key=lambda r: r.energy_wh)
        return by_energy[len(by_energy) // 2]

    @cached_property
    def program(self) -> Program:
        return self.typical.as_program(self.id)

    def with_runs(self, runs: list[SeenRun]) -> "Group":
        kept = sorted(self.runs + runs, key=lambda r: r.ended_at)[-RUNS:]
        return Group(id=self.id, named=self.named, runs=kept)


# Names were checked. A device cannot have this id, and 0.2.0 reads it as one without runs.
CHECKED = "_checked"
_FILE = TypeAdapter(dict[str, list[Group]])


class Learned:
    def __init__(self, path: Path | None):
        # runs end in the thread of a reading, names come from REST
        self._lock = threading.RLock()
        self._path = path  # None: only until the next start
        known = path and read_json(path, _FILE.validate_python)
        self._groups: dict[str, list[Group]] = known or {CHECKED: []}

    def check_names(self, is_wrong: Callable[[str, Group], bool]) -> None:
        """Once for a file of 0.2.0, which gave a run the name somebody had announced,
        whatever the machine did: those that cannot be it lose it, and flexd asks."""
        if CHECKED in self._groups:
            return
        for device, groups in self._groups.items():
            for i, group in enumerate(groups):
                if group.named and is_wrong(device, group):
                    name = self._new_id(group.typical, {g.id for g in groups})
                    groups[i] = Group(id=name, runs=group.runs)
        self._groups[CHECKED] = []  # on the disk with the next run

    def of(self, device: str) -> list[Group]:
        return self._groups.get(device, [])

    def add(self, device: str, run: Run, program: str | None) -> None:
        """`program`: the one somebody chose for this run, None when nobody did."""
        with self._lock:
            self._add(device, run, program)

    def _add(self, device: str, run: Run, program: str | None) -> None:
        if not run.whole or run.end - run.start > timedelta(minutes=MAX_DURATION_MIN):
            log.info("%s: a run that was not seen whole is not learned", device)
            return
        seen = SeenRun.of(run)
        groups = list(self.of(device))
        if program is None:
            alike = [g for g in groups if g.typical.is_like(seen)]
            nearest = min(
                alike,
                key=lambda g: abs(g.typical.energy_wh - seen.energy_wh),
                default=None,
            )
        else:
            nearest = next((g for g in groups if g.id == program), None)
        if nearest is None:
            name = program or self._new_id(seen, {g.id for g in groups})
            groups.append(Group(id=name, named=program is not None, runs=[seen]))
        else:
            groups[groups.index(nearest)] = nearest.with_runs([seen])
        groups.sort(key=lambda g: g.runs[-1].ended_at)
        self._write(device, groups[-GROUPS:])

    @staticmethod
    def _new_id(seen: SeenRun, taken: set[str]) -> str:
        """Says what it is: 135min-1300wh."""
        name = f"{round(seen.minutes / 5) * 5}min-{round(seen.energy_wh, -2):.0f}wh"
        n = 2
        while name in taken:
            name, n = f"{name.split('--')[0]}--{n}", n + 1
        return name

    def name(self, device: str, learned: str, program: str) -> None:
        """These runs were this program. Joins what is known of it already."""
        if not re.fullmatch(ID_PATTERN, program):
            raise Invalid(
                f"a program's name is lower case letters, digits and hyphens, not {program!r}"
            )
        with self._lock:
            group = self._find(device, learned)
            others = [g for g in self.of(device) if g is not group]
            same = next((g for g in others if g.id == program), None)
            if same is not None:
                others[others.index(same)] = same.with_runs(group.runs)
            else:
                others.append(Group(id=program, named=True, runs=group.runs))
            self._write_as_said(device, others)

    def take_back(self, changes: journal.Changes, now: datetime) -> None:
        """As it was, unless there is something new."""
        with self._lock:
            for device, (before, after) in changes.items():
                if self.of(device) != after:
                    raise Conflict("the machine has run since, so the name stays")
                self._write(device, before)

    def forget(self, device: str, learned: str | None = None) -> None:
        """One group, or everything about a device that was removed."""
        with self._lock:
            left = []
            if learned is not None:
                gone = self._find(device, learned)
                left = [g for g in self.of(device) if g is not gone]
            if device in self._groups:
                self._write_as_said(device, left)

    def _find(self, device: str, learned: str) -> Group:
        for group in self.of(device):
            if group.id == learned:
                return group
        known = ", ".join(g.id for g in self.of(device)) or "nothing yet"
        raise Unknown(f"{device} has learned no {learned!r}; it has: {known}")

    def _write_as_said(self, device: str, groups: list[Group]) -> None:
        before = self.of(device)
        self._write(device, groups)
        journal.note(self.take_back, device, before, groups)

    def _write(self, device: str, groups: list[Group]) -> None:
        after = {k: v for k, v in self._groups.items() if k != device}
        if groups:
            after[device] = groups
        if self._path is not None:
            write_json(self._path, _FILE.dump_python(after, mode="json"), backup=True)
        self._groups = after  # not before it is on the disk
