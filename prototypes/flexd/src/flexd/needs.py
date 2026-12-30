"""Program needs: a machine that has to run once, in one piece, and be ready by an hour.

The registry holds two kinds of need. A Demand asks for energy (car, pool pump); a
ProgramNeed asks for one run of a fixed program (dishwasher, dryer). This module is the
second kind and its life: pure data and clock arithmetic, no I/O.

flexd controls no machine. The household starts it and says so; what nobody reported,
flexd does not claim to know.
"""

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from flexd.localtime import earliest_start, latest_start, quiet_blocks
from flexd.models import ID_PATTERN, MAX_ENERGY_WH, MAX_POWER_W, on_grid

MAX_DURATION_MIN = 24 * 60
TRANSFER_MIN = 15.0  # from one machine into the next, when nobody says how long
# "now" reaches flexd a little late
JUST_NOW = timedelta(minutes=1)
LATE_AT_MOST = timedelta(days=1)  # then nobody waits for it, and it is in no plan
PLANNING = "planning"  # the reason while the next plan is awaited


class Program(BaseModel):
    """One program of a machine. Its duration is required: without it nobody can say when
    to start. Where runs differ in length, it is the longest one."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default="default", pattern=ID_PATTERN)
    # either the course of power, mean watts per `step_min` ...
    profile_w: list[float] | None = Field(default=None, min_length=1, max_length=1440)
    step_min: float | None = Field(default=None, gt=0, le=MAX_DURATION_MIN)
    # ... or energy and duration, and the peak if it is known
    energy_wh: float | None = Field(default=None, gt=0, le=MAX_ENERGY_WH)
    duration_min: float | None = Field(default=None, gt=0, le=MAX_DURATION_MIN)
    peak_w: float | None = Field(default=None, gt=0, le=MAX_POWER_W)
    # "unknown": nobody has seen it yet, and its duration is only how far to plan ahead
    origin: Literal["manual", "learned", "typical", "unknown"] = "manual"

    @model_validator(mode="after")
    def _one_form(self):
        by_profile = [self.profile_w, self.step_min]
        by_energy = [self.energy_wh, self.duration_min]
        if None in by_profile and None in by_energy:
            raise ValueError(
                f"program {self.id}: give profile_w and step_min, or energy_wh and "
                "duration_min; a program needs a duration"
            )
        if any(v is not None for v in by_profile) and any(
            v is not None for v in (*by_energy, self.peak_w)
        ):
            raise ValueError(
                f"program {self.id}: a profile already says energy, duration and peak"
            )
        if self.duration > timedelta(minutes=MAX_DURATION_MIN):
            raise ValueError(f"program {self.id} is longer than 24 h")
        powers = self.profile_w
        if powers and not (all(0 <= w <= MAX_POWER_W for w in powers) and any(powers)):
            raise ValueError(
                f"program {self.id}: powers must be 0 to {MAX_POWER_W:.0f} W, not all 0"
            )
        if self.peak_w is not None and self.peak_w < self.mean_w:
            raise ValueError(f"program {self.id}: peak_w is below the mean power")
        return self

    @property
    def duration(self) -> timedelta:
        if self.profile_w is not None:
            return timedelta(minutes=(self.step_min or 0) * len(self.profile_w))
        return timedelta(minutes=self.duration_min or 0)

    @property
    def mean_w(self) -> float:
        if self.profile_w is not None:
            return sum(self.profile_w) / len(self.profile_w)
        return self.energy_wh / (self.duration_min / 60)

    def on_grid(self, step: timedelta, offset: timedelta = timedelta(0)) -> list[float]:
        """Mean watts per grid step when the program begins `offset` after the start of the
        first one."""
        powers = self.profile_w or [self.mean_w]
        return on_grid(powers, self.duration / len(powers), step, offset)

    def draws(
        self, start: datetime, origin: datetime, step: timedelta
    ) -> dict[int, float]:
        """Mean watts by step, counted from `origin`, when it begins at `start`."""
        first, offset = divmod(start - origin, step)
        return dict(enumerate(self.on_grid(step, offset), start=first))

    @property
    def is_estimate(self) -> bool:
        """No profile of this very machine: cost and power are approximate."""
        return self.profile_w is None or self.origin in ("typical", "unknown")


class State(StrEnum):
    QUEUED = (
        "queued"  # another load is in the machine, or its washing is not washed yet
    )
    OPEN = "open"  # waits for a choice
    SET = "set"  # the household has taken a time; reserved
    RUNNING = "running"  # an actual start was reported
    DONE = "done"
    CANCELLED = "cancelled"
    MISSED = "missed"  # nobody took a time while there was one


LIVE = (State.OPEN, State.SET, State.RUNNING)
ANY = "any"  # instead of the name of a program: flexd chooses


class ProgramNeed(BaseModel):
    """One run of one device. Times are instants: clock rules were resolved when it was
    announced, and the program is a copy, so a later change of either moves nothing."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=ID_PATTERN)
    device: str = Field(pattern=ID_PATTERN)
    source: str = Field(pattern=ID_PATTERN)
    load: str | None = Field(default=None, max_length=60)  # "sports kit"
    has_waited: bool = False  # in the queue: nobody may be there when its turn comes
    # Somebody has said that this load is in this machine. Never concluded from anything else:
    # "start it now" hangs on it, and a machine may start with nobody there.
    is_in: bool = False
    urgent: bool = False  # once: no hour is cheap enough to wait for
    # somebody has said then that they do what flexd says: the first time it finds is taken
    followed_at: AwareDatetime | None = None
    turn: int = 0  # in the queue of its device the lowest comes first, then the oldest
    program: Program
    chosen: bool = False  # somebody named the program, it is not just the usual one
    # the programs that will do, until the household has decided. While the need is open,
    # `program` is the one of the schedule in force, see suggested()
    options: list[Program] = []
    ready_by: AwareDatetime
    not_before: AwareDatetime | None = None
    wished: AwareDatetime | None = None  # the `ready_by` that somebody has said
    # No program can meet the `ready_by` of the house's rule any more: the load runs as soon
    # as it can, and this is the bound for that
    late_until: AwareDatetime | None = None
    # which of the two somebody has said; the others are from the rules
    said: list[Literal["ready_by", "not_before"]] = []
    # the need this one has to wait for, and the minutes to move the load over
    after: str | None = Field(default=None, pattern=ID_PATTERN)
    transfer_min: float = Field(default=TRANSFER_MIN, ge=0, le=MAX_DURATION_MIN)
    # dated windows in which it must not run
    quiet: list[tuple[AwareDatetime, AwareDatetime]] = []
    # and in which it must not end, because nobody would take the load out
    unattended: list[tuple[AwareDatetime, AwareDatetime]] = []
    state: State = State.OPEN
    chosen_start: AwareDatetime | None = None
    actual_start: AwareDatetime | None = None
    announced_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    # somebody has said that it is done; else its time was up
    reported_done: bool = False
    taken_out: bool = False  # somebody has emptied the machine
    remind_at: AwareDatetime | None = None  # when to say once more that it is full
    # a `set` run whose time has come without a report
    execution_unknown: bool = False
    # What a power meter says about the program of a run (flexd.learned.recognise); None
    # when it says nothing.
    seen: Literal["known", "unknown"] | None = None
    maybe: dict[str, float] = {}  # what it can still be instead, and how many minutes
    announced_as: str | None = None  # somebody named this one, and it was another
    revision: int = Field(default=0, ge=0)
    # What follows from the need in `after`, see linked(); never stored. Its end plus the
    # transfer, once that is known:
    opens: AwareDatetime | None = Field(default=None, exclude=True)
    # the device it waits for, until somebody has said that it is done
    waits_for: str | None = Field(default=None, exclude=True)
    blocked: str | None = Field(default=None, exclude=True)  # why it can never start
    # another load waits for the machine: no hour is cheap enough to wait for
    is_awaited: bool = Field(default=False, exclude=True)
    # when the next one in the chain needs it done; a wish, not a limit
    due: AwareDatetime | None = Field(default=None, exclude=True)

    @field_validator(
        "ready_by",
        "not_before",
        "chosen_start",
        "actual_start",
        "announced_at",
        "ended_at",
        "remind_at",
        "wished",
        "late_until",
        "followed_at",
    )
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        return None if v is None else v.astimezone(UTC)

    @model_validator(mode="after")
    def _whole(self):
        """What the clock arithmetic below relies on, also for a file somebody edited."""
        missing = (
            (self.state is State.SET and self.chosen_start is None)
            or (self.state is State.RUNNING and self.actual_start is None)
            or (self.is_over and self.ended_at is None)
        )
        if missing:
            raise ValueError(f"need {self.id} is {self.state} without its time")
        return self

    @property
    def take(self) -> bool:
        return self.followed_at is not None

    @property
    def is_live(self) -> bool:
        return self.state in LIVE

    @property
    def is_over(self) -> bool:
        return not self.is_live and self.state is not State.QUEUED

    @property
    def has_just_turned(self) -> bool:
        """It is the next one, and nobody has said that it is in the machine."""
        return self.has_waited and self.state is State.OPEN

    @property
    def is_fixed(self) -> bool:
        """The household has decided: no plan moves it."""
        return self.is_live and self.state is not State.OPEN

    def on(self, program: Program) -> "ProgramNeed":
        """With this program and no other choice."""
        return self.model_copy(update={"program": program, "options": []})

    @property
    def variants(self) -> list["ProgramNeed"]:
        """One for each program it may run with."""
        return [self.on(p) for p in self.options] or [self]

    def still_fitting(self, now: datetime) -> list["ProgramNeed"]:
        """The variants whose last moment, which lasts a minute, is not over."""
        found = [(v, v.latest_start) for v in self.variants]
        return [v for v, latest in found if latest and latest + JUST_NOW >= now]

    @property
    def planned(self) -> tuple:
        """What a plan depends on; equal tuples can be planned alike."""
        return (
            self.id,
            self.state,
            self.start,
            self.bound,
            self.earliest,
            self.after,
            self.transfer,
            self.blocked,
            tuple(self.quiet),
            tuple(self.unattended),
            self.is_awaited,
            *(v.program.model_dump_json() for v in self.variants),
        )

    @property
    def transfer(self) -> timedelta:
        return timedelta(minutes=self.transfer_min)

    @property
    def earliest(self) -> datetime | None:
        return max(filter(None, (self.not_before, self.opens)), default=None)

    @property
    def latest_start(self) -> datetime | None:
        """The last moment to be ready in time, an upper bound and no reservation: with
        the program that can wait longest, when there is a choice. None when quiet
        windows, `not_before` and the need before it leave no moment at all."""
        found = (v.latest_with_program for v in self.variants)
        return max(filter(None, found), default=None)

    @property
    def latest_with_program(self) -> datetime | None:
        """latest_start with `program` and no other."""
        latest = self._latest_until(self.bound)
        if self.earliest is not None and latest < self.earliest:
            return None
        return latest

    @property
    def latest_useful(self) -> datetime:
        """The last start that also leaves the next one in the chain its time."""
        if self.options:
            return max(v.latest_useful for v in self.variants)
        ready = min(self.bound, self.due or self.bound)
        return self._latest_until(ready)

    def _latest_until(self, ready: datetime) -> datetime:
        length = self.program.duration
        return latest_start(ready, length, self.quiet, self.unattended)

    def earliest_from(self, opens: datetime) -> datetime:
        """The first moment at or after `opens` at which `program` may start."""
        opens = max(opens, self.earliest or opens)
        length = self.program.duration
        return earliest_start(opens, length, self.quiet, self.unattended)

    def may_start(self, at: datetime) -> bool:
        """Would a run of `program` from `at` on be in time and outside every quiet
        window?"""
        earliest, latest = self.earliest or at, self.latest_with_program
        return (
            self.blocked is None
            and latest is not None
            and earliest <= at <= latest
            and self.earliest_from(at) == at
        )

    def may_start_until(self, now: datetime) -> datetime | None:
        """Until when it may start without a break; None when it may not start now."""
        if not self.may_start(now):
            return None
        length = self.program.duration
        windows = (*self.quiet, *self.unattended)
        ends = [a - length for a, _ in windows if a >= now + length]
        return min([self.latest_with_program, *ends])

    @property
    def start(self) -> datetime | None:
        return self.actual_start or self.chosen_start

    @property
    def end(self) -> datetime | None:
        return None if self.start is None else self.start + self.program.duration

    @property
    def latest_end(self) -> datetime | None:
        """When it is ready with the longest program it can still be: nothing that waits for
        it may count on less."""
        lasts = [self.program.duration, *self.still_possible.values()]
        return None if self.start is None else self.start + max(lasts)

    @property
    def still_possible(self) -> dict[str, timedelta]:
        """Other programs than `program`; none once the run is over."""
        found = self.maybe if self.state is State.RUNNING else {}
        return {name: timedelta(minutes=m) for name, m in found.items()}

    @property
    def ended_by_clock(self) -> bool:
        return self.state is State.DONE and not self.reported_done

    @property
    def misses_ready_by(self) -> bool:
        if self.state is State.OPEN:
            return self.late_until is not None
        return self.end is not None and self.latest_end > self.ready_by + JUST_NOW

    @property
    def bound(self) -> datetime:
        return self.late_until or self.ready_by

    @property
    def last_call(self) -> datetime | None:
        """latest_start for people. For one that is late there is none: at once."""
        return None if self.late_until else self.latest_start


