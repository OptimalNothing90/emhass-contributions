"""Start times for all machines at once, planned together with the rest of the house.

Every open program need becomes a sequence load that EMHASS may place; what the
household has set or reported stays where it is. The times come from dry runs on one set
of demands and forecasts, and the outcome is one Schedule: a start for every need in it,
all from one solution. The live solve then gets those starts as fixed windows, so the
plan flexd adopts and the times it shows are the same plan.

What this module sees to:

- Whole programs, not watts: the start is read back by matching the whole profile against
  the allowed places (flexd.plan_check).
- Calm. The starts shown before are kept, all of them, unless a new schedule saves the
  household more than a threshold. Starts from two solutions are never mixed: what is
  kept is solved again together with what is new.
- No waiting for a few cents. The best answer is asked again with each machine as soon as
  it can run, and that counts unless waiting saves the household more than a threshold;
  always when somebody waits for the machine, or the load is wet (_prompt).
- Order. EMHASS knows no predecessor. When the dryer of a solution begins before the
  washer is done, two narrower questions follow that both exclude it, until the best
  answer keeps the order (_Round.solve). The same goes for a program that would end when
  nobody can take the load out.
- When not everything fits, a solve in which every open need may be left out finds a set
  that does. The need with the least room is not the culprit by itself.
- Programs. EMHASS cannot choose between two. Where the household leaves that to flexd,
  the best answer so far is asked again with one machine on another program, until no
  such change saves anything or the time is up (_Round.search).
"""

import copy
import heapq
import logging
import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import httpx

from flexd.aggregator import PowerGroup, Sequence
from flexd.config import DeviceDefinition
from flexd.emhass_driver import NoSolution, PlanRejected
from flexd.errors import Invalid
from flexd.localtime import is_quiet
from flexd.models import FORCED, parse_generated_at
from flexd.needs import JUST_NOW, PLANNING, Program, ProgramNeed, State
from flexd.plan_check import PlanStartMoved, check_solution

log = logging.getLogger(__name__)

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
COST_COLUMNS = ("P_grid", "unit_load_cost", "unit_prod_price")
# How many dry runs one question may take when machines wait for each other, and what a
# better order would have to save to go on looking, in the currency of the prices.
MAX_TRIES = 12
GOOD_ENOUGH = 0.01
# After so many seconds no other program is tried any more: the house waits for its times.
SEARCH_S = 60
# a dry run that ends like this says nothing about what fits
NO_ANSWER = (PlanRejected, TimeoutError, httpx.TimeoutException, httpx.HTTPStatusError)


