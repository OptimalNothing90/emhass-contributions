"""Demands and programs as one EMHASS runtimeparams payload.

Energy is always sent as operating hours: operating_timesteps_of_each_deferrable_load in a
request makes EMHASS (v0.18.6 to v0.21.0) set the hours of every load to zero. A load that
switches gets whole steps. The older names of the keys flexd sets are blocked too, so that
extra_runtime_params cannot override flexd. Extra values are passed by reference: do not
change the payload.
"""

import logging
import math
from collections.abc import Sequence as Many
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from flexd.fixed_loads import (
    APPENDED,
    CHECKED_ONLY,
    LEGACY_NAMES,
    PER_LOAD_KEYS,
    fixed_lists,
)
from flexd.localtime import is_quiet
from flexd.models import Demand

log = logging.getLogger(__name__)

FLEXD_CANONICAL_KEYS = {
    # canonical long names (what flexd emits)
    "number_of_deferrable_loads",
    "nominal_power_of_deferrable_loads",
    "operating_hours_of_each_deferrable_load",
    "operating_timesteps_of_each_deferrable_load",
    "treat_deferrable_load_as_semi_cont",
    "start_timesteps_of_each_deferrable_load",
    "end_timesteps_of_each_deferrable_load",
    "def_current_power",
    "prediction_horizon",
    # a shortened first step moves every boundary after it off flexd's grid
    "first_time_step_effective_time",
    "first_time_step_elapsed_import",
    # by position, and which demand has which is flexd's business (of fixed loads it is
    # taken over: flexd.fixed_loads)
    "def_availability",
}

FLEXD_LEGACY_ALIASES = {
    "num_def_loads",
    *(old for old, new in LEGACY_NAMES.items() if new in FLEXD_CANONICAL_KEYS),
}


