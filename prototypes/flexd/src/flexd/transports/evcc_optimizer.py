"""evcc optimizer backend (spike, off by default).

evcc posts its charging problem to `$OPTIMIZER_URI/optimize/charge-schedule` every five
minutes and, at `optimizerAutomatic: full`, executes the answer. This router answers from
flexd's adopted EMHASS plan:

- a car with a goal (`s_goal`) or a forced charge (`p_demand`) becomes the demand
  `evcc-<index>`: a modulating load with evcc's minimum power, E1's choice for cars that
  only charge;
- a car without either gets "no charge". evcc then runs its own PV surplus loop, so the
  open surplus tier needs no EMHASS load;
- a house battery is never planned from evcc's view. Its entry is filled from EMHASS's
  battery columns, so evcc shows the plan that is really followed.

A solve runs only when a car's task changed or the plan is not usable. Every other call is
read from the adopted plan, which flexd renews on its own grid.

Mapping table and what gets lost: docs/roadmap/E2-evcc-optimizer-backend.md.
"""

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from itertools import accumulate

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError, model_validator

from flexd.models import Demand, utcnow
from flexd.registry import OwnershipError, RegistryFull
from flexd.transports import FAILED

log = logging.getLogger(__name__)

SOURCE = "evcc"
EVCC_SLOT_S = 900
# evcc calls every 5 minutes, but not at all once the last car is gone and it has no
# house battery: the demand must age out by itself
DEMAND_TTL = timedelta(minutes=15)
# below this a planned power is solver noise (evcc's own threshold is 50 W)
NOISE_W = 1.0
# a car whose missing energy moves by more than its charging explains has a new task
ENERGY_SLACK_WH = 500.0


class Battery(BaseModel):
    """BatteryConfig of evcc-io/optimizer's openapi.yaml. Unknown fields are ignored:
    evcc adds some with almost every release."""

    s_min: float = Field(ge=0, allow_inf_nan=False)
    s_max: float = Field(ge=0, allow_inf_nan=False)
    s_initial: float = Field(ge=0, allow_inf_nan=False)
    c_min: float = Field(ge=0, allow_inf_nan=False)
    c_max: float = Field(ge=0, allow_inf_nan=False)
    d_max: float = Field(ge=0, allow_inf_nan=False)
    s_capacity: float = Field(default=0, ge=0, allow_inf_nan=False)
    charge_from_grid: bool = False
    discharge_to_grid: bool = False
    # evcc-io/optimizer#373; without it the request's eta_c counts
    eta_c: float | None = Field(default=None, gt=0, le=1)
    p_demand: list[float] | None = None
    s_goal: list[float] | None = None

    @property
    def is_house(self) -> bool:
        # evcc sends no type. Cars never discharge and carry no s_capacity.
        return self.d_max > 0 or self.s_capacity > 0


class TimeSeries(BaseModel):
    dt: list[int] = Field(min_length=1)
    gt: list[float]
    ft: list[float]
    p_N: list[float]
    p_E: list[float]


class OptimizationInput(BaseModel):
    batteries: list[Battery] = Field(min_length=1)
    time_series: TimeSeries
    eta_c: float = Field(default=0.95, gt=0, le=1)

    @model_validator(mode="after")
    def _same_length(self):
        n = len(self.time_series.dt)
        if min(self.time_series.dt) <= 0:
            raise ValueError("dt must be positive")
        series = [getattr(self.time_series, k) for k in ("gt", "ft", "p_N", "p_E")]
        for b in self.batteries:
            series += [s for s in (b.p_demand, b.s_goal) if s]
        if any(len(s) != n for s in series):
            raise ValueError("All time series must have the same length")
        return self


class NoAnswer(Exception):
    """evcc gets an error and falls back to its own planner."""


def slot_edges(dt: list[int], now: datetime) -> list[datetime]:
    """Start of every slot plus the end of the last. The request has no timestamps:
    only its first slot is shortened, and it ends on a quarter hour."""
    first_end = round((now.timestamp() + dt[0]) / EVCC_SLOT_S) * EVCC_SLOT_S
    start = datetime.fromtimestamp(first_end - dt[0], timezone.utc)
    return [start + timedelta(seconds=s) for s in accumulate(dt, initial=0)]


