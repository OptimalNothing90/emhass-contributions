"""flexd as evcc's optimizer (off by default; docs/evcc.md).

evcc posts its charging problem to `$OPTIMIZER_URI/optimize/charge-schedule` every five
minutes and, at `optimizerAutomatic: full`, executes the answer. This router answers from
flexd's adopted EMHASS plan:

- what evcc charges anyway (`p_demand`: mode now, always charge) becomes the demand
  `evcc-<index>-forced` with a fixed course: EMHASS plans around it;
- a goal (`s_goal`) becomes the demand `evcc-<index>` for the energy that is still missing
  then, a modulating load with evcc's minimum power;
- a car without either gets "no charge". evcc then runs its own PV surplus loop, so the
  open surplus tier needs no EMHASS load;
- a house battery is never planned from evcc's view. Its entry is filled from EMHASS's
  battery columns, so evcc shows the plan that is really followed. When evcc could command
  one, there is no answer: a battery has one controller.

A solve runs only when a car's task changed or the plan is not usable. Every other call is
read from the adopted plan, which flexd renews on its own grid.

Mapping table and what gets lost: audits/2026-12-22-evcc-optimizer-backend.md.
"""

import asyncio
import contextlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from itertools import accumulate, groupby, islice, zip_longest
from typing import Annotated

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError, model_validator

from flexd.actions import FAILED, Actions
from flexd.cars import EVCC as SOURCE
from flexd.cars import FORCED
from flexd.config import without_secrets
from flexd.errors import Refused, Unknown
from flexd.models import MAX_ENERGY_WH, Demand, is_number, plain
from flexd.plan_check import OFF_BELOW_W
from flexd.plan_view import overlap_wh
from flexd.scheduler import Outdated

log = logging.getLogger(__name__)

EVCC_SLOT_S = 900
EVCC_SLOT = timedelta(seconds=EVCC_SLOT_S)
# evcc calls every 5 minutes, every 15 while it only watches (automatic control off), and
# not at all once the last car is gone and it has no house battery: the demand must age
# out by itself, but not between two calls
DEMAND_TTL = timedelta(minutes=20)
PRICE_SLACK = 0.02
COMMANDED = (
    "evcc can command the house battery {}; EMHASS is its only controller. Switch evcc's "
    "automatic control off, or use a battery meter without batterymode in evcc"
)
# a car whose missing energy moves by more than its charging explains has a new task
ENERGY_SLACK_WH = 500.0
# a course that differs by more than this in a slot is another one
COURSE_SLACK_W = 500.0


# evcc plans some days in quarter hours for a handful of batteries
MAX_SLOTS, MAX_BATTERIES, MAX_HORIZON = 1000, 20, timedelta(days=14)
MAX_STATE_BYTES = 5_000_000  # of /api/state; a large house has some 100 kB
Value = Annotated[
    float, Field(ge=-MAX_ENERGY_WH, le=MAX_ENERGY_WH, allow_inf_nan=False)
]
Series = Annotated[list[Value], Field(max_length=MAX_SLOTS)]
Amount = Annotated[float, Field(ge=0, le=MAX_ENERGY_WH, allow_inf_nan=False)]


class Battery(BaseModel):
    """BatteryConfig of evcc-io/optimizer's openapi.yaml. Unknown fields are ignored:
    evcc adds some with almost every release."""

    s_min: Amount
    s_max: Amount
    s_initial: Amount
    c_min: Amount
    c_max: Amount
    d_max: Amount
    s_capacity: Amount = 0
    charge_from_grid: bool = False
    discharge_to_grid: bool = False
    # evcc-io/optimizer#373; without it the request's eta_c counts
    eta_c: float | None = Field(default=None, gt=0, le=1)
    p_demand: Series | None = None
    s_goal: Series | None = None

    @property
    def is_house(self) -> bool:
        # evcc sends no type. Cars never discharge and carry no s_capacity.
        return self.d_max > 0 or self.s_capacity > 0


class TimeSeries(BaseModel):
    dt: list[int] = Field(min_length=1, max_length=MAX_SLOTS)
    gt: Series
    ft: Series
    p_N: Series
    p_E: Series