@dataclass(frozen=True)
class Schedule:
    """Starts that fit together, and why some needs have none."""

    starts: dict[str, datetime] = field(default_factory=dict)  # need id -> start
    # the set and running needs it was planned around, with their starts
    commitments: dict[str, datetime] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    # where flexd may choose: need id -> program, and what was tried for each program,
    # need id -> program -> (start, what the house pays more)
    programs: dict[str, str] = field(default_factory=dict)
    tried: dict[str, dict[str, tuple[datetime, float]]] = field(default_factory=dict)
    # need id -> what the house pays less than if it started as soon as it can
    saves: dict[str, float] = field(default_factory=dict)

    def start_of(self, need_id: str) -> datetime | None:
        return self.commitments.get(need_id) or self.starts.get(need_id)

    def start_for(self, need: ProgramNeed) -> datetime | None:
        """Of an open need, as long as it has the program this start was found for."""
        program = need.program.id
        same = self.programs.get(need.id, program) == program
        return self.starts.get(need.id) if same else None

    def to_json(self) -> dict:
        return {
            "starts": {k: v.isoformat() for k, v in self.starts.items()},
            "commitments": {k: v.isoformat() for k, v in self.commitments.items()},
            "reasons": self.reasons,
            "programs": self.programs,
            "tried": {
                i: {p: (at.isoformat(), more) for p, (at, more) in tried.items()}
                for i, tried in self.tried.items()
            },
            "saves": self.saves,
        }

    @classmethod
    def from_json(cls, raw: dict | None) -> "Schedule":
        """An empty one when there is none or it cannot be read: the next cycle plans."""

        def times(d: dict) -> dict[str, datetime]:
            return {k: parse_generated_at(v) for k, v in d.items()}

        if raw is None:
            return cls()
        try:
            return cls(
                times(raw["starts"]),
                times(raw["commitments"]),
                dict(raw["reasons"]),
                dict(raw.get("programs", {})),  # not in a file from before 0.3.0
                {
                    i: {
                        p: (parse_generated_at(at), float(more))
                        for p, (at, more) in tried.items()
                    }
                    for i, tried in raw.get("tried", {}).items()
                },
                {i: float(saved) for i, saved in raw.get("saves", {}).items()},
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("stored start times unusable: %r", exc)
            return cls()


@dataclass(frozen=True)
class Proposal:
    """What the live solve is asked: the schedule and its programs, held in place."""

    schedule: Schedule
    sequences: list[Sequence]
    groups: list[PowerGroup]
    # (records, mapping) of the dry run with these starts, if there was one
    answer: tuple[list[dict], dict] | None = None


@dataclass(frozen=True)
class Placeable:
    """An open need on the grid of this round."""

    need: ProgramNeed
    program: Sequence
    exact: datetime | None = None  # the one start left, off the grid
    # the need with each program that has a place, this one included
    variants: tuple["Placeable", ...] = ()

    def at(self, k: int) -> "Placeable":
        return self.within((k,))

    def within(self, starts: tuple[int, ...]) -> "Placeable":
        return replace(self, program=replace(self.program, starts=starts))

    def with_program(self, name: str | None) -> "Placeable":
        """This one when there is no such program."""
        for v in self.variants:
            if v.need.program.id == name:
                return replace(v, variants=self.variants)
        return self

    def worth(self, reward: float) -> "Placeable":
        """May be left out for this much."""
        return replace(self, program=replace(self.program, reward=reward))


@dataclass(frozen=True)
class Choice:
    """What a round came to: a program and a first step for each need in `starts`."""

    places: list[Placeable]
    starts: dict[str, int]
    cost: float | None = None  # what the house pays; None when it is not known
    reasons: dict[str, str] = field(default_factory=dict)  # of the needs without one
    confirmed: bool = True  # EMHASS has seen these starts together
    saves: dict[str, float] = field(default_factory=dict)  # see Schedule

    @property
    def key(self) -> frozenset:
        return frozenset(
            (p.need.id, p.need.program.id, self.starts[p.need.id])
            for p in self.places
            if p.need.id in self.starts
        )


class Shown(NamedTuple):
    """What clients see of an open need, all of it from one schedule."""

    start: datetime | None
    reason: str | None = None  # without a start
    # program -> (its best start, what the house would pay more): where flexd may choose
    others: dict[str, tuple[datetime, float]] = {}
    saves: float | None = None  # by waiting until then
    better_now: bool = False  # see DeviceManager.describe
    to_set: dict | None = None  # what to set at the machine for it


class JointPlanner:
    def __init__(
        self,
        *,
        driver,
        step: timedelta,
        horizon_steps: int,
        groups: tuple[PowerGroup, ...] = (),
        min_saving: float = 0.02,
        worth_waiting: float = 0.0,
        schedule: Schedule | None = None,
    ):
        self._driver = driver
        self._step, self.steps = step, horizon_steps
        self.groups = groups
        # a new schedule has to save more than this, in the currency of the prices
        self._min_saving = min_saving
        self._worth_waiting = worth_waiting
        self.schedule = schedule or Schedule()
        # the last programs that were replaced: (when, need id -> program)
        self._replaced: deque[tuple[datetime, dict[str, str]]] = deque(maxlen=20)
        # why the last cycle brought no schedule; None after one that did
        self.problem: str | None = None
        # what went wrong when the last round got no answer for the open needs
        self.unanswered: Exception | None = None

    def for_a_question(self) -> "JointPlanner":
        """The same planner, to try something out: what it learns stays with it."""
        return copy.copy(self)

    def check_fits(self, name: str, device: DeviceDefinition) -> None:
        """Invalid when a power limit would never let it run."""
        least = device.least_peak_w(self._step)
        for group in self.groups:
            if name in group.members and group.is_exceeded(least):
                raise Invalid(
                    f"{name} draws {least:.0f} W; {group.id} allows "
                    f"{group.max_power_w:.0f} W"
                )

    def limits_of(self, name: str) -> list[dict]:
        """The power limits a device is under, and with whom it shares them."""
        return [
            {
                "id": group.id,
                "max_power_w": group.max_power_w,
                "one_at_a_time": group.one_at_a_time,
                "with": sorted(
                    m for m in group.members - {name} if not m.endswith(FORCED)
                ),
            }
            for group in self.groups
            if name in group.members
        ]

    def adopted(self, schedule: Schedule, now: datetime) -> None:
        if schedule.programs != self.schedule.programs:
            self._replaced.append((now, self.schedule.programs))
        self.schedule, self.problem = schedule, None

    def programs_at(self, at: datetime) -> dict[str, str]:
        """The programs that were suggested then: a start is often reported later."""
        for until, programs in self._replaced:
            if at < until:
                return programs
        return self.schedule.programs

    def failed(self, reason: str | None) -> None:
        """The cycle brought nothing; the times before stay as long as they can."""
        self.problem = reason

    # -- what clients see ------------------------------------------------------------
    def times(self, house: list[ProgramNeed], now: datetime) -> dict[str, Shown]:
        """By need id, for every open need. Checked against the clock and the registry when
        somebody asks: what has passed, or what the household has overruled since, is not
        repeated."""
        schedule = self.schedule
        out, _ = self._placed(house, now)
        for need in house:
            shown = out.get(need.id)
            if not (need.options and shown and shown.start):
                continue
            tried = schedule.tried.get(need.id, {})
            others = {}
            # what is still open would move with it, unless it waits for that
            near = need.id, need.after
            decided = [
                n
                for n in house
                if n.is_fixed or (n.id in near and n.state is State.OPEN)
            ]
            for variant in need.still_fitting(now):
                at, more = tried.get(variant.program.id, (now - self._step, 0.0))
                at = max(at, now) if at > now - self._step else at
                if variant.program.id == need.program.id:
                    others[need.program.id] = shown.start, more
                elif at >= now and self.fits_beside(variant, at, decided, now):
                    others[variant.program.id] = at, more
            out[need.id] = shown._replace(others=others)
        return out

    def _placed(self, house: list[ProgramNeed], now: datetime) -> tuple[dict, list]:
        """(what `times` says, the (need, start) of all that have a place)"""
        schedule, waiting = self.schedule, self.problem or PLANNING
        holds = self._holds(schedule, house)
        # (need, start) of what is certain; the times shown are added one by one
        taken = [
            (n, _near(n.start, schedule.start_of(n.id))) for n in house if n.is_fixed
        ]
        out: dict[str, Shown] = {}
        planned, by_id = [], {n.id: n for n in house}
        for need in house:
            if need.state is State.OPEN:
                if start := schedule.start_for(need):
                    planned.append((start, need.revision, need))
                else:
                    why = need.blocked or schedule.reasons.get(need.id)
                    out[need.id] = Shown(None, why or waiting)
        for start, _, need in sorted(planned):
            # its step has begun: at once
            at = now if start <= now < start + self._step else start
            first = by_id.get(need.after)
            stands = True
            if first is not None and first.state is State.OPEN:
                # it followed from that one, and is as late as that one is
                shown = out.get(first.id)  # none yet when they were linked since
                begins = shown and shown.start
                stands = begins is not None
                if stands:
                    begins = _near(begins, schedule.starts[first.id])
                    at = max(at, begins + first.program.duration + need.transfer)
            real = _near(at, start)
            if (
                stands
                and holds
                and at >= now
                and need.may_start(real)
                and self._has_room(need, real, taken)
            ):
                saves = schedule.saves.get(need.id) if at > now else None
                out[need.id] = Shown(at, saves=saves)
                taken.append((need, real))
            else:
                out[need.id] = Shown(None, need.blocked or waiting)
        return out, taken

    def places(self, house: list[ProgramNeed], now: datetime) -> list:
        """(need, start) of all that have one."""
        return self._placed(house, now)[1]

    def fits_beside(
        self,
        need: ProgramNeed,
        at: datetime,
        house: list[ProgramNeed],
        now: datetime,
        loads: list[tuple[str, datetime, datetime, float]] = [],  # noqa: B006
        placed: list[tuple[ProgramNeed, datetime]] | None = None,
    ) -> bool:
        """May it start at `at` while all others keep the times they are shown with?
        `loads`: (id, begin, end, watts) of what else keeps its place. `placed`: from
        places(), for whoever asks several times."""
        placed = self.places(house, now) if placed is None else placed
        taken = [(n, begins) for n, begins in placed if n.id != need.id]
        if any(n.id == need.after and not n.is_over for n in house) and not any(
            n.id == need.after for n, _ in taken
        ):
            return False  # the one it waits for has no time
        for other, begins in taken:
            if other.id == need.after:
                if at < begins + other.program.duration + need.transfer:
                    return False
            elif other.after == need.id and not other.is_fixed:
                if begins < at + need.program.duration + other.transfer:
                    return False
        beside = [(_run_of(*load), load[1]) for load in loads]
        return need.may_start(at) and self._has_room(need, at, taken + beside)

    def _holds(self, schedule: Schedule, house: list[ProgramNeed]) -> bool:
        """Has every machine that is set or running about the start it was planned with?"""
        return all(
            (known := schedule.start_of(n.id)) and abs(known - n.start) < self._step
            for n in house
            if n.is_fixed
        )

    def _has_room(
        self,
        need: ProgramNeed,
        start: datetime,
        taken: list[tuple[ProgramNeed, datetime]],
    ) -> bool:
        """Does it stay within the power limits beside the others, at the times they
        really have? A machine started late in its step reaches into the next one."""
        own = need.program.draws(start, EPOCH, self._step)
        end = start + need.program.duration
        for group in self.groups:
            if need.device not in group.members:
                continue
            others = [(n, at) for n, at in taken if n.device in group.members]
            if group.one_at_a_time and is_quiet(
                [(at, at + n.program.duration) for n, at in others], start, end
            ):
                return False
            total = dict(own)
            for other, at in others:
                for k, watts in other.program.draws(at, EPOCH, self._step).items():
                    total[k] = total.get(k, 0.0) + watts
            if any(w and group.is_exceeded(total[k]) for k, w in own.items()):
                return False
        return True

    # -- one round -------------------------------------------------------------------
    async def plan(
        self,
        house: list[ProgramNeed],
        *,
        now: datetime,
        anchor: datetime,
        build: Callable[[list[Sequence], list[PowerGroup]], tuple[dict, dict]],
        until: float,
        steps: int | None = None,
        solve_anyway: bool = False,
    ) -> list[Proposal]:
        """What to solve for the live needs in `house`, best first. A second proposal
        stands behind starts that were kept without a dry run to confirm them. `build`
        makes the payload with this round's demands and forecasts. `until` is the
        time.monotonic() at which the dry runs have to be over. `solve_anyway`: also when
        there is no start to find, so that the first proposal has its answer. `steps`: how far
        this plan goes.

        Raises NoSolution when the house has no plan whatever the open needs do,
        PlanStartMoved, and the httpx errors of an EMHASS that is not there."""
        self.steps = steps or self.steps
        fixed = [n for n in house if n.is_fixed]
        committed = [q for n in fixed if (q := self._committed(n, n.start, anchor))]
        groups = self._limits(committed)
        reasons: dict[str, str] = {}
        todo: list[Placeable] = []
        for need in house:
            if need.state is not State.OPEN:
                continue
            places, why = [], []
            for variant in need.still_fitting(now) or need.variants:
                place = self._placeable(variant, now, anchor, committed)
                (why if isinstance(place, str) else places).append(place)
            if places:
                one = replace(places[0], variants=tuple(places))
                # begin with the program that is shown
                todo.append(one.with_program(need.options and need.program.id))
            else:
                reasons[need.id] = "; ".join(dict.fromkeys(why))
        by_id = {n.id: n for n in house}
        for p in _stranded(todo, reasons):
            first = by_id[p.need.after].device
            reasons[p.need.id] = f"it waits for {first}, which has no time"
            todo.remove(p)
        round_ = _Round(
            self._driver,
            self._step,
            anchor,
            now,
            build,
            until,
            fixed,
            committed,
            groups,
            max(GOOD_ENOUGH, self._min_saving),
        )
        self.unanswered = None
        choice = await self._choose(round_, todo, house)
        if solve_anyway and not todo:
            await round_.solve([])
        why, chosen = choice.reasons, choice.starts
        places = {p.need.id: p for p in choice.places}
        around = {n.id: n.start for n in fixed}
        open_ones = [i for i in chosen if by_id[i].options]
        schedule = Schedule(
            {i: round_.when(places[i], k) for i, k in chosen.items()},
            around,
            reasons | why,
            {i: places[i].need.program.id for i in open_ones},
            {
                # the suggested one costs nothing more than itself
                i: round_.tried(i, choice.cost)
                | {places[i].need.program.id: (round_.when(places[i], chosen[i]), 0.0)}
                for i in open_ones
            },
            choice.saves,
        )
        held = [places[i].at(k).program for i, k in chosen.items()]
        answer = round_.answers.get(choice.key)
        proposals = [Proposal(schedule, committed + held, groups, answer)]
        if held and not choice.confirmed:
            why = why | dict.fromkeys(chosen, "its last start does not fit any more")
            schedule = Schedule({}, around, reasons | why)
            proposals.append(Proposal(schedule, committed, groups))
        return proposals

    def _committed(
        self, need: ProgramNeed, start: datetime, anchor: datetime
    ) -> Sequence | None:
        """A program at its place, cut by time: it need not begin on a step, and of a
        running one only the rest is left. None when no part of it lies in the plan."""
        first = max(0, math.floor((start - anchor) / self._step))
        powers = need.program.on_grid(
            self._step, start - (anchor + first * self._step)
        )[: max(0, self.steps - first)]
        if not powers:
            return None
        return Sequence(need.device, tuple(powers), (first,))

    def _limits(self, committed: list[Sequence]) -> list[PowerGroup]:
        """The power limits of this round. Where the household itself has gone beyond
        one, flexd cannot keep it: the limit is what runs there, so that nothing is put
        on top and the house still has a plan."""
        out = []
        held = {seq.id for seq in committed}
        for group in self.groups:
            if group.one_at_a_time:
                # the open ones keep clear of these by themselves (_placeable)
                alone = PowerGroup(group.id, None, group.members - held, True)
                out.append(alone)
                group = replace(group, one_at_a_time=False)
                if group.max_power_w is None:
                    continue
            drawn = [0.0] * self.steps
            for seq in committed:
                if seq.id in group.members:
                    for k, watts in enumerate(seq.powers, start=seq.starts[0]):
                        drawn[k] += watts
            if max(drawn) > group.max_power_w:
                log.warning(
                    "%s: what is set or running draws %.0f W of %.0f W",
                    group.id,
                    max(drawn),
                    group.max_power_w,
                )
                per_step = tuple(max(group.max_power_w, w) for w in drawn)
                group = replace(group, max_power_w=per_step)
            out.append(group)
        return out

    def _placeable(
        self,
        need: ProgramNeed,
        now: datetime,
        anchor: datetime,
        committed: list[Sequence],
    ) -> Placeable | str:
        """The need on the grid, or why it has no place on it."""
        if need.blocked:
            return need.blocked
        if need.latest_start is None:
            return "what it waits for is done too late for its ready_by"
        powers = tuple(need.program.on_grid(self._step))
        for group in self.groups:
            if need.device in group.members and group.is_exceeded(max(powers)):
                return (
                    f"draws {max(powers):.0f} W; {group.id} allows "
                    f"{group.max_power_w:.0f} W"
                )
        quiet = frozenset(
            k
            for k in range(self.steps)
            if is_quiet(
                need.quiet, anchor + k * self._step, anchor + (k + 1) * self._step
            )
        )
        busy = {
            k: seq.id
            for group in self.groups
            if group.one_at_a_time and need.device in group.members
            for seq in committed
            if seq.id in group.members
            for k in range(seq.starts[0], seq.end)
        }
        last = self.steps - len(powers)
        starts = tuple(
            k
            for k in range(last + 1)
            if need.may_start(_start_at(anchor + k * self._step, now))
            and (quiet | busy.keys()).isdisjoint(range(k, k + len(powers)))
        )
        if starts:
            return Placeable(need, Sequence(need.device, powers, starts))
        latest = need.latest_start
        if latest + need.program.duration <= anchor + self.steps * self._step:
            seq = self._committed(need, latest, anchor)
            if seq is None:
                return "it has to run before the next plan begins, by its latest start"
            taken = {busy[k] for k in range(seq.starts[0], seq.end) if k in busy}
            if taken:
                return f"it may not run beside {', '.join(sorted(taken))}"
            return Placeable(need, seq, exact=latest)
        hours = self.steps * self._step / timedelta(hours=1)
        return f"EMHASS plans {hours:g} h ahead and no start lies within them yet"

    async def _choose(
        self, round_: "_Round", todo: list[Placeable], house: list[ProgramNeed]
    ) -> Choice:
        if not todo:
            return Choice([], {})
        kept = self._kept(todo, house, round_.anchor)
        try:
            try:
                return await self._settle(round_, todo, kept)
            except NoSolution as exc:
                log.info("not everything fits: %s", exc)
            choice = await self._diagnose(round_, todo)
            why = choice.reasons
            left = [p for p in choice.places if p.need.id in choice.starts]
            if left:
                try:
                    choice = await self._settle(round_, left, kept)
                except PlanStartMoved:
                    raise
                except NO_ANSWER as exc:
                    log.info("the starts of the diagnosis stay: %s", exc)
            return replace(choice, reasons=why)
        except PlanStartMoved:
            raise
        except NoSolution as exc:
            raise NoSolution(
                f"EMHASS finds no plan even without the open machines: {exc}"
            ) from exc
        except NO_ANSWER as exc:
            why = f"no start planned: {str(exc) or 'EMHASS took too long'}"
            log.warning("%s", why)
            self.unanswered = exc
            for p in _stranded(todo, {p.need.id for p in todo} - kept.keys()):
                kept.pop(p.need.id, None)
            for p in round_.too_soon(todo, kept):
                del kept[p.need.id]
            lost = {p.need.id: why for p in todo if p.need.id not in kept}
            return Choice(todo, kept, reasons=lost, confirmed=False)

    def _kept(
        self, todo: list[Placeable], house: list[ProgramNeed], anchor: datetime
    ) -> dict[str, int]:
        """The starts shown before that are still possible, in steps of this round. `todo`
        has the programs shown before, where they are still possible."""
        kept = {}
        if not self._holds(self.schedule, house):
            return kept
        for place in todo:
            start = self.schedule.start_for(place.need)
            if start is None:
                continue
            k, rest = divmod(start - anchor, self._step)
            if place.exact:
                if start == place.exact:
                    kept[place.need.id] = place.program.starts[0]
            elif not rest and k in place.program.starts:
                kept[place.need.id] = k
        return kept

    async def _settle(
        self, round_: "_Round", todo: list[Placeable], kept: dict[str, int]
    ) -> Choice:
        """All of `todo` placed: as before where that costs hardly more, and where nobody
        could work out what it costs. NoSolution when they do not fit together."""
        by_day = [round_.by_day(p) for p in todo]
        try:
            best = await round_.search(by_day)
        except NoSolution:
            if by_day == todo:
                raise
            best = await round_.search(todo)
        best = await self._prompt(round_, best)
        kept = {
            p.need.id: kept[p.need.id]
            for p in best.places
            if p.need.id in kept
            and not (self._hurries(p.need) and kept[p.need.id] > best.starts[p.need.id])
        }
        # what was shown stays as it was, the others may take any program beside it
        as_before = [
            replace(
                p.with_program(self.schedule.programs.get(p.need.id)), variants=()
            ).at(kept[p.need.id])
            if p.need.id in kept
            else p
            for p in best.places
        ]
        if Choice(as_before, best.starts | kept).key == best.key:
            return best
        try:
            calm = await round_.search(as_before, best.cost + self._min_saving)
        except PlanStartMoved:
            raise
        except NoSolution as exc:
            log.info("the starts shown before are given up: %s", exc)
            return best
        except NO_ANSWER:
            if len(kept) == len(todo):
                raise
            return best  # else a new machine would get no time at all
        calm = replace(calm, saves=best.saves)
        return calm if calm.cost <= best.cost + self._min_saving else best

    def _hurries(self, need: ProgramNeed) -> bool:
        """No hour is cheap enough to wait for: another load needs the machine, or this one
        is wet. With a threshold of 0 every cent counts, also for wet washing."""
        return need.is_awaited or bool(need.after and self._worth_waiting)

    async def _prompt(self, round_: "_Round", best: Choice) -> Choice:
        """Each machine as soon as it can run, unless waiting saves the house more than
        `worth_waiting`."""
        if not (self._worth_waiting or any(p.need.is_awaited for p in best.places)):
            return best
        placed, saves = [(n, n.start) for n in round_.fixed], {}

        def held(i: int, k: int) -> list[Placeable]:
            places = [*best.places]
            places[i] = replace(places[i], variants=()).at(k)
            return places

        for i, place in enumerate(best.places):
            need = place.need
            now_at = best.starts[need.id]
            limit = math.inf if self._hurries(need) else self._worth_waiting
            others = [(p.need, round_.begins(p, best)) for p in best.places]
            others = [*placed, *(o for o in others if o[0].id != need.id)]
            # beside what cannot give way, else beside all the others as they are now
            soon = [
                self._soonest(round_, best, i, beside) for beside in (placed, others)
            ]
            for k in dict.fromkeys(k for k in soon if limit and k is not None):
                if k >= now_at or round_.is_late():
                    break
                try:
                    found = await round_.look(held(i, k))
                except PlanStartMoved:
                    raise
                except NoSolution:
                    continue
                except NO_ANSWER as exc:
                    log.info("the cheapest starts stay: %s", exc)
                    return replace(best, saves=saves)
                more = found.cost - best.cost
                if more <= limit:
                    best = found
                else:
                    saves[need.id] = round(more, 3)
                break
            if (k := best.starts[need.id]) in soon:  # nobody pushes it back again
                best = replace(best, places=held(i, k))
            placed.append((need, round_.begins(best.places[i], best)))
        return replace(best, saves=saves)

    def _soonest(
        self, round_: "_Round", best: Choice, i: int, beside: list
    ) -> int | None:
        """The first step for the machine at `i` that keeps the order and the limits."""
        need, opens = best.places[i].need, None
        for first in best.places:
            if first.need.id == need.after:
                opens = round_.ready(first, best.starts[first.need.id], need)
        for k in best.places[i].program.starts:
            at = round_.when_begins(best.places[i], k)
            if (opens is None or at >= opens) and self._has_room(need, at, beside):
                return k
        return None

    async def _diagnose(self, round_: "_Round", todo: list[Placeable]) -> Choice:
        """A solve in which every open need may be left out, and one more with gentler
        programs when somebody is. NoSolution: it is not about them. More needs count
        first, then the earlier deadline, then cost."""
        deadlines = sorted({p.need.ready_by for p in todo}, reverse=True)
        counts = {
            p.need.id: len(todo) ** 2 + deadlines.index(p.need.ready_by) for p in todo
        }
        found, most = {}, -1
        for places in _easier(todo):
            if most >= 0 and (len(found) == len(todo) or round_.is_late()):
                break
            unit = _more_than_they_cost(round_, places)
            try:
                fit, _ = await round_.solve(
                    [p.worth(unit * counts[p.need.id]) for p in places]
                )
            except PlanStartMoved:
                raise
            except NO_ANSWER as exc:
                if most < 0:
                    raise
                log.info("one diagnosis has to do: %s", exc)
                break
            if (count := sum(counts[i] for i in fit)) > most:
                chosen, found, most = places, fit, count
        names = sorted(p.need.device for p in todo if p.need.id in found)
        names += sorted(q.id for q in round_.committed)
        why = "does not fit" + (f" together with {', '.join(names)}" if names else "")
        lost = {p.need.id: why for p in todo if p.need.id not in found}
        return Choice(chosen, found, reasons=lost)


class _Round:
    """The dry runs of one round: same demands, same forecasts, one budget."""

    def __init__(
        self,
        driver,
        step,
        anchor,
        now,
        build,
        until,
        fixed,
        committed,
        groups,
        good_enough,
    ):
        self._driver, self._step, self.anchor = driver, step, anchor
        self._now, self._good_enough = now, good_enough
        self._build, self._until = build, until
        self.fixed = fixed  # the needs that nothing moves, and as sequences:
        self.committed, self.groups = committed, groups
        self.answers: dict[frozenset, tuple[list[dict], dict]] = {}
        # (need id, program) -> (what the house pays at best, start)
        self._seen: dict[tuple[str, str], tuple[float, datetime]] = {}
        self._longest = 0.0  # seconds a dry run took
        self._search_until = min(until, time.monotonic() + SEARCH_S)

    def build(self, sequences: list[Sequence]) -> tuple[dict, dict]:
        return self._build(sequences, self.groups)

    def when(self, place: Placeable, k: int) -> datetime:
        return place.exact or self.anchor + k * self._step

    def by_day(self, place: Placeable) -> Placeable:
        """What can end before everybody goes to bed or out does not wait until they are
        back, however cheap the night is."""

        def sooner(p: Placeable) -> Placeable:
            length = p.need.program.duration
            ends = {k: self.when_begins(p, k) + length for k in p.program.starts}
            for leave, _ in sorted(p.need.unattended):
                if starts := tuple(k for k, end in ends.items() if end <= leave):
                    return p.within(starts)
            return p

        if not place.need.unattended:
            return place
        return replace(sooner(place), variants=tuple(map(sooner, place.variants)))

    # -- programs: one after the other ------------------------------------------------
    async def look(
        self, places: list[Placeable], at_most: float | None = None
    ) -> Choice:
        """solve(), and a note of what each program costs."""
        starts, cost = await self.solve(places, at_most)
        for p in places:
            key = p.need.id, p.need.program.id
            if len(p.variants) > 1 and p.need.id in starts:
                found = cost, self.when(p, starts[p.need.id])
                self._seen[key] = min(found, self._seen.get(key, found))
        return Choice(places, starts, cost)

    def is_late(self) -> bool:
        """No time for a dry run that is not needed: another one may have to follow, and
        then the live solve."""
        return self._search_until - time.monotonic() < 2 * self._longest

    def tried(self, need_id: str, cost: float | None) -> dict:
        """Program -> (start, what the house pays more than `cost`)."""
        if cost is None:
            return {}
        return {
            program: (start, round(found - cost, 3))
            for (i, program), (found, start) in self._seen.items()
            if i == need_id
        }

    async def search(
        self, places: list[Placeable], at_most: float | None = None
    ) -> Choice:
        """The best programs and starts, beginning with the programs in `places`: one
        machine at a time gets another one, until that saves nothing any more. Trying all
        of them together grows too fast; tests/test_any_program.py has how far this is
        from it. NoSolution when no try fits. With `at_most` the first answer that costs no
        more will do."""
        best: Choice | None = None
        refusal: NoSolution | None = None
        asked: set[tuple[str, ...]] = set()

        async def saves(others: list[Placeable]) -> float:
            """Ask, and what that saves against the best so far."""
            nonlocal best, refusal
            programs = tuple(p.need.program.id for p in others)
            if programs in asked:
                return 0.0
            asked.add(programs)
            try:
                found = await self.look(others, at_most)
            except NoSolution as exc:
                refusal = refusal or exc
                return 0.0
            saved = math.inf if best is None else best.cost - found.cost
            if saved > 1e-6:
                best = found
            return saved

        def is_over() -> bool:
            enough = best is not None and at_most is not None and best.cost <= at_most
            return enough or self.is_late()

        await saves(places)
        try:
            for easier in _easier(places) if best is None else ():
                if best is None and not is_over():
                    await saves(easier)
            again = not is_over()
            while again:
                again = False
                for i in range(len(places)):
                    for variant in places[i].variants:
                        base = places if best is None else best.places
                        other = base[i].with_program(variant.need.program.id)
                        if not is_over():
                            gain = await saves([*base[:i], other, *base[i + 1 :]])
                            again |= gain > self._good_enough
        except PlanStartMoved:
            raise
        except NO_ANSWER as exc:
            log.info("no more programs are tried: %s", exc)
        if best is None:
            raise refusal
        return best

    # -- order: branch and bound over what EMHASS cannot be told ----------------------
    def when_begins(self, place: Placeable, k: int) -> datetime:
        step = self.anchor + k * self._step
        return place.exact or _start_at(step, self._now)

    def begins(self, place: Placeable, choice: Choice) -> datetime:
        return self.when_begins(place, choice.starts[place.need.id])

    def ready(self, first: Placeable, k: int, need: ProgramNeed) -> datetime:
        """When `need` can begin if `first` begins at step k."""
        return self.when_begins(first, k) + first.need.program.duration + need.transfer

    def too_soon(
        self, places: list[Placeable], starts: dict[str, int]
    ) -> list[Placeable]:
        """Those that would begin before the one they wait for leaves them the time."""
        known = {p.need.id: p for p in places}
        found: list[Placeable] = []
        for p in places:
            first = known.get(p.need.after)
            if first is None or not {p.need.id, first.need.id} <= starts.keys():
                continue
            opens = self.ready(first, starts[first.need.id], p.need)
            if first in found or self.when_begins(p, starts[p.need.id]) < opens:
                found.append(p)
        return found

    def _narrowed(self, places: list[Placeable]) -> list[Placeable] | None:
        """Without the starts that no order allows. None when somebody who must run has
        none left. `places` is in order of announcement: who is waited for comes first."""
        asked = {p.need.id for p in places}
        left: dict[str, Placeable] = {}
        for place in places:  # the earliest starts, down the chains
            starts = place.program.starts
            if place.need.after in asked:
                first = left.get(place.need.after)
                opens = first and self.ready(first, first.program.starts[0], place.need)
                starts = opens and tuple(
                    k for k in starts if self.when_begins(place, k) >= opens
                )
            if starts:
                left[place.need.id] = place.within(starts)
            elif not place.program.reward:
                return None
        for place in reversed(list(left.values())):  # the latest ones, up the chains
            place = left[place.need.id]
            first = left.get(place.need.after)
            if first is None or place.program.reward:
                continue
            closes = self.when_begins(place, place.program.starts[-1])
            starts = tuple(
                k
                for k in first.program.starts
                if self.ready(first, k, place.need) <= closes
            )
            left[first.need.id] = first.within(starts).worth(0)
        return list(left.values())

    def _split(
        self, places: list[Placeable], chosen: dict[str, int]
    ) -> list[list[Placeable]]:
        """Narrower questions that all exclude this solution and together no other one
        that keeps the rules. Empty when it keeps them."""
        known = {p.need.id: p for p in places}

        def but(place: Placeable) -> list[Placeable]:
            return [place if p.need.id == place.need.id else p for p in places]

        for place in places:
            k, starts = chosen.get(place.need.id), place.program.starts
            if k is not None and k not in starts:  # nobody would take it out
                sooner = tuple(i for i in starts if i < k)
                later = tuple(i for i in starts if i > k)
                return [but(place.within(s)) for s in (sooner, later) if s]
        for place in places:
            need, k = place.need, chosen.get(place.need.id)
            first = known.get(need.after)
            if k is None or first is None:
                continue
            if need.after not in chosen:
                gone = [place, *_stranded(places, {need.id})]
                rest = [p for p in places if p not in gone]
                return [rest, but(first.worth(0))]
            begins, at = self.when_begins(place, k), chosen[need.after]
            starts = first.program.starts
            too_late = [
                i for i in starts if i <= at and self.ready(first, i, need) > begins
            ]
            if too_late:
                cut = too_late[(len(too_late) - 1) // 2]
                sooner = tuple(i for i in starts if i < cut)
                later = tuple(i for i in starts if i >= cut)
                return [but(first.within(s)) for s in (sooner, later) if s]
        return []

    def _one_that_works(
        self, places: list[Placeable], chosen: dict[str, int]
    ) -> list[Placeable]:
        """The machines that others wait for held where this solution has them, or at
        their first start: soon an answer that keeps the order, to measure others by."""
        waited_for = {p.need.after for p in places}

        def held(starts: Callable[[Placeable], int]) -> list[Placeable] | None:
            return self._narrowed(
                [
                    p.at(starts(p))
                    if p.need.id in waited_for & chosen.keys()
                    and starts(p) in p.program.starts
                    else p
                    for p in places
                ]
            )

        return held(lambda p: chosen[p.need.id]) or held(lambda p: p.program.starts[0])

    async def solve(
        self, places: list[Placeable], at_most: float | None = None
    ) -> tuple[dict[str, int], float]:
        """_ask(), with every machine after the one it waits for, and ending when somebody
        is there. With `at_most` the first
        answer that costs no more will do, and NoSolution means that there is none."""
        asked = {p.need.id for p in places}
        if not any(
            p.need.after in asked or p.program.as_sent.starts != p.program.starts
            for p in places
        ):
            return await self._ask(places)
        best, best_value = None, math.inf
        # what is forced in on the way is worth as much as before
        worth = {p.need.id: p.program.reward for p in places}
        enough = -math.inf if at_most is None else at_most
        limit = math.inf if at_most is None else at_most
        refusal: Exception = NoSolution("no start keeps the order of the machines")
        questions, count = [(-math.inf, 0, places)], 0
        for tries in range(MAX_TRIES):
            if not questions or questions[0][0] > min(
                best_value - self._good_enough, limit
            ):
                break
            _, _, question = heapq.heappop(questions)
            if (question := self._narrowed(question)) is None:
                continue
            try:
                chosen, cost = await self._ask(question)
            except PlanStartMoved:
                raise
            except NoSolution as exc:
                refusal = exc
                continue
            except NO_ANSWER:
                if best is None:
                    raise
                break
            value = cost - sum(worth[i] for i in chosen)
            narrower = self._split(question, chosen)
            if not narrower and value < best_value:
                best, best_value = (chosen, cost), value
                if value <= enough:
                    break
            entries = [(value, q) for q in narrower]
            if (
                narrower
                and tries == 0
                and (one := self._one_that_works(question, chosen))
                and one != question
            ):
                entries.append((-math.inf, one))
            for bound, narrower_question in entries:
                count += 1
                heapq.heappush(questions, (bound, count, narrower_question))
        if best is not None:
            return best
        if questions and at_most is None:
            raise PlanRejected(f"no order of the machines found in {MAX_TRIES} tries")
        raise refusal

    async def _ask(self, places: list[Placeable]) -> tuple[dict[str, int], float]:
        """({need id: first step}, what the house pays). A need that was allowed to stay
        out and did is not in the result."""
        left = self._until - time.monotonic()
        if left <= 1:
            raise TimeoutError("the time for this cycle is spent")
        programs = self.committed + [p.program for p in places]
        payload, mapping = self.build(programs)
        began = time.monotonic()
        records = await self._driver.dry_run(payload, timeout_s=left)
        self._longest = max(self._longest, time.monotonic() - began)
        sent = [q.as_sent for q in programs]
        found = check_solution(
            records, payload, mapping, sent, self.groups, self._step, self.anchor
        )
        chosen = {
            p.need.id: found[p.need.device] for p in places if p.need.device in found
        }
        self.answers[Choice(places, chosen).key] = records, mapping
        return chosen, grid_cost(records, self._step)


def _easier(places: list[Placeable]) -> list[list[Placeable]]:
    """With the shortest programs, and with those that draw the least at a time."""

    def least(size: Callable[[Placeable], float]) -> list[Placeable]:
        return [
            min((p.with_program(v.need.program.id) for v in p.variants), key=size)
            if p.variants
            else p
            for p in places
        ]

    short = least(lambda p: len(p.program.powers))
    gentle = least(lambda p: max(p.program.powers))
    return [short] if gentle == short else [short, gentle]


def _stranded(places: list[Placeable], lost) -> list[Placeable]:
    """Those that wait, also along a chain, for a need in `lost`. `places` is in order of
    announcement."""
    lost, found = set(lost), []
    for place in places:
        if place.need.after in lost:
            lost.add(place.need.id)
            found.append(place)
    return found


def _near(at: datetime, planned: datetime | None) -> datetime:
    """`planned` when it was meant: a cycle, a report and a hand are a little late."""
    return planned if planned and abs(at - planned) <= JUST_NOW else at


def _run_of(load: str, begins: datetime, ends: datetime, watts: float) -> ProgramNeed:
    """A load at constant power as if it were a run of a machine."""
    minutes = (ends - begins) / timedelta(minutes=1)
    program = Program(energy_wh=watts * minutes / 60, duration_min=minutes)
    who = dict.fromkeys(("id", "device", "source"), load)
    return ProgramNeed(**who, program=program, ready_by=ends, announced_at=begins)


def _start_at(planned: datetime, now: datetime) -> datetime:
    """When a run planned for this step begins: a step that has begun means now."""
    return max(planned, _near(now, planned))


def _more_than_they_cost(round_: _Round, todo: list[Placeable]) -> float:
    """An amount no choice of starts can be worth, in the currency of the prices."""
    payload, _ = round_.build([])
    prices = [1.0]
    for key in ("load_cost_forecast", "prod_price_forecast"):
        given = payload.get(key)
        given = list(given.values()) if isinstance(given, dict) else given
        if isinstance(given, list):
            prices += [abs(p) for p in given if isinstance(p, (int, float))]
    kwh = sum(
        p.need.program.mean_w * (p.need.program.duration / timedelta(hours=1)) / 1000
        for p in todo
    )
    return 1.0 + 2 * max(prices) * kwh


def grid_cost(records: list[dict], step: timedelta) -> float:
    """What the household pays for the grid exchange in these records."""
    total = 0.0
    for rec in records:
        grid, buy, sell = (rec.get(c) for c in COST_COLUMNS)
        if not all(isinstance(v, (int, float)) for v in (grid, buy, sell)):
            raise PlanRejected(f"the dry run lacks one of {', '.join(COST_COLUMNS)}")
        total += grid * (buy if grid > 0 else sell) / 1000
    return total * (step / timedelta(hours=1))