def grid_anchor(now: datetime, timestep_min: int, ts_round: str) -> datetime:
    """The first step as EMHASS computes it (utils.get_forecast_start). Steps on the UTC
    clock equal those on EMHASS's wall clock, because timestep_min divides an hour and
    UTC offsets are multiples of it."""
    step = timestep_min * 60
    epoch = int(now.timestamp())  # whole seconds, like EMHASS
    count = {
        "first": epoch // step,
        "last": -(-epoch // step),
        "nearest": round(epoch / step),  # a tie goes to the even one, as in pandas
    }[ts_round]
    return datetime.fromtimestamp(count * step, tz=UTC)


def reachable_wh(
    wanted: float, p_min: float, p_max: float, step_h: float, steps: int
) -> float:
    """`wanted`, moved to what a load drawing either nothing or p_min..p_max can take
    in at most `steps` steps. EMHASS treats the energy as an equality, so an unreachable
    amount (less than one step at p_min, or more than the window holds) makes the plan
    for the whole house infeasible (audits/2026-12-22-ev-model-choice.md, d and h).
    Rounds up: a rest rounded away would leave the goal unmet, while a consumer that
    reports its remaining energy stops by itself when it is done."""
    wanted = min(wanted, steps * p_max * step_h)
    k = max(1, math.ceil(wanted / (p_max * step_h) - 1e-9))
    return max(wanted, k * p_min * step_h)


# what EMHASS v0.21.0 takes in one request (utils.MAX_DEFERRABLE_LOADS, MAX_LOAD_STEPS)
MAX_LOADS = 100
MAX_LOAD_STEPS = 100_000


# EMHASS's windows, masks and limits look at power, so a phase without power could end up
# in a quiet window. Every step of a program is sent with at least this.
FLOOR_W = 1.0


@dataclass(frozen=True)
class Sequence:
    """A program in a request: its powers per step and the steps it may begin at. One
    step holds it in place."""

    id: str  # the device, for the power groups
    powers: tuple[float, ...]
    starts: tuple[int, ...]  # ascending
    reward: float = 0.0  # above 0: may be left out, at the price of this reward

    @property
    def sent(self) -> list[float]:
        return [max(FLOOR_W, w) for w in self.powers]

    @property
    def end(self) -> int:
        return self.starts[-1] + len(self.powers)

    @property
    def _free(self) -> set[int]:
        """The steps it may run in."""
        return {k + i for k in self.starts for i in range(len(self.powers))}

    def mask(self, steps: int) -> list[int] | None:
        """1 where it may run. None when nothing in its window is forbidden."""
        free = self._free
        if len(free) == self.end - self.starts[0]:
            return None
        return [int(k in free) for k in range(steps)]

    @property
    def as_sent(self) -> "Sequence":
        """With every start that its window and mask let through: they know where it may
        run, and not where it may end."""
        free = self._free
        span = range(self.starts[0], self.starts[-1] + 1)
        runs = (range(k, k + len(self.powers)) for k in span)
        return replace(self, starts=tuple(r[0] for r in runs if free.issuperset(r)))


@dataclass(frozen=True)
class PowerGroup:
    """Members (device or demand ids) that together stay below `max_power_w`, given once
    or for every step, or that run one at a time (devices): from its start to its end,
    because with FLOOR_W a phase without power counts too."""

    id: str
    max_power_w: float | tuple[float, ...] | None
    members: frozenset[str]
    one_at_a_time: bool = False

    def with_floor(self, sequences: Many[Sequence]) -> "PowerGroup":
        """The watts of FLOOR_W are not real and must not break a tight limit."""
        extra = FLOOR_W * sum(q.id in self.members for q in sequences)
        limit = self.max_power_w
        if limit is None:
            return self
        if isinstance(limit, tuple):
            return replace(self, max_power_w=tuple(w + extra for w in limit))
        return replace(self, max_power_w=limit + extra)

    def leaves(self, course: list[float], least: float, runs: Many[Sequence]) -> list:
        """A course that gives way to the `runs` that have no other time; below `least` it
        waits."""
        left = list(course)
        for k in range(len(left)):
            limit = self.max_power_w
            if limit is None or not left[k]:
                continue
            limit = limit[k] if isinstance(limit, tuple) else limit
            for run in runs:
                since = k - run.starts[0]
                if run.id in self.members and len(run.starts) == 1:
                    limit -= run.powers[since] if 0 <= since < len(run.powers) else 0.0
            left[k] = min(left[k], limit) if limit >= max(least, 1.0) else 0.0
        return left

    def is_exceeded(self, watts: float, step: int = 0) -> bool:
        limit = self.max_power_w
        if limit is None:
            return False
        limit = limit[step] if isinstance(limit, tuple) else limit
        return watts > limit + max(1.0, 0.001 * limit)


PIN_SLACK_WH = 5.0  # what is missing by rounding only


def pin_that_fits(pin: float, total: float, least: float, most: float) -> float:
    """`pin` when a modulating load can draw so many Wh in step 0 and still reach exactly
    `total`, moved a little where only rounding is in the way; else 0. The rest has to be
    0, or at least one step at minimum power, and at most what the other steps hold.
    Otherwise EMHASS's pin and its energy equality have no solution."""
    rest, rests = total - pin, [0.0]
    if most >= least:
        rests.append(max(least, min(rest, most)))
    for possible in rests:
        if abs(rest - possible) <= PIN_SLACK_WH and total - possible >= least:
            return total - possible
    return 0.0


def build_runtimeparams(
    demands: list[Demand],
    *,
    now: datetime,
    extra: dict,
    timestep_min: int,
    horizon_steps: int,
    ts_round: str = "nearest",
    fixed_loads: int = 0,
    sequences: Many[Sequence] = (),
    groups: Many[PowerGroup] = (),
) -> tuple[dict, dict]:
    """Returns (payload, mapping).

    With `fixed_loads` the first slots belong to loads flexd does not manage: `extra`
    holds their per-load lists (flexd.fixed_loads; ValueError when they do not fit) and
    the demands follow behind, then the programs (`sequences`). The mapping names
    demands only; sequence i is slot fixed_loads + len(demands) + i. Nothing is
    published for the others.

    mapping: demand id -> {slot, clamped, truncated, unschedulable, nominal_power_w,
    anchor, revision}. `anchor` is the ISO instant of step 0 (the same for every
    demand) so a plan can be checked against absolute times.
    """
    ordered = sorted(demands, key=lambda d: d.id)
    payload: dict = {}
    fixed: dict = {}
    if fixed_loads:
        fixed = fixed_lists(extra, fixed_loads)
        extra = {k: v for k, v in extra.items() if k not in PER_LOAD_KEYS}
    for key, value in extra.items():
        if key in FLEXD_CANONICAL_KEYS:
            log.warning("runtime param %r conflicts with flexd; flexd wins", key)
            continue
        if key in FLEXD_LEGACY_ALIASES:
            log.warning("runtime param %r is a legacy alias; blocked", key)
            continue
        payload[key] = value

    # step 0 sits where EMHASS will put it, not at the raw `now`
    anchor = grid_anchor(now, timestep_min, ts_round)
    step_h = timestep_min / 60
    step = timedelta(minutes=timestep_min)

    def to_step(dt: datetime) -> int:
        return math.ceil((dt - anchor).total_seconds() / 60 / timestep_min)

    mapping: dict = {}
    nominal, op_hours, semi_cont, starts, ends, currents = ([], [], [], [], [], [])
    min_power, one_block, running_block, masks = [], [], [], []

    def add_course(powers: list[float], start: int, end: int) -> None:
        """A load whose power EMHASS does not choose."""
        nominal.append(powers)
        op_hours.append(len(powers) * step_h)  # not read: the list says it all
        semi_cont.append(True)
        min_power.append(0)
        one_block.append(False)
        running_block.append(False)
        starts.append(start)
        ends.append(end)
        currents.append(0)

    courses: dict[str, list[float]] = {}
    for d in sorted(ordered, key=lambda d: d.reserve_of is not None):
        course = d.course_from(anchor, step, horizon_steps)
        if d.reserve_of:  # after all that somebody has given
            given = [Sequence(i, tuple(c), (0,)) for i, c in courses.items() if c]
            for group in groups:
                if d.id in group.members:
                    course = group.leaves(course, d.p_min_w, [*sequences, *given])
        courses[d.id] = course

    for slot, d in enumerate(ordered, start=fixed_loads):
        # rounded into the window: never past the deadline, never before it opens
        end_raw = math.floor((d.deadline - anchor).total_seconds() / 60 / timestep_min)
        clamped = end_raw > horizon_steps
        # A deadline inside the first step leaves no whole slot before it:
        # unschedulable, not a stretched slot that would run past the deadline.
        end_step = min(max(end_raw, 0), horizon_steps)
        start_step = (
            0
            if d.window_start is None
            else min(max(to_step(d.window_start), 0), horizon_steps)
        )
        course = courses[d.id]
        while course and not course[-1]:  # it ends with power: only one place fits
            course.pop()
        free = [
            not is_quiet(d.quiet, anchor + k * step, anchor + (k + 1) * step)
            for k in range(horizon_steps)
        ]
        masks.append(None if all(free) else [int(f) for f in free])
        capacity_steps = sum(free[start_step:end_step])
        unschedulable = not course and (d.course_w is not None or not capacity_steps)
        truncated = (
            not (course or unschedulable)
            and d.energy_target_wh / d.nominal_power_w  # inf for subnormal power
            > capacity_steps * step_h
        )
        mapping[d.id] = {
            "slot": slot,
            "clamped": clamped,
            "truncated": truncated,
            "unschedulable": unschedulable,
            # read-back accrual scales P_deferrable by this (nominal-equivalent hours)
            "nominal_power_w": d.nominal_power_w,
            # what the device can run at besides 0: a plan below it is no plan for it
            "min_power_w": d.lowest_w,
            "anchor": anchor.isoformat(),
            # the registry run this slot was solved for: a demand whose revision is
            # newer is a different run (deleted and registered again during the
            # solve) and must read as pending until the next adoption
            "revision": d.revision,
            "goal": d.goal,
        }
        if course:
            add_course(course, 0, len(course))
            continue
        if unschedulable:
            # deadline expired or window degenerate: hours 0 deactivates the load
            # upstream (no energy constraint, power pinned to zero); slot numbering
            # stays stable.
            hours = 0.0
        else:
            capacity_h = capacity_steps * step_h
            wanted_h = d.energy_target_wh / d.nominal_power_w
            if d.modulating and d.p_min_w > 0:
                # not rounded to 2 digits: that could fall below one step at p_min_w
                hours = (
                    reachable_wh(
                        d.energy_target_wh,
                        d.p_min_w,
                        d.nominal_power_w,
                        step_h,
                        capacity_steps,
                    )
                    / d.nominal_power_w
                )
            elif d.modulating:
                # any power: fractions of an hour are reachable, a real demand is never
                # rounded away
                most = math.floor(capacity_h * 100) / 100
                hours = max(0.01, min(round(wanted_h, 2), most))
            else:
                # whole steps at nominal power, rounded up: less than one too many
                wanted_steps = min(wanted_h / step_h, capacity_steps)
                hours = max(1, math.ceil(wanted_steps - 1e-9)) * step_h
        nominal.append(d.nominal_power_w)
        op_hours.append(hours)
        semi_cont.append(not d.modulating)
        min_power.append(d.p_min_w if d.modulating else 0)
        one_block.append(not d.interruptible)
        starts.append(start_step)
        ends.append(end_step)
        # a deactivated load must be allowed to turn off — pinning it would conflict
        # with hours=0 and make the model infeasible
        # EMHASS opens the window at step 0 for a pinned load: before the window opens
        # the pin would start the device early, and above nominal or below the minimum
        # power it has no solution
        now_w = min(d.current_power_w, d.nominal_power_w)
        runs_now = now_w > 0 and start_step == 0 and free[0] and not unschedulable
        if d.modulating and runs_now:
            pinned_wh = pin_that_fits(
                now_w * step_h,
                hours * d.nominal_power_w,
                d.p_min_w * step_h,
                (capacity_steps - 1) * d.nominal_power_w * step_h,
            )
            now_w = min(pinned_wh / step_h, d.nominal_power_w)
        currents.append(now_w if runs_now else 0)
        # EMHASS keeps a running block in place by its state, not by its power
        running_block.append(runs_now and not d.interruptible)

    for seq in sequences:
        add_course(seq.sent, seq.starts[0], seq.end)
    count = fixed_loads + len(nominal)
    # EMHASS counts them itself when flexd is not told of any
    in_use = payload.get("set_use_battery", True)
    batteries = payload.get("number_of_batteries", 0) if in_use else 0
    if count > MAX_LOADS or (count + batteries) * horizon_steps > MAX_LOAD_STEPS:
        raise ValueError(
            f"{count} loads over {horizon_steps} steps are more than EMHASS takes "
            f"({MAX_LOADS} loads, {MAX_LOAD_STEPS} load and battery steps)"
        )

    payload.update(
        {
            "number_of_deferrable_loads": count,
            "nominal_power_of_deferrable_loads": nominal,
            "operating_hours_of_each_deferrable_load": op_hours,
            "treat_deferrable_load_as_semi_cont": semi_cont,
            "start_timesteps_of_each_deferrable_load": starts,
            "end_timesteps_of_each_deferrable_load": ends,
            "def_current_power": currents,
            "prediction_horizon": horizon_steps,
        }
    )
    if any(min_power):
        payload["minimum_power_of_deferrable_loads"] = min_power
    if any(one_block):
        payload["set_deferrable_load_single_constant"] = one_block
    if any(running_block):
        payload["def_current_state"] = running_block
    if fixed_loads:
        # a topology saved in EMHASS would replace all loads or add its own behind them
        payload["heat_topology"] = {}
        # and a saved group may name a number that is a demand's now
        payload.setdefault("deferrable_load_groups", [])
        for key, value in fixed.items():
            if key in CHECKED_ONLY:
                payload[key] = value
            else:
                payload[key] = value + payload.get(
                    key, [APPENDED.get(key)] * len(nominal)
                )
    if any(isinstance(n, list) for n in nominal):
        _add_sequence_lists(payload, sequences, fixed_loads + len(ordered))
    masks += [q.mask(horizon_steps) for q in sequences]
    if any(masks):
        given = payload.get("def_availability") or [None] * fixed_loads
        payload["def_availability"] = given[:fixed_loads] + masks
    slots = [*(d.id for d in ordered), *(q.id for q in sequences)]
    limits = []
    for group in groups:
        names = [
            f"deferrable{k}"
            for k, member in enumerate(slots, start=fixed_loads)
            if member in group.members
        ]
        limit = group.with_floor(sequences).max_power_w
        if names and limit is not None:
            limit = list(limit) if isinstance(limit, tuple) else limit
            limits.append({"names": names, "max_power": limit})
        machines = [
            f"deferrable{k}"
            for k, seq in enumerate(sequences, start=fixed_loads + len(ordered))
            if group.one_at_a_time and seq.id in group.members
        ]
        if len(machines) > 1:
            limits.append({"names": machines, "mutual_exclusion": True})
    if limits:
        own = payload.get("deferrable_load_groups") or []
        payload["deferrable_load_groups"] = [*own, *limits]
    return payload, mapping


def _add_sequence_lists(payload: dict, sequences: Many[Sequence], before: int) -> None:
    """Lists only programs need, at full length. A program that has to run carries no
    reward and no startup penalty: the first would make it optional, the second makes
    EMHASS v0.21.0 fail on a sequence (davidusb-geek/emhass#1507)."""

    def append(key: str, neutral, tail: list) -> None:
        payload[key] = (payload.get(key) or [neutral] * before)[:before] + tail

    append("deferrable_load_max_cost", 0, [q.reward for q in sequences])
    append("set_deferrable_startup_penalty", 0, [0] * len(sequences))
    if any(q.reward for q in sequences):
        # the default gap of 1 % would let EMHASS leave out a program that fits
        payload["lp_solver_mip_rel_gap"] = 0
        # "self-consumption" weighs an import a thousand times, more than any reward
        payload["costfun"] = "profit"