class OptimizationInput(BaseModel):
    batteries: list[Battery] = Field(min_length=1, max_length=MAX_BATTERIES)
    time_series: TimeSeries
    eta_c: float = Field(default=0.95, gt=0, le=1)

    @model_validator(mode="after")
    def _same_length(self):
        n = len(self.time_series.dt)
        if min(self.time_series.dt) <= 0:
            raise ValueError("dt must be positive")
        if sum(self.time_series.dt) > MAX_HORIZON.total_seconds():
            raise ValueError(f"at most {MAX_HORIZON.days} days ahead")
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


def forced_watts(car: Battery, edges: list[datetime]) -> list[float]:
    """What the car charges per slot whatever anybody plans."""
    given = car.p_demand or [0.0] * (len(edges) - 1)
    return [
        wh / ((b - a) / timedelta(hours=1)) for wh, a, b in zip(given, edges, edges[1:])
    ]


def forced_task(car: Battery, edges: list[datetime]) -> dict | None:
    """The Demand fields of that."""
    watts = forced_watts(car, edges)
    while watts and watts[-1] < OFF_BELOW_W:
        watts.pop()
    if not watts:
        return None
    return {
        "course_w": watts,
        "nominal_power_w": max(watts),
        "energy_target_wh": sum(car.p_demand[: len(watts)]),
        # evcc shortens its first slot to what is left of the quarter hour
        "window_start": edges[1] - EVCC_SLOT,
        "deadline": edges[len(watts)],
    }


def next_goal(car: Battery, eta_c: float) -> tuple[int, float, float] | None:
    """(slots until then, Wh from the socket, Wh of them that are charged anyway) of the
    next open goal only; EMHASS gets the later ones once this one is reached."""
    for i, wh in enumerate(car.s_goal or []):
        if wh > car.s_initial:
            forced = sum((car.p_demand or [])[: i + 1])
            return i + 1, (wh - car.s_initial) / eta_c, forced
    return None


def goal_task(car: Battery, edges: list[datetime], eta_c: float) -> dict | None:
    """The Demand fields of a goal that needs more than what is forced."""
    if (goal := next_goal(car, eta_c)) is None:
        return None
    end, energy, forced_wh = goal
    energy -= forced_wh
    forced = forced_watts(car, edges)[:end]
    hours = [(b - a) / timedelta(hours=1) for a, b in zip(edges, edges[1 : end + 1])]
    left = [max(0.0, car.c_max - w) for w in forced]
    idle = [w < OFF_BELOW_W for w in forced]

    def offer(is_open: list[bool]) -> tuple[float, float, list[bool]]:
        """(Wh, power every open slot has left, the slots)"""
        room = min([w for w, o in zip(left, is_open) if o], default=0.0)
        return room * sum(h for h, o in zip(hours, is_open) if o), room, is_open

    # The slots without forced charging, at full power. When they do not suffice, or there
    # are none (always charge), every slot with room, as much as each of them has left.
    offers = [offer(idle), offer([w >= OFF_BELOW_W for w in left])]
    enough = [o for o in offers if o[0] >= energy - 1]
    _, room, open_slots = enough[0] if enough else max(offers, key=lambda o: o[0])
    # on top of what runs already any power will do
    alone = any(o and i for o, i in zip(open_slots, idle))
    least = min(car.c_min, room) if alone else 0.0
    if energy <= 0 or room < OFF_BELOW_W:
        return None
    slots = groupby(zip(open_slots, edges, edges[1:]), key=lambda slot: slot[0])
    closed = [[*run] for is_open, run in slots if not is_open]
    return {
        "nominal_power_w": room,
        "p_min_w": least,
        "deadline": edges[end],
        "energy_target_wh": energy,
        "quiet": [(run[0][1], run[-1][2]) for run in closed],
    }