def car_task(car: Battery, edges: list[datetime], eta_c: float) -> dict | None:
    """The Demand fields a car asks for, None when it asks for nothing."""
    if car.c_max <= 0:
        return None
    goals = [i for i, wh in enumerate(car.s_goal or []) if wh > car.s_initial]
    forced = [i for i, wh in enumerate(car.p_demand or []) if wh > 0]
    if goals:
        # the next open goal only; EMHASS gets the later ones once this one is reached
        i = goals[0]
        energy = (car.s_goal[i] - car.s_initial) / eta_c
        task = {"nominal_power_w": car.c_max, "p_min_w": min(car.c_min, car.c_max)}
        task |= {"deadline": edges[i + 1]}
    elif forced:
        # evcc charges anyway (mode now, always charge): the plan has to know about it
        energy = sum(car.p_demand)
        hours = [(b - a).total_seconds() / 3600 for a, b in zip(edges, edges[1:])]
        power = min(car.c_max, max(car.p_demand[i] / hours[i] for i in forced))
        task = {"nominal_power_w": power, "p_min_w": min(car.c_min, power)}
        task |= {"deadline": edges[forced[-1] + 1]}
        if forced[0] > 0:
            task["window_start"] = edges[forced[0]]
    else:
        return None
    return {**task, "energy_target_wh": energy} if energy > 0 else None


def overlap_wh(steps, a: datetime, b: datetime) -> float:
    """Energy in [a, b) of (start, end, watts) steps."""
    total = 0.0
    for start, end, watts in steps:
        seconds = (min(b, end) - max(a, start)).total_seconds()
        if seconds > 0:
            total += watts * seconds / 3600
    return total


class PlanSeries:
    """EMHASS plan columns, read as energy or state on evcc's slots."""

    def __init__(self, records: list[dict], step: timedelta):
        self._records = records
        self._step = step
        self._starts = [datetime.fromisoformat(r["timestamp"]) for r in records]

    def has(self, column: str) -> bool:
        return bool(self._records) and column in self._records[0]

    def wh(self, column: str, a: datetime, b: datetime) -> float:
        """Energy in [a, b); 0 where there is no plan."""
        return overlap_wh(
            (
                (start, start + self._step, float(rec.get(column) or 0))
                for rec, start in zip(self._records, self._starts)
            ),
            a,
            b,
        )

    def state(self, column: str, at: datetime, initial: float) -> float:
        """Linear between step ends: EMHASS states are values at the end of a step."""
        t0, v0 = self._starts[0], initial
        for rec, start in zip(self._records, self._starts):
            t1, v1 = start + self._step, float(rec[column])
            if at <= t1:
                part = max(0.0, (at - t0).total_seconds() / (t1 - t0).total_seconds())
                return v0 + (v1 - v0) * part
            t0, v0 = t1, v1
        return v0

    @property
    def end(self) -> datetime:
        return self._starts[-1] + self._step


def car_result(car: Battery, wh: list[float], eta_c: float) -> dict:
    soc = [min(car.s_initial + e * eta_c, car.s_max) for e in accumulate(wh)]
    return {
        "charging_power": wh,
        "discharging_power": [0.0] * len(wh),
        "state_of_charge": soc,
    }


def house_results(
    houses: list[Battery], series: PlanSeries | None, edges: list[datetime]
) -> list[dict]:
    """EMHASS's battery plan in evcc's shape: pairwise when both sides know the same
    number of batteries, else the total split by capacity. Idle without a plan."""
    slots = list(zip(edges, edges[1:]))
    capacity = [b.s_capacity or b.s_max for b in houses]
    pairs = [
        (f"P_batt_{k}", f"SOC_opt_{k}", 1.0)
        for k in range(len(houses))
        if series and series.has(f"SOC_opt_{k}")
    ]
    if len(pairs) != len(houses) or (series and series.has(f"SOC_opt_{len(houses)}")):
        pairs = [("P_batt", "SOC_opt", c / (sum(capacity) or 1)) for c in capacity]
    results = []
    for b, cap, (power, state, share) in zip(houses, capacity, pairs):
        wh = [series.wh(power, *s) * share if series else 0.0 for s in slots]
        soc = [b.s_initial] * len(slots)
        if series and series.has(state) and cap:
            soc = [cap * series.state(state, e, b.s_initial / cap) for e in edges[1:]]
        results.append(
            {
                "charging_power": [max(0.0, -e) for e in wh],
                "discharging_power": [max(0.0, e) for e in wh],
                "state_of_charge": [max(0.0, s) for s in soc],
            }
        )
    return results