def settle(need: ProgramNeed, now: datetime) -> ProgramNeed:
    """The need as it stands at `now`: what time alone has changed. flexd's own clock
    decides, with or without a planning cycle or an EMHASS."""
    if need.state is State.OPEN:
        latest, over = need.latest_start, {"state": State.MISSED, "late_until": None}
        if need.late_until and not need.has_waited:
            given_up = need.ready_by + LATE_AT_MOST
            if given_up <= now:
                return need.model_copy(update=over | {"ended_at": given_up})
        # the last moment lasts a minute: nobody hears of it before it has begun
        if latest is None or latest + JUST_NOW < now:
            ended = max(latest or need.announced_at, need.announced_at)
            # the one that could wait longest was the last one to be suggested
            last = [v.program for v in need.variants if v.latest_with_program == latest]
            return need.model_copy(
                update=over | {"ended_at": ended, "program": last[0]}
            )
    elif need.state is State.SET and need.chosen_start + JUST_NOW < now:
        unknown = need.model_copy(update={"execution_unknown": True})
        if now < need.end:
            return unknown
        # the machine kept the timer, or it did not: the place is free again either way
        return unknown.model_copy(update={"state": State.DONE, "ended_at": need.end})
    elif need.state is State.RUNNING and need.end <= now:
        # the duration is the longest the program takes
        return need.model_copy(update={"state": State.DONE, "ended_at": need.end})
    return need


