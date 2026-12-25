"""Fold active demands into one EMHASS runtimeparams payload.

Key names verified against upstream/src/emhass/utils.py treat_runtimeparams.
Emits canonical long-name runtime keys (associations.csv col 2); legacy
aliases are blocked from extra_runtime_params so neither spelling can
override flexd.

How the Demand fields reach EMHASS: modulating -> treat_deferrable_load_as_semi_cont
(inverted); p_min_w -> minimum_power_of_deferrable_loads for modulating demands (the
others draw nominal power or nothing); interruptible=False ->
set_deferrable_load_single_constant; current_power_w -> def_current_power while the
window is open. The two keys for p_min_w and interruptible are only sent when a demand
uses them. flexibility and priority have no counterpart; the model refuses them.

Energy is always expressed as operating_hours_of_each_deferrable_load.
operating_timesteps_of_each_deferrable_load is NEVER sent: EMHASS (v0.18.6 to v0.21.0,
optimization.py, "Pad deferrable load lists") zeroes the hours of EVERY
load as soon as that key is present, so a mixed payload would strip a
modulating load of its fractional-hour energy (e2e against v0.18.6,
2026-10-17). Non-modulating loads get hours that are whole multiples of the
step, which with treat_deferrable_load_as_semi_cont=True is exactly the
whole-slot energy EMHASS can satisfy. The key stays in
FLEXD_CANONICAL_KEYS so extra_runtime_params cannot smuggle it in.

Note: extra values are passed by reference into the payload; callers must
not mutate the returned payload.
"""

import logging
import math
from collections.abc import Sequence as Many
from dataclasses import dataclass
from datetime import datetime, timezone

from flexd.fixed_loads import (
    APPENDED,
    CHECKED_ONLY,
    PER_LOAD_KEYS,
    fixed_lists,
)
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
}

FLEXD_LEGACY_ALIASES = {
    # legacy aliases (associations.csv col 1) — blocked so extra can't smuggle either spelling
    "num_def_loads",
    "P_deferrable_nom",
    "def_total_hours",
    "def_start_timestep",
    "def_end_timestep",
    "treat_def_as_semi_cont",
}


def grid_anchor(now: datetime, timestep_min: int, ts_round: str) -> datetime:
    """First optimization step as EMHASS computes it (utils.get_forecast_start):
    nearest = closest step on the UTC clock, ties to even; first = floor; last = ceil.
    flexd requires timestep_min to divide 60 and a UTC offset that is a multiple of
    the step, which makes UTC alignment equal to EMHASS's wall-clock alignment.
    Known limit: a request that crosses a rounding boundary between flexd's `now`
    and EMHASS's receipt can still shift one slot; the scheduler fires on the grid."""
    if ts_round not in ("nearest", "first", "last"):
        raise ValueError(f"ts_round must be nearest, first or last, got {ts_round!r}")
    step = timestep_min * 60
    epoch = int(now.timestamp())  # whole seconds, like upstream's floor("s")
    q, r = divmod(epoch, step)
    if ts_round == "first" or r == 0:
        anchored = q * step
    elif ts_round == "last":
        anchored = (q + 1) * step
    elif r * 2 < step:  # nearest
        anchored = q * step
    elif r * 2 > step:
        anchored = (q + 1) * step
    else:  # exact tie: to the even multiple, as pandas round() does
        anchored = (q if q % 2 == 0 else q + 1) * step
    return datetime.fromtimestamp(anchored, tz=timezone.utc)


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


@dataclass(frozen=True)
class Sequence:
    """A program in a request: its powers per step and its window, in steps of the plan.
    A window of exactly its length holds it in place."""

    id: str  # the device, for the power groups
    powers: tuple[float, ...]
    start: int
    end: int
    blocked: frozenset[int] = frozenset()  # steps of the window it must not touch
    reward: float = 0.0  # above 0: may be left out, at the price of this reward


@dataclass(frozen=True)
class PowerGroup:
    """Members (device or demand ids) that together stay below `max_power_w`, given once
    or for every step."""

    id: str
    max_power_w: float | tuple[float, ...]
    members: frozenset[str]

    def is_exceeded(self, watts: float, step: int = 0) -> bool:
        limit = self.max_power_w
        limit = limit[step] if isinstance(limit, tuple) else limit
        return watts > limit + max(1.0, 0.001 * limit)