def same_course(before: list[float], after: list[float]) -> bool:
    """evcc describes the same course with every call. Only where it ends moves a little
    with the car's SoC."""
    gaps = [abs(a - b) for a, b in zip_longest(before, after, fillvalue=0.0)]
    end = gaps.pop() if len(gaps) > 1 else 0.0
    slot_h = EVCC_SLOT / timedelta(hours=1)
    return max(gaps, default=0.0) <= COURSE_SLACK_W and end * slot_h <= ENERGY_SLACK_WH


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
        if not self._records:
            return 0.0
        first = max(0, (a - self._starts[0]) // self._step)
        last = max(0, -((self._starts[0] - b) // self._step))
        near = zip(self._records[first:last], self._starts[first:last])
        steps = ((t, t + self._step, float(rec.get(column) or 0)) for rec, t in near)
        return overlap_wh(steps, a, b)

    def state(self, column: str, at: datetime, initial: float) -> float:
        """Linear between step ends: EMHASS states are values at the end of a step."""
        k = max(0, -((self._starts[0] - at) // self._step) - 1)
        if k >= len(self._records):
            return float(self._records[-1][column])
        before = float(self._records[k - 1][column]) if k else initial
        part = max(0.0, (at - self._starts[k]) / self._step)
        return before + (float(self._records[k][column]) - before) * part

    @property
    def end(self) -> datetime:
        return self._starts[-1] + self._step


class EvccState:
    """What evcc's request does not say and its state does: can it command a house battery,
    and which car is which. It is read for every request, because evcc can be set up anew
    at any time."""

    def __init__(self, url: str | None):
        self._url = (url or "").strip() or None
        self.last: dict = {}  # as read for the last request, empty when that failed
        self._read_at: str | None = None

    @property
    def is_known(self) -> bool:
        """Somebody has said where evcc is; else it is wherever a request comes from."""
        return self._url is not None

    def called(self, name: object) -> str:
        """A name of evcc as it is shown. Empty when anybody could have sent it."""
        return plain(str(name or "")[:60]) if self.is_known else ""

    @property
    def page(self) -> str | None:
        """Where a person finds evcc. Not by a request alone, which anybody can send."""
        if not self.is_known:
            return None
        network = self.last.get("network") if isinstance(self.last, dict) else None
        named = network.get("externalUrl") if isinstance(network, dict) else None
        for url in (named, self._read_at):
            if isinstance(url, str) and re.match(r"https?://[^@?\s]+$", url):
                return url
        return None

    @property
    def currency(self) -> str | None:
        is_told = self.is_known and isinstance(self.last, dict)
        found = self.last.get("currency") if is_told else None
        is_one = isinstance(found, str) and re.fullmatch(r"[A-Z]{3}", found)
        return found if is_one else None

    @property
    def only_watches(self) -> bool:
        """evcc says that it follows no optimizer, and that it leaves the house battery alone.
        What it does not say counts as no: a second controller is worse than no answer."""
        said = self.last if isinstance(self.last, dict) else {}
        rules = "batteryGridChargeActive", "batteryGridDischargeActive"
        is_alone = said.get("batteryMode") in ("unknown", "normal")
        is_alone &= not any(said.get(rule) for rule in rules)
        has_battery = bool(said.get("battery"))
        return said.get("optimizerAutomatic") == "off" and (is_alone or not has_battery)

    async def _read(self, url: str) -> dict:
        text = b""
        async with (
            asyncio.timeout(10),
            httpx.AsyncClient(timeout=5.0) as client,
            client.stream("GET", f"{url}/api/state") as resp,
        ):
            resp.raise_for_status()
            async for part in resp.aiter_bytes():
                text += part
                if len(text) > MAX_STATE_BYTES:
                    raise ValueError("too long")
        body = json.loads(text)
        return body.get("result", body)

    async def refusal(self, caller: str, has_battery: bool) -> str | None:
        """Why evcc gets no answer, None when all is well."""
        host = f"[{caller}]" if ":" in caller else caller
        url = (self._url or f"http://{host}:7070").rstrip("/")
        self.last, self._read_at = {}, url
        try:
            self.last = await self._read(url)
            battery = self.last.get("battery") or {}
            devices = battery.get("devices") or []
            names = (d.get("name") for d in devices if d.get("controllable"))
            some = islice(names, MAX_BATTERIES)
            controlled = [self.called(name) or "battery" for name in some]
            why = None if devices else "it names none"
        except (
            httpx.HTTPError,
            TimeoutError,
            ValueError,
            RecursionError,
            AttributeError,
            LookupError,
            TypeError,
        ) as exc:
            controlled, why = [], type(exc).__name__
        if controlled and not self.only_watches:
            return COMMANDED.format(", ".join(controlled))
        if why and has_battery:
            return (
                f"flexd cannot see at {without_secrets(url)}/api/state whether evcc "
                f"controls the house battery ({why}); set evcc_optimizer.evcc_url"
            )
        return None


def charge_points(evcc: EvccState) -> list[dict]:
    """Where evcc charges cars, without heaters. `wh`: what the car holds, `modelled`:
    evcc puts it into its request when it is plugged in (evcc's vehicleModelled)."""

    def above_zero(value) -> float | None:
        return value if is_number(value) and value > 0 else None

    found = []
    vehicles = evcc.last.get("vehicles") or {}
    points = (evcc.last.get("loadpoints") or [])[:MAX_BATTERIES]
    for number, point in enumerate(points, start=1):
        if point.get("chargerFeatureHeating"):
            continue
        car = vehicles.get(point.get("vehicleName")) or {}
        kwh, pct = map(above_zero, (car.get("capacity"), point.get("vehicleSoc")))
        limit, plan = map(
            above_zero, (point.get("limitEnergy"), point.get("planEnergy"))
        )
        name = evcc.called(point.get("vehicleTitle") or point.get("title"))
        found.append(
            {
                "id": f"{SOURCE}-loadpoint-{number}",
                "name": name or f"evcc {number}",
                "connected": point.get("connected") is True,
                "charging": point.get("charging") is True,
                "power_w": round(above_zero(point.get("chargePower")) or 0),
                "charge_pct": pct and round(pct),
                "goal_pct": above_zero(point.get("effectivePlanSoc")),
                "wh": kwh and pct and kwh * 10 * pct,
                "modelled": bool(kwh or limit or plan),
            }
        )
    return found


def whose(points: list[dict], cars: list[Battery]) -> list[dict | None]:
    """The charge point behind each car of the request. evcc sends them in its own order
    and without a name; where number or charge do not agree, or several cannot be told
    apart by their charge, nobody is named."""
    sent = [p for p in points if p["connected"] and p["modelled"]]
    slack = 1500  # evcc rounds to a percent
    if (
        len(sent) != len(cars)
        or any(
            p["wh"] and abs(p["wh"] - c.s_initial) > slack for p, c in zip(sent, cars)
        )
        or (len(sent) > 1 and not all(p["wh"] for p in sent))
    ):
        return [None] * len(cars)
    return sent


def compare_tariffs(ts: TimeSeries, edges: list[datetime], prices) -> str:
    """ "same", or what is wrong. evcc charges through a stop of one slot when its own price
    is not higher there, so both have to know the same prices. `prices`: (start, end, per
    kWh) of the plan."""
    both = []
    known = [(a, b, 1.0) for a, b, _ in prices]
    for a, b, theirs in zip(edges, edges[1:], ts.p_N):
        if hours := overlap_wh(known, a, b):
            both.append((a, theirs * 1000, overlap_wh(prices, a, b) / hours))
    if not both:
        return "not compared: the plan names no prices"
    off = [p for p in both if abs(p[1] - p[2]) > PRICE_SLACK * max(abs(p[2]), 0.01)]
    if not off:
        return "same"
    at, theirs, ours = off[0]
    return (
        f"evcc and EMHASS reckon with different prices in {len(off)} of {len(both)} "
        f"slots, first at {at.isoformat(timespec='minutes')}: {theirs:.3f} in evcc, "
        f"{ours:.3f} in EMHASS. evcc then ignores short stops of the plan"
    )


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
    each = [(f"P_batt_{k}", f"SOC_opt_{k}", 1.0) for k in range(len(houses))]
    same = series is not None and not series.has(f"SOC_opt_{len(houses)}")
    if same and all(series.has(soc) for _, soc, _ in each):
        pairs = each
    else:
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
    hands the car to its surplus loop, unless it sees a house battery discharging.
    Without a battery entry evcc cannot see that, so the discharge is shown as
    import."""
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
    def __init__(self, actions: Actions, *, horizon: timedelta, evcc: EvccState):
        self._actions, self._clock = actions, actions.clock
        self._registry, self._view = actions.registry, actions.view
        self._scheduler = actions.scheduler
        self._evcc = evcc
        self._horizon = horizon  # what EMHASS plans ahead
        # when the last answered call came, and the Wh each goal was missing then
        self._last: tuple[datetime, dict[str, float]] = datetime.min, {}
        # register, solve and read belong together: a second request in between would
        # change the demand the first one waits for
        self._lock = asyncio.Lock()
        self.status: dict = {"last_request": None}
        self._cars: list[dict] = []

    async def answer(self, req: OptimizationInput, caller: str) -> dict:
        async with self._lock:
            now = self._clock()
            tariff = self.status.get("tariff", "not compared yet")
            self.status = {"last_request": now, "problem": None, "tariff": tariff}
            try:
                return await self._answer(req, caller, now)
            except NoAnswer as exc:
                self.status["problem"] = str(exc)
                raise

    async def _answer(self, req: OptimizationInput, caller: str, now: datetime) -> dict:
        houses = [b for b in req.batteries if b.is_house]
        refusal = await self._evcc.refusal(caller, bool(houses))
        self.status["only_watches"] = watches = self._evcc.only_watches
        commands = any(b.charge_from_grid or b.discharge_to_grid for b in houses)
        if commands and not (refusal or watches):
            refusal = COMMANDED.format("in this request")
        edges = slot_edges(req.time_series.dt, now)
        cars = {
            f"{SOURCE}-{i}": b for i, b in enumerate(req.batteries) if not b.is_house
        }
        goals, forced = {}, {}
        for car, b in cars.items():
            if task := goal_task(b, edges, b.eta_c or req.eta_c):
                goals[car] = task
            if task := forced_task(b, edges):
                forced[f"{car}{FORCED}"] = task
        self.status["cars"] = [self._car_status(car, goals, forced) for car in cars]
        missing = {k: t["energy_target_wh"] for k, t in goals.items()}
        self._leave_for_later(goals, now)
        try:
            self._cars = self._noted(cars, goals, missing, edges, req.eta_c, now)
        except Exception:  # a picture must not cost a car its plan
            log.exception("evcc optimizer: the cars cannot be shown")
            self._cars = []
        if refusal:
            raise NoAnswer(refusal)
        if self._view.timestep > EVCC_SLOT:
            raise NoAnswer(
                "evcc decides every 15 minutes; EMHASS's optimization_time_step must not "
                "be longer"
            )
        tasks = goals | forced
        self._withdraw_except(set(tasks))
        await self._plan(tasks, missing, now)
        self._last = now, missing

        series = None
        if self._view.usable(now=self._clock()):
            series = PlanSeries(self._view.records(), self._view.timestep)
            self._compare_tariffs(req.time_series, edges)
        elif goals or forced:
            raise NoAnswer("the last EMHASS plan is too old to be used")
        slots = list(zip(edges, edges[1:]))
        house = iter(house_results(houses, series, edges))
        batteries = []
        for i, b in enumerate(req.batteries):
            if b.is_house:
                batteries.append(next(house))
                continue
            car = f"{SOURCE}-{i}"
            steps = [s[:3] for s in self._view.intervals(car)] if car in goals else []
            wh = [
                forced_wh + overlap_wh(steps, *slot)
                for forced_wh, slot in zip(b.p_demand or [0.0] * len(slots), slots)
            ]
            hours = [dt / 3600 for dt in req.time_series.dt]
            wh = [min(e, b.c_max * h) for e, h in zip(wh, hours)]
            wh = [e if e > OFF_BELOW_W * h else 0.0 for e, h in zip(wh, hours)]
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

    @staticmethod
    def _car_status(car: str, goals: dict, forced: dict) -> dict:
        goal, runs = goals.get(car), forced.get(f"{car}{FORCED}")
        return {
            "id": car,
            "goal": goal
            and {
                "energy_wh": round(goal["energy_target_wh"]),
                "ready_by": goal["deadline"],
            },
            "forced_until": runs and runs["deadline"],
        }

    def _noted(self, cars: dict, goals, missing, edges, eta_c, now) -> list[dict]:
        """For people: every car evcc knows, with what it measured. `goals`: what EMHASS is
        asked for, `missing`: the same before a part was left for later."""
        try:
            points = charge_points(self._evcc)
            mine = whose(points, list(cars.values()))
        except (
            AttributeError,
            LookupError,
            TypeError,
            ValueError,
        ):  # its shape may change
            log.warning("evcc optimizer: cannot read the cars in evcc's state")
            points, mine = [], [None] * len(cars)
        noted = []
        for (car, b), point in zip(cars.items(), mine):
            goal = None
            if wanted := next_goal(b, b.eta_c or eta_c):
                slots, energy, forced = wanted
                asked = goals[car]["energy_target_wh"] if car in goals else 0
                later = missing.get(car, asked) - asked
                goal = {
                    "energy_wh": round(energy),
                    "ready_by": edges[slots],
                    "charge_pct": point and point["goal_pct"],
                    "min_w": b.c_min,
                    "max_w": b.c_max,
                    **({"later_wh": round(later)} if later >= 1 else {}),
                    # charged anyway or not to be had: EMHASS is not asked
                    **(
                        {}
                        if car in missing
                        else {"short_wh": round(max(0.0, energy - forced))}
                    ),
                }
            nameless = {"name": f"evcc {len(noted) + 1}", "connected": True}
            noted.append((point or nameless) | {"id": car, "goal": goal})
        # the others are away, or evcc knows too little about them to ask
        known = any(mine) or not cars
        others = [p for p in points if not any(p is m for m in mine)]
        noted += [p for p in others if known or not p["connected"]]
        # what the plan has for this place may be for another car, until it is asked
        return [c | {"at": now, "is_planned": False} for c in noted]

    def cars(self, now: datetime) -> list[dict]:
        """evcc's cars as flexd.cars shows them. Without a car and a battery evcc asks
        nothing any more, so what it said last grows old."""
        iso = self._actions.rules.iso
        out = []
        for car in self._cars:
            old = now - car["at"] > DEMAND_TTL
            seen = {} if old or not car["connected"] else car
            reading = {
                "at": iso(car["at"]),
                "old": old,
                "charge_pct": seen.get("charge_pct"),
                "charging": seen.get("charging", False),
                "power_w": seen.get("power_w"),
            }
            goal = seen.get("goal")
            if goal:
                goal = goal | {"ready_by": iso(goal["ready_by"])}
            out.append(
                {
                    "id": car["id"],
                    "name": car["name"],
                    "connected": None if old else car["connected"],
                    "reading": reading,
                    "goal": goal,
                    "is_planned": car["is_planned"],
                }
            )
        return out

    def said(self, now: datetime) -> dict:
        """Where evcc is, when it asked last, and why it got no answer."""
        at = self.status["last_request"]
        asks = at is not None and now - at <= DEMAND_TTL
        return {
            "last_request": at and self._actions.rules.iso(at),
            "problem": self.status.get("problem") if asks else None,
            # it charges by its own plan, whatever flexd answers
            "only_watches": asks and self.status.get("only_watches", False),
            "page": self._evcc.page,
            "currency": self._evcc.currency,
        }

    def _compare_tariffs(self, ts: TimeSeries, edges: list[datetime]) -> None:
        prices = self._view.column("unit_load_cost", self._clock())
        found = compare_tariffs(ts, edges, prices)
        if found not in ("same", self.status["tariff"]):
            log.warning("evcc optimizer: prices: %s", found)
        self.status["tariff"] = found

    def _leave_for_later(self, tasks: dict[str, dict], now: datetime) -> None:
        """A goal after EMHASS's horizon: ask only for what the time after it cannot
        deliver. evcc does the same at the end of its own horizon (applyPlanGoal)."""
        for demand_id, task in list(tasks.items()):
            after = task["deadline"] - (now + self._horizon)
            hours = max(0.0, after.total_seconds() / 3600)
            task["energy_target_wh"] -= task["nominal_power_w"] * hours
            if task["energy_target_wh"] <= 0:
                del tasks[demand_id]

    def _goes_on(self, known: Demand, new: Demand, missing: dict, now) -> bool:
        """Is this the task it was at the last call, a little later?"""
        if new.course_w:
            origin = new.window_start
            ahead = self._horizon // EVCC_SLOT
            courses = (d.course_from(origin, EVCC_SLOT, ahead) for d in (known, new))
            return same_course(*courses)

        def limits(d: Demand) -> tuple:
            quiet = [end for _, end in d.quiet if end > now]
            return d.deadline, round(d.nominal_power_w), round(d.p_min_w), quiet

        # The ids are positions: another car can move up to one, and a goal can change
        # while its time stays. Both show as energy that charging does not explain.
        then, before = self._last
        if limits(known) != limits(new) or new.id not in before:
            return False
        charged = new.nominal_power_w * (now - then).total_seconds() / 3600
        moved = before[new.id] - missing[new.id]
        return -ENERGY_SLACK_WH <= moved <= charged + ENERGY_SLACK_WH

    def _withdraw_except(self, keep: set[str]) -> None:
        for demand in self._registry.list_active(now=self._clock()):
            if demand.source == SOURCE and demand.id not in keep:
                self._withdraw(demand.id)

    def _withdraw(self, demand_id: str, **how) -> None:
        with contextlib.suppress(Unknown):  # somebody else was faster
            self._actions.withdraw(demand_id, SOURCE, **how)

    def _register(self, tasks: dict[str, dict], missing: dict, now: datetime) -> None:
        """A task that is not the one before is a new run: its revision tells the plans
        for the two apart."""
        for demand_id, task in tasks.items():
            new = Demand(
                id=demand_id,
                source=SOURCE,
                type="ev",
                modulating=True,
                steady=True,
                expires_at=now + DEMAND_TTL,
                **task,
            )
            known = self._registry.get(demand_id)
            if known is not None and known.expires_at > now:
                if not self._goes_on(known, new, missing, now):
                    self._withdraw(demand_id, tell_mqtt=False)
                elif new.course_w:
                    new = known.model_copy(update={"expires_at": new.expires_at})
            self._registry.upsert(new, now=now)

    def _answered(self, ids, now: datetime) -> bool:
        """Is the adopted plan made for these tasks, as the registry knows them now?"""
        for demand_id in ids:
            demand = self._registry.get(demand_id)
            view = self._view.demand_view(demand_id, now)
            if demand is None or view is None or view.revision != demand.revision:
                return False
        return self._view.usable(now)

    async def _plan(self, tasks: dict[str, dict], missing: dict, now: datetime) -> None:
        """Register the tasks; return only when the adopted plan answers all of them."""
        try:
            self._register(tasks, missing, now)
        except Refused as exc:
            self._withdraw_except(set())  # half a request is none
            raise NoAnswer(str(exc)) from exc
        self._cars = [c | {"is_planned": True} for c in self._cars]
        if not tasks:
            return
        before = self._answered(tasks, now)
        if before and self._scheduler.last_result == "ok":
            return
        result = await self._scheduler.run_once()
        if isinstance(self._scheduler.last_error, Outdated):
            # a machine was announced meanwhile: that says nothing about the car
            result = await self._scheduler.run_once()
        if result == "ok" and self._answered(tasks, self._clock()):
            return
        if before and result in FAILED:
            return  # the plan before solved exactly these tasks; same rule everywhere
        unmet, known = self._scheduler.unmet, self._registry.get
        if impossible := [i for i in tasks if unmet.has(known(i))]:
            for demand_id in impossible:  # else every plan would try it again
                self._withdraw(demand_id)
            raise NoAnswer(f"no EMHASS plan with this car: {unmet.why}")
        reason = self._scheduler.last_reason
        if result == "ok":
            result = "somebody withdrew the car while EMHASS was planning"
        elif result == "rejected" and not isinstance(
            self._scheduler.last_error, Outdated
        ):
            self._withdraw_except(set())  # the house tries without the cars
        raise NoAnswer(f"no EMHASS plan: {result}" + (f" ({reason})" if reason else ""))


def create_evcc_router(
    actions: Actions, *, horizon: timedelta, evcc: EvccState
) -> APIRouter:
    router = APIRouter()
    optimizer = actions.evcc = EvccOptimizer(actions, horizon=horizon, evcc=evcc)

    @router.get("/api/v1/evcc")
    def status():
        """What evcc asked for last, and what stands in the way."""
        return optimizer.status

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
        except (ValueError, RecursionError):
            return JSONResponse({"message": "body is not valid JSON"}, 400)
        try:
            caller = request.client.host if request.client else "localhost"
            return await optimizer.answer(req, caller)
        except NoAnswer as exc:
            log.warning("evcc optimizer: %s", exc)
            return JSONResponse({"message": str(exc)}, 500)

    return router