def queue_of(needs: list[ProgramNeed]) -> list[ProgramNeed]:
    """Those that wait for their machine, the next one first."""
    waiting = [n for n in needs if n.state is State.QUEUED]
    return sorted(waiting, key=lambda n: (n.turn, n.revision))


def in_machine(needs: list[ProgramNeed], device: str) -> ProgramNeed | None:
    """The load that is in it, or was the last one; none that waits for its turn."""
    own = [n for n in needs if n.device == device and n.state is not State.QUEUED]
    when = lambda n: (n.is_live, n.announced_at, n.revision)  # noqa: E731
    return max(own, key=when, default=None)


def follower_of(needs: list[ProgramNeed], need_id: str) -> ProgramNeed | None:
    """What takes this load over."""
    return next((n for n in needs if n.after == need_id and not n.is_over), None)


def is_taken(last: ProgramNeed | None) -> bool:
    """A load that nobody has started in time is still in there."""
    return last is not None and (last.is_live or last.state is State.MISSED)


def turns(
    needs: list[ProgramNeed], starts: dict[str, datetime | None], now: datetime
) -> dict[str, datetime]:
    """When the loads that wait can begin, one after the other. An estimate: `starts` has
    the times shown for those in the machines, and power limits do not count."""
    change = timedelta(minutes=TRANSFER_MIN)  # between two loads of a machine
    ends: dict[str, datetime] = {}  # by need
    free: dict[str, datetime] = {}  # by device
    for need in needs:
        if is_taken(need) and need is in_machine(needs, need.device):
            begins = need.start or starts.get(need.id) or need.earliest_from(now)
            over = need.latest_end or begins + need.program.duration
            ends[need.id] = max(over, now)
            free[need.device] = ends[need.id] + change
    found: dict[str, datetime] = {}
    left = queue_of(needs)
    while left:
        ids = {n.id for n in left}
        need = next((n for n in left if n.after not in ids), left[0])
        left.remove(need)
        opens = max(now, free.get(need.device, now))
        if need.after in ends:
            opens = max(opens, ends[need.after] + need.transfer)
        if need.blocked:
            continue  # it holds up nobody
        found[need.id] = need.earliest_from(opens)
        ends[need.id] = found[need.id] + need.program.duration
        free[need.device] = ends[need.id] + change
    return found