def grid_wh(
    req: OptimizationInput, series: PlanSeries | None, edges: list[datetime]
) -> list[float]:
    """Net import per slot. evcc reads "the car's charge needs no grid" as PV surplus and
    hands the car to its surplus loop, unless it sees a house battery discharging. Without
    a battery entry evcc cannot see that, so the discharge is shown as import."""
    hidden_battery = not any(b.is_house for b in req.batteries)
    ts = req.time_series
    net = []
    for a, b, load, sun in zip(edges, edges[1:], ts.gt, ts.ft):
        if series is None or not series.has("P_grid") or a >= series.end:
            net.append(load - sun)
            continue
        wh = series.wh("P_grid", a, b)
        if hidden_battery:
            wh += max(0.0, series.wh("P_batt", a, b))
        net.append(wh)
    return net


class EvccOptimizer:
    def __init__(self, *, registry, view, scheduler, horizon, clock=utcnow):
        self._registry = registry
        self._view = view
        self._scheduler = scheduler
        self._clock = clock
        self._horizon = horizon  # what EMHASS plans ahead
        self._solved: dict[str, tuple] = {}  # demand id -> the task its slot answers
        # demand id -> (time, missing Wh) of the last answered call
        self._missing: dict[str, tuple[datetime, float]] = {}
        # register, solve and read belong together: a second request in between would
        # change the demand the first one waits for
        self._lock = asyncio.Lock()

    async def answer(self, req: OptimizationInput) -> dict:
        async with self._lock:
            return await self._answer(req)

    async def _answer(self, req: OptimizationInput) -> dict:
        houses = [b for b in req.batteries if b.is_house]
        if any(b.charge_from_grid or b.discharge_to_grid for b in houses):
            raise NoAnswer(
                "evcc can command this house battery; EMHASS is its only controller. "
                "Use a battery meter without batterymode in evcc"
            )
        now = self._clock()
        edges = slot_edges(req.time_series.dt, now)
        tasks = {
            f"{SOURCE}-{i}": task
            for i, b in enumerate(req.batteries)
            if not b.is_house and (task := car_task(b, edges, b.eta_c or req.eta_c))
        }
        missing = {k: t["energy_target_wh"] for k, t in tasks.items()}
        self._leave_for_later(tasks, now)
        self._withdraw_except(set(tasks))
        if self._changed(missing, tasks, now):
            self._solved = {}
        await self._plan(tasks, now)
        self._missing = {k: (now, wh) for k, wh in missing.items()}

        series = None
        if self._view.usable(now=self._clock()):
            series = PlanSeries(self._view.records(), self._view.timestep)
        elif tasks:
            raise NoAnswer("the last EMHASS plan is too old to be used")
        slots = list(zip(edges, edges[1:]))
        house = iter(house_results(houses, series, edges))
        batteries = []
        for i, b in enumerate(req.batteries):
            if b.is_house:
                batteries.append(next(house))
                continue
            wh = [0.0] * len(slots)
            if f"{SOURCE}-{i}" in tasks:
                steps = [s[:3] for s in self._view.intervals(f"{SOURCE}-{i}")]
                wh = [overlap_wh(steps, *s) for s in slots]
                floor = [NOISE_W * dt / 3600 for dt in req.time_series.dt]
                wh = [e if e > f else 0.0 for e, f in zip(wh, floor)]
            batteries.append(car_result(b, wh, b.eta_c or req.eta_c))
        net = grid_wh(req, series, edges)
        imported, exported = [max(0.0, e) for e in net], [max(0.0, -e) for e in net]
        ts = req.time_series
        return {
            "status": "Optimal",
            "objective_value": sum(
                e * pe - i * pn
                for i, e, pn, pe in zip(imported, exported, ts.p_N, ts.p_E)
            ),
            "limit_violations": {
                "grid_import_limit_exceeded": False,
                "grid_export_limit_hit": False,
            },
            "batteries": batteries,
            "grid_import": imported,
            "grid_export": exported,
            "flow_direction": [int(e > 0) for e in exported],
            "grid_import_overshoot": [0.0] * len(net),
            "grid_export_overshoot": [0.0] * len(net),
        }

    def _leave_for_later(self, tasks: dict[str, dict], now: datetime) -> None:
        """A goal after EMHASS's horizon: ask only for what the time after it cannot
        deliver. evcc does the same at the end of its own horizon (applyPlanGoal)."""
        for demand_id, task in list(tasks.items()):
            after = task["deadline"] - (now + self._horizon)
            hours = max(0.0, after.total_seconds() / 3600)
            task["energy_target_wh"] -= task["nominal_power_w"] * hours
            if task["energy_target_wh"] <= 0 or (
                task.get("window_start", now) >= now + self._horizon
            ):
                del tasks[demand_id]

    def _changed(self, missing: dict, tasks: dict, now: datetime) -> bool:
        """The ids are positions: another car can move up to one, and a goal can change
        while its time stays. Both show as energy that charging does not explain."""
        for demand_id, task in tasks.items():
            if demand_id not in self._missing:
                continue
            then, before = self._missing[demand_id]
            charged = task["nominal_power_w"] * (now - then).total_seconds() / 3600
            moved = before - missing[demand_id]
            if not -ENERGY_SLACK_WH <= moved <= charged + ENERGY_SLACK_WH:
                return True
        return False

    def _withdraw_except(self, keep: set[str]) -> None:
        gone = [
            d.id
            for d in self._registry.list_active(now=self._clock())
            if d.source == SOURCE and d.id not in keep
        ]
        for demand_id in gone:
            self._withdraw(demand_id)
        if gone:
            self._scheduler.notify_change()

    def _withdraw(self, demand_id: str) -> None:
        self._solved.pop(demand_id, None)
        self._registry.delete(demand_id, source=SOURCE)
        self._scheduler.notify_off(demand_id)

    async def _plan(self, tasks: dict[str, dict], now: datetime) -> None:
        """Register the tasks; return only when the adopted plan answers all of them."""
        if not tasks:
            return
        wanted = {}
        try:
            for demand_id, task in tasks.items():
                demand = self._registry.upsert(
                    Demand(
                        id=demand_id,
                        source=SOURCE,
                        type="ev",
                        modulating=True,
                        expires_at=now + DEMAND_TTL,
                        **task,
                    ),
                    now=now,
                )
                # the energy shrinks with every call while the car charges: no new task
                wanted[demand_id] = (
                    demand.revision,
                    demand.deadline,
                    demand.window_start,
                    round(demand.nominal_power_w),
                    round(demand.p_min_w),
                )
        except (OwnershipError, RegistryFull) as exc:
            raise NoAnswer(str(exc)) from exc
        answered = (
            wanted == self._solved
            and self._view.usable(now)
            and set(wanted) <= self._view.mapped_ids()
        )
        if answered and self._scheduler.last_result == "ok":
            return
        result = await self._scheduler.run_once()
        if result == "ok" and set(wanted) <= self._view.mapped_ids():
            self._solved = wanted
            return
        if answered and result in FAILED:
            return  # the plan before solved exactly these tasks; same rule everywhere
        self._solved = {}
        if result == "rejected":
            # one impossible car must not cost the rest of the house its plan
            for demand_id in tasks:
                self._withdraw(demand_id)
            self._scheduler.notify_change()
        reason = self._scheduler.last_reason
        raise NoAnswer(f"no EMHASS plan: {result}" + (f" ({reason})" if reason else ""))


def create_evcc_router(
    *, registry, view, scheduler, horizon: timedelta, clock=utcnow
) -> APIRouter:
    router = APIRouter()
    optimizer = EvccOptimizer(
        registry=registry,
        view=view,
        scheduler=scheduler,
        horizon=horizon,
        clock=clock,
    )

    @router.post("/optimize/charge-schedule")
    async def charge_schedule(request: Request):
        try:
            req = OptimizationInput.model_validate(json.loads(await request.body()))
        except ValidationError as exc:
            details = {
                ".".join(map(str, e["loc"])) or "request": e["msg"]
                for e in exc.errors(include_input=False, include_url=False)
            }
            return JSONResponse(
                {"message": "Input payload validation failed", "details": details}, 400
            )
        except ValueError:
            return JSONResponse({"message": "body is not valid JSON"}, 400)
        try:
            return await optimizer.answer(req)
        except NoAnswer as exc:
            log.warning("evcc optimizer: %s", exc)
            return JSONResponse({"message": str(exc)}, 500)

    return router
