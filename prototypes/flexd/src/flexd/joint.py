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
- When not everything fits, a solve in which every open need may be left out finds a set
  that does. The need with the least room is not the culprit by itself.
"""

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

import httpx

from flexd.aggregator import PowerGroup, Sequence
from flexd.config import DeviceDefinition
from flexd.emhass_driver import NoSolution, PlanRejected
from flexd.errors import Invalid
from flexd.localtime import is_quiet
from flexd.models import parse_generated_at
from flexd.needs import JUST_NOW, PLANNING, ProgramNeed, State
from flexd.plan_check import PlanStartMoved, check_solution

log = logging.getLogger(__name__)

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
COST_COLUMNS = ("P_grid", "unit_load_cost", "unit_prod_price")
# a dry run that ends like this says nothing about what fits
NO_ANSWER = (PlanRejected, TimeoutError, httpx.TimeoutException, httpx.HTTPStatusError)


@dataclass(frozen=True)
class Schedule:
    """Starts that fit together, and why some needs have none."""

    starts: dict[str, datetime] = field(default_factory=dict)  # need id -> start
    # the set and running needs it was planned around, with their starts
    commitments: dict[str, datetime] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)

    def start_of(self, need_id: str) -> datetime | None:
        return self.commitments.get(need_id) or self.starts.get(need_id)

    def to_json(self) -> dict:
        return {
            "starts": {k: v.isoformat() for k, v in self.starts.items()},
            "commitments": {k: v.isoformat() for k, v in self.commitments.items()},
            "reasons": self.reasons,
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
                times(raw["starts"]), times(raw["commitments"]), dict(raw["reasons"])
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


@dataclass(frozen=True)
class Placeable:
    """An open need on the grid of this round."""

    need: ProgramNeed
    program: Sequence
    exact: datetime | None = None  # the one start left, off the grid

    def at(self, k: int) -> "Placeable":
        return replace(self, program=replace(self.program, starts=(k,)))

    def worth(self, reward: float) -> "Placeable":
        """May be left out for this much."""
        return replace(self, program=replace(self.program, reward=reward))


class JointPlanner:
    def __init__(
        self,
        *,
        driver,
        step: timedelta,
        horizon_steps: int,
        groups: tuple[PowerGroup, ...] = (),
        min_saving: float = 0.02,
        schedule: Schedule | None = None,
    ):
        self._driver = driver
        self._step, self._horizon = step, horizon_steps
        self.groups = groups
        # a new schedule has to save more than this, in the currency of the prices
        self._min_saving = min_saving
        self.schedule = schedule or Schedule()
        # why the last cycle brought no schedule; None after one that did
        self.problem: str | None = None
        # what went wrong when the last round got no answer for the open needs
        self.unanswered: Exception | None = None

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
                "with": sorted(group.members - {name}),
            }
            for group in self.groups
            if name in group.members
        ]

    def adopted(self, schedule: Schedule) -> None:
        self.schedule, self.problem = schedule, None

    def failed(self, reason: str) -> None:
        """The cycle brought nothing; the times before stay as long as they can."""
        self.problem = reason

    # -- what clients see ------------------------------------------------------------
    def times(
        self, house: list[ProgramNeed], now: datetime
    ) -> dict[str, tuple[datetime | None, str | None]]:
        """need id -> (start, reason) for every open need, all from one schedule. Checked
        against the clock and the registry when somebody asks: what has passed, or what
        the household has overruled since, is not repeated."""
        schedule, waiting = self.schedule, self.problem or PLANNING
        holds = self._holds(schedule, house)
        # (need, start) of what is certain; the times shown are added one by one
        taken = [
            (n, _near(n.start, schedule.start_of(n.id))) for n in house if n.is_fixed
        ]
        out: dict[str, tuple[datetime | None, str | None]] = {}
        planned = []
        for need in house:
            if need.state is State.OPEN:
                if start := schedule.starts.get(need.id):
                    planned.append((start, need.revision, need))
                else:
                    out[need.id] = None, schedule.reasons.get(need.id) or waiting
        for start, _, need in sorted(planned):
            # its step has begun: at once
            at = now if start <= now < start + self._step else start
            real = _near(at, start)
            if (
                holds
                and at >= now
                and need.may_start(at)
                and self._has_room(need, real, taken)
            ):
                out[need.id] = at, None
                taken.append((need, real))
            else:
                out[need.id] = None, waiting
        return out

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
        for group in self.groups:
            if need.device not in group.members:
                continue
            total = dict(own)
            for other, at in taken:
                if other.device in group.members:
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
    ) -> list[Proposal]:
        """What to solve for the live needs in `house`, best first. A second proposal
        stands behind starts that were kept without a dry run to confirm them. `build`
        makes the payload with this round's demands and forecasts. `until` is the
        time.monotonic() at which the dry runs have to be over.

        Raises NoSolution when the house has no plan whatever the open needs do,
        PlanStartMoved, and the httpx errors of an EMHASS that is not there."""
        fixed = [n for n in house if n.is_fixed]
        committed = [q for n in fixed if (q := self._committed(n, n.start, anchor))]
        groups = self._limits(committed)
        reasons: dict[str, str] = {}
        todo: list[Placeable] = []
        for need in house:
            if need.state is not State.OPEN:
                continue
            place = self._placeable(need, now, anchor)
            if isinstance(place, str):
                reasons[need.id] = place
            else:
                todo.append(place)
        round_ = _Round(
            self._driver, self._step, anchor, build, until, committed, groups
        )
        self.unanswered = None
        chosen, why, confirmed = await self._choose(round_, todo, house)
        places = {p.need.id: p for p in todo}
        around = {n.id: n.start for n in fixed}
        starts = {
            i: places[i].exact or anchor + k * self._step for i, k in chosen.items()
        }
        held = [places[i].at(k).program for i, k in chosen.items()]
        schedule = Schedule(starts, around, reasons | why)
        proposals = [Proposal(schedule, committed + held, groups)]
        if held and not confirmed:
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
        )[: max(0, self._horizon - first)]
        if not powers:
            return None
        return Sequence(need.device, tuple(powers), (first,))

    def _limits(self, committed: list[Sequence]) -> list[PowerGroup]:
        """The power limits of this round. Where the household itself has gone beyond
        one, flexd cannot keep it: the limit is what runs there, so that nothing is put
        on top and the house still has a plan."""
        out = []
        for group in self.groups:
            drawn = [0.0] * self._horizon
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
        self, need: ProgramNeed, now: datetime, anchor: datetime
    ) -> Placeable | str:
        """The need on the grid, or why it has no place on it."""
        powers = tuple(need.program.on_grid(self._step))
        for group in self.groups:
            if need.device in group.members and group.is_exceeded(max(powers)):
                return (
                    f"draws {max(powers):.0f} W; {group.id} allows "
                    f"{group.max_power_w:.0f} W"
                )
        quiet = frozenset(
            k
            for k in range(self._horizon)
            if is_quiet(
                need.quiet, anchor + k * self._step, anchor + (k + 1) * self._step
            )
        )
        last = self._horizon - len(powers)
        starts = tuple(
            k
            for k in range(last + 1)
            if need.may_start(max(anchor + k * self._step, now))
            and quiet.isdisjoint(range(k, k + len(powers)))
        )
        if starts:
            return Placeable(need, Sequence(need.device, powers, starts))
        latest = need.latest_start
        if latest + need.program.duration <= anchor + self._horizon * self._step:
            seq = self._committed(need, latest, anchor)
            if seq is not None:
                return Placeable(need, seq, exact=latest)
        hours = self._horizon * self._step / timedelta(hours=1)
        return f"EMHASS plans {hours:g} h ahead and no start lies within them yet"

    async def _choose(
        self, round_: "_Round", todo: list[Placeable], house: list[ProgramNeed]
    ) -> tuple[dict[str, int], dict[str, str], bool]:
        """(first step per need, reason per need without one, did EMHASS confirm it)."""
        if not todo:
            return {}, {}, True
        kept = self._kept(todo, house, round_.anchor)
        try:
            try:
                return await self._settle(round_, todo, kept), {}, True
            except NoSolution as exc:
                log.info("not everything fits: %s", exc)
            fit, why = await self._diagnose(round_, todo)
            left = [p for p in todo if p.need.id in fit]
            if left:
                try:
                    fit = await self._settle(round_, left, kept)
                except PlanStartMoved:
                    raise
                except NO_ANSWER as exc:
                    log.info("the starts of the diagnosis stay: %s", exc)
            return fit, why, True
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
            return kept, {p.need.id: why for p in todo if p.need.id not in kept}, False

    def _kept(
        self, todo: list[Placeable], house: list[ProgramNeed], anchor: datetime
    ) -> dict[str, int]:
        """The starts shown before that are still possible, in steps of this round."""
        kept = {}
        if not self._holds(self.schedule, house):
            return kept
        for place in todo:
            start = self.schedule.starts.get(place.need.id)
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
    ) -> dict[str, int]:
        """All of `todo` placed: as before where that costs hardly more, and where nobody
        could work out what it costs. NoSolution when they do not fit together."""
        best, cost = await round_.solve(todo)
        kept = {i: k for i, k in kept.items() if i in best}
        if all(best[i] == k for i, k in kept.items()):
            return best
        as_before = [p.at(kept[p.need.id]) if p.need.id in kept else p for p in todo]
        try:
            calm, calm_cost = await round_.solve(as_before)
        except PlanStartMoved:
            raise
        except NoSolution as exc:
            log.info("the starts shown before are given up: %s", exc)
            return best
        except NO_ANSWER:
            if len(kept) == len(todo):
                raise
            return best  # else a new machine would get no time at all
        return calm if calm_cost <= cost + self._min_saving else best

    async def _diagnose(
        self, round_: "_Round", todo: list[Placeable]
    ) -> tuple[dict[str, int], dict[str, str]]:
        """One solve in which every open need may be left out. NoSolution: it is not
        about them. More needs count first, then the earlier deadline, then cost."""
        unit = _more_than_they_cost(round_, todo)
        deadlines = sorted({p.need.ready_by for p in todo}, reverse=True)
        fit, _ = await round_.solve(
            [
                p.worth(unit * (len(todo) ** 2 + deadlines.index(p.need.ready_by)))
                for p in todo
            ]
        )
        names = sorted(p.need.device for p in todo if p.need.id in fit)
        names += sorted(q.id for q in round_.committed)
        why = "does not fit" + (f" together with {', '.join(names)}" if names else "")
        return fit, {p.need.id: why for p in todo if p.need.id not in fit}


class _Round:
    """The dry runs of one round: same demands, same forecasts, one budget."""

    def __init__(self, driver, step, anchor, build, until, committed, groups):
        self._driver, self._step, self.anchor = driver, step, anchor
        self._build, self._until = build, until
        self.committed, self.groups = committed, groups

    def build(self, sequences: list[Sequence]) -> tuple[dict, dict]:
        return self._build(sequences, self.groups)

    async def solve(self, places: list[Placeable]) -> tuple[dict[str, int], float]:
        """({need id: first step}, what the house pays). A need that was allowed to stay
        out and did is not in the result."""
        left = self._until - time.monotonic()
        if left <= 1:
            raise TimeoutError("the time for this cycle is spent")
        programs = self.committed + [p.program for p in places]
        payload, mapping = self.build(programs)
        records = await self._driver.dry_run(payload, timeout_s=left)
        found = check_solution(
            records, payload, mapping, programs, self.groups, self._step, self.anchor
        )
        chosen = {
            p.need.id: found[p.need.device] for p in places if p.need.device in found
        }
        return chosen, grid_cost(records, self._step)


def _near(at: datetime, planned: datetime | None) -> datetime:
    """`planned` when it was meant: a cycle, a report and a hand are a little late."""
    return planned if planned and abs(at - planned) <= JUST_NOW else at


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