def suggested(
    need: ProgramNeed, programs: dict[str, str], now: datetime
) -> ProgramNeed:
    """Where flexd may choose, `program` is that of the schedule (`programs`: need id ->
    program), else the first one that still fits at `now`."""
    if need.state is not State.OPEN or not need.options:
        return need
    fitting = [v.program for v in need.still_fitting(now)] or need.options
    named = [p for p in fitting if p.id == programs.get(need.id)]
    return need.model_copy(update={"program": (named or fitting)[0]})


def goes_on_as(need: ProgramNeed, before: ProgramNeed) -> bool:
    """Has the machine done nothing since? A turn that has come, or a time that flexd has
    taken for somebody who follows it, is nothing."""
    waits = State.QUEUED, State.OPEN
    if need.reported_done != before.reported_done:
        return False  # its meter has seen the end
    if need.state is State.SET and need.followed_at and before.state in waits:
        return True
    return need.state is before.state or {need.state, before.state} == {*waits}


def would_cycle(
    need_id: str | None, after: str | None, by_id: dict[str, ProgramNeed]
) -> bool:
    """Would linking this load to that predecessor make it wait for itself?"""
    seen = set()
    while after and after not in seen:
        if after == need_id:
            return True
        seen.add(after)
        first = by_id.get(after)
        after = first and first.after
    return False