def pin_fits(pin: float, total: float, least: float, most: float) -> bool:
    """Can a modulating load draw `pin` Wh in step 0 and still reach exactly `total`?
    The rest has to be 0, or at least one step at minimum power, and at most what the
    other steps hold. Otherwise EMHASS's pin and its energy equality have no solution."""
    rest = total - pin
    if pin < least:
        return False
    return abs(rest) < 1e-6 or least <= rest <= most + 1e-6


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
    the demands follow behind, then the programs (`sequences`). The mapping names demands
    only; sequence i is slot fixed_loads + len(demands) + i. Nothing is published for the
    others.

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

    # step 0 sits where EMHASS will put it, not at the raw `now` (plan review finding 3)
    anchor = grid_anchor(now, timestep_min, ts_round)
    step_h = timestep_min / 60

    def to_step(dt: datetime) -> int:
        return math.ceil((dt - anchor).total_seconds() / 60 / timestep_min)

    mapping: dict = {}
    nominal, op_hours, semi_cont, starts, ends, currents = ([], [], [], [], [], [])
    min_power, one_block, running_block = [], [], []
    for slot, d in enumerate(ordered, start=fixed_loads):
        # END uses floor: never run past the deadline (ceil overshot by up to
        # one step). START keeps ceil (to_step): never start before window_start.
        end_raw = math.floor((d.deadline - anchor).total_seconds() / 60 / timestep_min)
        clamped = end_raw > horizon_steps
        # A deadline inside the first step leaves no whole slot before it: unschedulable,
        # not a stretched slot that would run past the deadline (Codex 2026-10-17 f.1).
        end_step = min(max(end_raw, 0), horizon_steps)
        start_step = (
            0
            if d.window_start is None
            else min(max(to_step(d.window_start), 0), horizon_steps)
        )
        unschedulable = end_step <= start_step
        truncated = False
        if unschedulable:
            # deadline expired or window degenerate: hours 0 deactivates the load
            # upstream (no energy constraint, power pinned to zero); slot numbering
            # stays stable.
            hours = 0.0
        else:
            capacity_steps = end_step - start_step
            capacity_h = capacity_steps * step_h
            wanted_h = d.energy_target_wh / d.nominal_power_w  # inf for subnormal power
            truncated = wanted_h > capacity_h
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
                # continuous power: fractional hours are reachable
                if not math.isfinite(wanted_h):
                    hours = math.floor(capacity_h * 100) / 100
                else:
                    # cap unconditionally: round(wanted) may exceed a non-2dp capacity
                    # even when not truncated
                    hours = min(round(wanted_h, 2), math.floor(capacity_h * 100) / 100)
                if hours < 0.01:
                    hours = 0.01  # never round a real demand to zero (silent vanish)
            else:
                # semi-continuous: energy is only reachable in whole slots at nominal power.
                # Round UP (over-deliver by < 1 slot), cap to the window, express the
                # result as hours (steps * step_h); the module docstring says why the
                # timesteps key is never sent. Guard the quotient: a subnormal
                # nominal_power_w makes wanted_h inf (plan review finding 4).
                if not math.isfinite(wanted_h) or wanted_h / step_h >= capacity_steps:
                    steps = capacity_steps
                else:
                    steps = max(1, math.ceil(wanted_h / step_h - 1e-9))
                hours = steps * step_h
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
        runs_now = now_w > 0 and start_step == 0 and not unschedulable
        fits = not d.modulating or pin_fits(
            now_w * step_h,
            hours * d.nominal_power_w,
            d.p_min_w * step_h,
            (end_step - start_step - 1) * d.nominal_power_w * step_h,
        )
        currents.append(now_w if runs_now and fits else 0)
        # EMHASS keeps a running block in place by its state, not by its power
        running_block.append(runs_now and not d.interruptible)
        mapping[d.id] = {
            "slot": slot,
            "clamped": clamped,
            "truncated": truncated,
            "unschedulable": unschedulable,
            # read-back accrual scales P_deferrable by this (nominal-equivalent hours)
            "nominal_power_w": d.nominal_power_w,
            # what the device can run at besides 0: a plan below it is no plan for it
            "min_power_w": d.p_min_w if d.modulating else d.nominal_power_w,
            "anchor": anchor.isoformat(),
            # the registry run this slot was solved for: a demand whose revision is
            # newer is a different run (deleted and registered again during the
            # solve) and must read as pending until the next adoption (#1 Lows,
            # Codex 2026-10-17 finding 2)
            "revision": d.revision,
        }

    for seq in sequences:
        nominal.append(list(seq.powers))
        op_hours.append(len(seq.powers) * step_h)  # not read: the list says it all
        semi_cont.append(True)
        min_power.append(0)
        one_block.append(False)
        running_block.append(False)
        starts.append(seq.start)
        ends.append(seq.end)
        currents.append(0)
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
    _add_sequence_lists(payload, sequences, fixed_loads + len(ordered), horizon_steps)
    slots = [*(d.id for d in ordered), *(q.id for q in sequences)]
    limits = [
        {
            "names": [
                f"deferrable{k}"
                for k, member in enumerate(slots, start=fixed_loads)
                if member in g.members
            ],
            "max_power": list(g.max_power_w)
            if isinstance(g.max_power_w, tuple)
            else g.max_power_w,
        }
        for g in groups
    ]
    limits = [g for g in limits if g["names"]]
    if limits:
        own = payload.get("deferrable_load_groups") or []
        payload["deferrable_load_groups"] = [*own, *limits]
    return payload, mapping


def _add_sequence_lists(
    payload: dict, sequences: Many[Sequence], before: int, horizon_steps: int
) -> None:
    """Lists only programs need, at full length. A program that has to run carries no
    reward and no startup penalty: the first would make it optional, the second makes
    EMHASS v0.21.0 fail on a sequence (davidusb-geek/emhass#1507)."""
    if not sequences:
        return

    def append(key: str, neutral, tail: list) -> None:
        payload[key] = (payload.get(key) or [neutral] * before)[:before] + tail

    append("deferrable_load_max_cost", 0, [q.reward for q in sequences])
    append("set_deferrable_startup_penalty", 0, [0] * len(sequences))
    if any(q.reward for q in sequences):
        # the default gap of 1 % would let EMHASS leave out a program that fits
        payload["lp_solver_mip_rel_gap"] = 0
        # "self-consumption" weighs an import a thousand times, more than any reward
        payload["costfun"] = "profit"
    if any(q.blocked for q in sequences):
        masks = [
            [int(k not in q.blocked) for k in range(horizon_steps)]
            if q.blocked
            else None
            for q in sequences
        ]
        append("def_availability", None, masks)