def chain_order(needs: Iterable[ProgramNeed]) -> Iterator[ProgramNeed]:
    """Predecessors first. Keep announcement order within each generation: the planner
    uses it to break ties. Missing predecessors are history. A malformed file with a
    cycle keeps the remaining entries in file order."""
    left = {n.id: n for n in needs}
    while left:
        ready = [n for n in left.values() if n.after not in left]
        if not ready:
            yield from left.values()
            return
        for need in ready:
            yield left.pop(need.id)


def linked(needs: list[ProgramNeed]) -> list[ProgramNeed]:
    """Each link gives the successor a constraint and the predecessor a wish.
    Read both from the original loads: wishes apply only to immediate neighbours.
    The planner deals with the whole chain together."""
    queued = {n.device for n in needs if n.state is State.QUEUED}
    by_id = {n.id: n for n in needs}
    changes: dict[str, dict] = {n.id: {} for n in needs}
    for need in needs:
        known = changes[need.id]
        hurry = need.urgent or need.late_until or need.device in queued
        if need.state in (State.OPEN, State.SET) and hurry:
            known["is_awaited"] = True
        first = by_id.get(need.after)
        if first is None or need.state not in (State.QUEUED, State.OPEN):
            continue  # it ended days ago, or the household has decided
        said_done = first.state is State.DONE and not first.ended_by_clock
        known["waits_for"] = None if said_done else first.device
        if first.state in (State.CANCELLED, State.MISSED):
            known["blocked"] = f"it waits for {first.device}, which was {first.state}"
        elif end := first.ended_at or first.latest_end:
            known["opens"] = end + need.transfer
        if first.state is State.OPEN and need.state is State.OPEN:
            due = need.latest_useful - need.transfer
            before = changes[first.id]
            before["due"] = min(due, before.get("due", first.due or due))
    return [
        n.model_copy(update=changes[n.id]) if changes[n.id] else n
        for n in chain_order(needs)
    ]


def dated_quiet(
    windows: list[str], tz: ZoneInfo, now: datetime, ready_by: datetime
) -> list[tuple[datetime, datetime]]:
    # one more day back and forth: a report or a new start can lie outside the window
    day = timedelta(days=1)
    return quiet_blocks(windows, tz, now - day, max(ready_by, now) + day)
