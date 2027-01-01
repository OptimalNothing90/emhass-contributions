"""Everything a client can do with flexd, once. REST, the simple API, MQTT and evcc turn
their messages into one of these calls and its answer or errors.Refused back into
theirs; checks, wording and side effects live here.

Words: a **device** is a machine that runs programs. A **need** is what the house wants
done by a time: one run of a device, or a **demand**, an amount of energy a client
sends; a standing demand is one that flexd.yaml repeats every day. The **plan** is
EMHASS's answer for all of them.
"""

import asyncio
import contextlib
import functools
import math
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from pydantic import ValidationError

from flexd import journal
from flexd.cars import BY_HAND, EVCC, FORCED, cars
from flexd.config import DeviceDefinition
from flexd.device_types import DEVICE_TYPES
from flexd.device_catalog import as_json, refusing
from flexd.device_view import DeviceView
from flexd.devices import SAY_BOTH, DeviceManager, past_instant
from flexd.emhass_driver import NoSolution, PlanRejected
from flexd.errors import Conflict, Invalid, NoAnswer, NotKept, Refused, Unknown
from flexd.explain import reasons, run_costs
from flexd.household import REMIND_MIN, for_the_keeper, ring
from flexd.meters import Meters
from flexd.joint import EPOCH, Schedule, Shown
from flexd.links import Links
from flexd.localtime import is_quiet
from flexd.models import (
    CONFIG,
    MAX_ENERGY_WH,
    MAX_POWER_W,
    Demand,
    is_number,
    utcnow,
)
from flexd.needs import PLANNING, ProgramNeed, State, follower_of
from flexd.overview import FLOWS, at_the_moment, house_values, problem, timeline
from flexd.plan_check import can_draw
from flexd.plan_view import DemandView, overlap_wh
from flexd.runtime_params import StaleInputs

OFF = DemandView(setpoint_w=0.0, on=False, clamped=False)
# cycle results that leave the adopted plan as it was
FAILED = ("rejected", "down", "stale_inputs")


CAN_UNDO = timedelta(minutes=1)
LATE_PRESS = timedelta(seconds=5)  # the button was still there when it was pressed
MAX_PRESSES = 200
MAX_CLIENTS = 20  # that hand messages on
SILENT = timedelta(
    hours=1
)  # one that has not asked for so long hands nothing on any more
MAX_HANDED = 200  # messages that are remembered for each of them
HOUR = timedelta(hours=1)
MAX_COURSE = 10_000  # steps of a reserve
ROUNDING_WH = 5.0  # less is no shortage


def undoable(action):
    """Something the household says. What it changes can be taken back when the press has a
    name, and nobody can take back any more what was pressed before about the same."""

    @functools.wraps(action)
    def call(self, *args, **details):
        # one after the other, until it is written down: else the later one could be taken
        # for the earlier
        with self._saying, journal.noting(self._keep_press):
            answer = action(self, *args, **details)
        self.devices.on_shown()
        return answer

    return call


ANSWER_HOLDS = timedelta(minutes=5)
MAX_ASKED = 10  # that wait for EMHASS
RECOMMENDED = ("device", "name", "program", "start_at", "ready_at", "latest_start")
RECOMMENDED += ("ready_by", "reason")


@dataclass(frozen=True)
class Answer:
    schedule: Schedule  # what flexd planned when somebody asked
    until: datetime
    task: asyncio.Task


class Actions:
    def __init__(
        self,
        *,
        registry,
        view,
        scheduler,
        driver=None,
        standing=None,
        devices: DeviceManager | None = None,
        settings: list[dict] = [],  # noqa: B006 - only read; see config.settings
        meters_path: Path | None = None,
        fixed_loads: list[str] = [],  # noqa: B006 - names, empty for one without
        default_ttl_s: int = 3600,
        clock: Callable[[], datetime] = utcnow,
        links: Links | None = None,
        currency: str | None = None,
    ):
        self._currency = currency
        self.links = links or Links(None)
        self._presses: dict[str, tuple[datetime, dict]] = {}
        self._saying = threading.RLock()  # before those of the meters and the devices
        self._fault_since: datetime | None = None
        self._cars = threading.Lock()  # a car and its reserve change together
        self._answers: dict[tuple, Answer] = {}  # to recommend()
        self._asking = asyncio.Lock()
        self._questions: set[asyncio.Task] = set()  # that wait for EMHASS
        # client -> when it asked last, and the messages it had then
        self._handed: dict[str, tuple[datetime, dict]] = {}
        self.registry, self.view, self.scheduler = registry, view, scheduler
        self.devices = devices or DeviceManager([], tz="UTC", registry=registry)
        self.catalog, self.rules = self.devices.catalog, self.devices.rules
        self.device_view = DeviceView(self.devices)
        self._driver, self._standing = driver, standing
        self.load_names = fixed_loads  # of those EMHASS plans without flexd
        self.house_names: tuple[str, ...] = ()  # of the values the last plan had
        self.evcc = None  # EvccOptimizer, when flexd plans evcc's cars
        self._meters = Meters(self.devices, meters_path)
        self.settings, self._ttl_s, self.clock = settings, default_ttl_s, clock

    # -- energy ----------------------------------------------------------------------
    def is_standing(self, demand_id: str) -> bool:
        return self._standing is not None and self._standing.is_standing(demand_id)

    def _saved(self, before: Demand | None, saved: Demand) -> Demand:
        """Solve again, unless nothing is new and the last cycle went well."""
        if self.scheduler.last_result != "ok" or not saved.prolongs(before):
            self.scheduler.notify_change()
        return saved

    def _check_id(self, demand_id: str) -> None:
        if self.is_standing(demand_id):
            # reserved even while no window is open, or a client could take the id
            raise Conflict(f"{demand_id} is a standing demand; correct it with PUT")
        if self.catalog.knows(demand_id):
            raise Conflict(f"{demand_id} is a device; announce it instead")

    def register(self, demand: Demand, **how: bool | None) -> Demand:
        """A new demand, or new values for one this source owns. `how`: see
        Registry.upsert."""
        if demand.reserve_of:
            raise Invalid("reserve_of is flexd's own; use reserve_wh of the car")
        if demand.source == CONFIG and not self.is_standing(demand.id):
            raise Conflict(f"{CONFIG} is the source of what flexd.yaml describes")
        if self.evcc and re.fullmatch(rf"{EVCC}-\d+({FORCED})?", demand.id):
            raise Conflict(f"{demand.id} is the name of a car of evcc's")
        return self._register(demand, **how)

    def _register(self, demand: Demand, **how: bool | None) -> Demand:
        self._check_id(demand.id)
        before = self.registry.get(demand.id)
        saved = self.registry.upsert(demand, now=self.clock(), **how)
        return self._saved(before, saved)

    def register_in(
        self,
        *,
        deadline_in_h: float,
        window_start_in_h: float | None = None,
        **demand,
    ) -> Demand:
        """For clients without a calendar: times in hours from now."""
        now = self.clock()
        deadline = now + timedelta(hours=deadline_in_h)
        opens = window_start_in_h
        try:
            wanted = Demand(
                window_start=None if opens is None else now + timedelta(hours=opens),
                deadline=deadline,
                expires_at=deadline + timedelta(seconds=self._ttl_s),
                **demand,
            )
        except ValidationError as exc:
            raise Invalid(str(exc)) from exc
        return self.register(wanted)

    def plan_car(
        self,
        car: str,
        *,
        energy_wh: float,
        max_w: float,
        ready_by: str,
        min_w: float = 0,
        not_before: str | None = None,
        name: str | None = None,
        known: bool | None = None,
        reserve_wh: float | None = None,
    ) -> dict:
        """A car that evcc does not know, entered by a person or an agent; again with other
        values to change it (`known`: see Registry.upsert). flexd does not see what it has
        charged. `reserve_wh`: so much of it is charged at once, whatever it costs."""
        now = self.clock()
        if car.startswith(f"{EVCC}-"):
            raise Conflict(f"{car}: names that begin with evcc- are evcc's")
        opens, due = self.rules.parse_times(ready_by, not_before, now)
        if due <= now:
            raise Invalid("ready_by has passed")
        if not 1 <= max_w <= MAX_POWER_W:
            raise Invalid("max_w: at least 1 W, and no power station")
        if car.endswith(FORCED):
            raise Invalid(f"a name cannot end with {FORCED}")
        with self._cars:
            before, at_once = self._reserve_of(car), None
            with refusing():
                if reserve_wh:
                    at_once = self._reserve(car, reserve_wh, max_w, min_w, now)
                    if at_once.energy_target_wh >= energy_wh:
                        raise Invalid("reserve_wh is a part of energy_wh")
                    if before and now < before.deadline and before.goes_on_as(at_once):
                        at_once = before
                    opens = max(opens or at_once.deadline, at_once.deadline)
                    energy_wh -= at_once.energy_target_wh
                demand = Demand(
                    id=car,
                    source=BY_HAND,
                    type="ev",
                    name=name,
                    energy_target_wh=energy_wh,
                    nominal_power_w=max_w,
                    p_min_w=min_w,
                    modulating=True,
                    window_start=opens,
                    deadline=due,
                    expires_at=due,
                )
            is_new = at_once is not before
            if is_new and at_once and before is None:
                self._check_id(at_once.id)
                if self.registry.get(at_once.id):
                    raise Conflict(f"{at_once.id} is another demand")
            goal = self.registry.get(car)
            if goal is not None and goal.expires_at <= now:
                goal = None
            self._register(demand, known=known)
            if is_new and before is not None:
                self.registry.delete(before.id, source=BY_HAND)
            if is_new and at_once is not None:
                try:
                    self._register(at_once)
                except Refused:  # both, or everything as it was
                    if goal is None:
                        self.registry.delete(car, source=BY_HAND)
                    else:
                        self._register(goal)
                    raise
        for saved in self.list_cars():
            if saved["id"] == car:
                return saved
        raise Conflict(f"{car} was withdrawn at the same moment")

    def _reserve(
        self, car: str, energy_wh: float, max_w: float, min_w: float, now: datetime
    ) -> Demand:
        """A demand of its own beside the goal: whole steps of the plan at one power, from the
        next one on. It is planned like all others and keeps the power limits."""
        if not (energy_wh > 0 and 0 < max_w < math.inf and energy_wh < math.inf):
            raise Invalid("reserve_wh and max_w must be above 0")
        step = self.view.timestep
        hours = step / timedelta(hours=1)
        steps = max(1, math.ceil(energy_wh / (max_w * hours) - 1e-6))
        watts = max(energy_wh / (steps * hours), min_w)
        begins = now + (EPOCH - now) % step
        ends = begins + min(steps, MAX_COURSE) * step
        return Demand(
            id=car + FORCED,
            source=BY_HAND,
            type="ev",
            energy_target_wh=watts * steps * hours,
            nominal_power_w=watts,
            p_min_w=min_w,
            modulating=True,
            course_w=[watts],
            window_start=begins,
            deadline=ends,
            expires_at=ends,
            reserve_of=car,
        )

    def adopted(self, now: datetime) -> None:
        """There is a new plan."""
        with self._cars:
            for demand in self.registry.list_active(now=now):
                if demand.reserve_of:
                    with contextlib.suppress(NotKept):  # the next plan does it again
                        self._pass_on(demand, now)
        self.devices.take_times(now)

    def _pass_on(self, reserve: Demand, now: datetime) -> None:
        """What a reserve does not get, because its power group has no room, is charged with
        the rest of the car."""
        goal = self.registry.get(reserve.reserve_of)
        seen = self.view.demand_view(reserve.id, now=now)
        if goal is None or seen is None or seen.revision != reserve.revision:
            return
        step, begins = self.view.timestep, reserve.window_start
        course = reserve.course_from(begins, step, MAX_COURSE)
        steps = self.view.intervals(reserve.id)
        for k in range(len(course)):
            a, b = begins + k * step, begins + (k + 1) * step
            if b > now and any(since <= a < until for since, until, *_ in steps):
                planned = [(since, until, w) for since, until, w, _ in steps]
                course[k] = min(course[k], overlap_wh(planned, a, b) / (step / HOUR))
        energy = sum(course) * (step / HOUR)
        short = reserve.energy_target_wh - energy
        if short <= ROUNDING_WH:
            return
        self._register(
            goal.model_copy(update={"energy_target_wh": goal.energy_target_wh + short})
        )
        if energy > ROUNDING_WH:
            less = {"energy_target_wh": energy, "course_w": course}
            self._register(reserve.model_copy(update=less))
        else:
            self.registry.delete(reserve.id, source=BY_HAND)

    def _reserve_of(self, car: str) -> Demand | None:
        found = self.registry.get(car + FORCED)
        return found if found and found.reserve_of == car else None

    def list_cars(self) -> list[dict]:
        """Every car: goal, charge, what the plan has for it (flexd.cars)."""
        now = self.clock()
        reported = self.evcc.cars(now) if self.evcc else []
        demands, iso = self.registry.list_active(now=now), self.rules.iso
        return cars(demands, reported, self.view, self._setpoint_of, now, iso)

    def list_demands(self) -> list[Demand]:
        return self.registry.list_active(now=self.clock())

    def correct(
        self, demand_id: str, source: str, *, remaining_wh: float, power_w: float
    ) -> float | None:
        """What a standing demand still needs today, as its meter says. The hours at the
        definition's power; None when the id is no standing demand."""
        if not self.is_standing(demand_id):
            return None
        self._check_config_owns(demand_id, source)
        if not (is_number(remaining_wh) and is_number(power_w)) or (
            remaining_wh < 0 or power_w <= 0
        ):
            raise Invalid(
                "correction requires numeric energy_target_wh >= 0 and "
                "nominal_power_w > 0"
            )
        if remaining_wh > MAX_ENERGY_WH or power_w > MAX_POWER_W:
            raise Invalid("energy_target_wh or nominal_power_w is out of range")
        now = self.clock()
        hours = self._standing.correct(
            demand_id,
            remaining_wh=remaining_wh,
            nominal_power_w=power_w,
            now=now,
            elapsed_lookup=self.view.on_hours_elapsed,
        )
        self.scheduler.notify_change()
        return hours

    @staticmethod
    def _check_config_owns(demand_id: str, source: str) -> None:
        if source != CONFIG:
            raise Conflict(
                f"{demand_id} is a standing demand; only source 'config' may correct it "
                "or mark it done"
            )

    def refresh(self, demand_id: str, source: str) -> Demand:
        return self.registry.refresh(demand_id, source=source, now=self.clock())

    def withdraw(self, demand_id: str, source: str, *, tell_mqtt: bool = True) -> None:
        """Not needed any more; for a standing demand: done for today. `tell_mqtt`: its
        consumers switch off now and not at the next cycle."""
        if self.is_standing(demand_id):
            self._check_config_owns(demand_id, source)
            self._standing.mark_done(demand_id, now=self.clock())
        else:
            with self._cars:
                self.registry.delete(demand_id, source=source)
                if source == BY_HAND and self._reserve_of(demand_id):
                    self.registry.delete(demand_id + FORCED, source=source)
        if tell_mqtt:
            self.scheduler.notify_off(demand_id)
        self.scheduler.notify_change()

    # -- machines --------------------------------------------------------------------
    def save_device(
        self, device: str, definition: dict, **how: bool | str | None
    ) -> tuple[dict, bool]:
        """(device, is it new). `how`: see DeviceManager.save_device."""
        return self.devices.save_device(device, definition, now=self.clock(), **how)

    def remove_device(self, device: str) -> None:
        self.devices.remove_device(device, now=self.clock())
        self._meters.forget(device)

    @staticmethod
    def device_types() -> dict[str, dict]:
        """The machines flexd knows: what a definition with nothing but the type becomes,
        and the `safety` of the type."""
        known = {kind: DeviceDefinition(type=kind) for kind in DEVICE_TYPES}
        return {k: as_json(d) | {"safety": d.safety} for k, d in known.items()}

    async def wait_for_times(
        self,
        seconds: float,
        *,
        need: str | None = None,
        fresh: bool = False,
        ask: bool = True,
    ) -> None:
        """Until every machine that waits has its time or a reason, or until that takes
        too long; planning goes on then. `need`: that one is enough. `fresh`: not before a plan that begins now.
        `ask`: solve at once; else wait for the solve that is coming anyway."""
        planner = self.scheduler.planner

        def in_phase(*phases: str) -> bool:
            now = self.clock()
            house = self.registry.snapshot(now).live
            needs = self.device_view.describe_all(house, now)
            return any(n["phase"] in phases and need in (None, n["id"]) for n in needs)

        # why the last cycle failed says nothing about the next one
        if ask and (planner.problem or planner.unanswered):
            fresh = fresh or in_phase("no-time")

        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                if not ask:
                    while in_phase(PLANNING):
                        await asyncio.sleep(0.5)
                    return
                while in_phase(PLANNING) and self.scheduler.waits_for_the_caller(
                    self.clock()
                ):
                    await asyncio.sleep(1)
                # a change by somebody else can cost a plan: a second and a third try
                for attempt in range(3):
                    if not in_phase(PLANNING) and not (fresh and attempt == 0):
                        return
                    await asyncio.shield(self.scheduler.next_cycle())

    def need(self, need: str, *, delay_step_min: int | None = None) -> dict:
        """One need, by its id or as the newest of a device. `delay_step_min` adds
        `delay_min`: what to set as the machine's delay when it counts in such steps, the
        nearest one to the start at which it may run; None when there is none."""
        now = self.clock()
        found = self.devices.find(need, now)
        answer = self.device_view.describe(found, now)
        if delay_step_min and answer["start_at"]:
            delay = self._delay_min(found, answer["start_at"], delay_step_min, now)
            answer["delay_min"] = delay
            # when it starts with that, which is not quite the best start
            later = None if delay is None else now + timedelta(minutes=delay)
            answer["delayed_start_at"] = self.rules.iso(later)
        return answer

    def _delay_min(
        self, need: ProgramNeed, start: str, step_min: int, now: datetime
    ) -> int | None:
        step = timedelta(minutes=step_min)
        house, loads = self.registry.snapshot(now), self.loads(now)
        start = datetime.fromisoformat(start)
        placed = self.devices.placement(house.live, now)
        minutes = self.devices.delay(need, start, step, now, placed, loads=loads)
        return None if minutes is None else round(minutes)

    def loads(self, now: datetime) -> list[tuple]:
        """(id, begin, end, watts) of the demands in the plan, for the power limits."""
        return [
            (d.id, begins, ends, watts)
            for d in self.registry.list_active(now=now)
            for begins, ends, watts, _ in self.view.intervals(d.id)
            if watts > 0
        ]

    def explain(self, need: str) -> dict:
        """Why a need has the time it has, and what other starts would cost."""
        now = self.clock()
        found = self.devices.find(need, now)
        answer = self.device_view.describe(found, now)
        latest = (answer["programs"] or [answer])[0]["latest_start"]  # as it is shown
        costs = {}
        if found.state in (State.OPEN, State.SET) and self.view.usable(now):
            costs = run_costs(
                found,
                start=self.scheduler.planner.schedule.start_of(found.id),
                shown=answer["start_at"],
                latest=latest,
                records=self.view.records(),
                step=self.view.timestep,
                now=now,
            )
        if "same_cost" in costs:
            same = costs["same_cost"].items()
            costs["same_cost"] = {name: self.rules.iso(t) for name, t in same}
        if "by_start" in costs:
            hours = costs["by_start"].items()
            costs["by_start"] = {self.rules.iso(t): cost for t, cost in hours}
        limits = self.scheduler.planner.limits_of(found.device)
        return answer | {"costs": costs, "because": reasons(answer, costs, limits)}

    async def recommend(
        self,
        device: str,
        *,
        program: str | None = None,
        ready_by: str | None = None,
        not_before: str | None = None,
        delay_step_min: int = 1,
    ) -> dict:
        """When to start this machine. For a load that waits or runs, what holds for that
        one; else what flexd would say if it were announced now. Registers nothing."""
        wishes = {"program": program, "ready_by": ready_by, "not_before": not_before}
        for left in (3, 2, 1, 0):
            now, times = self.clock(), {}
            before = self.registry.snapshot(now).generation
            there = found = self.devices.current(device, now)
            if not there or there.state is State.OPEN and any(wishes.values()):
                found = self.devices.as_if_announced(device, there, now=now, **wishes)
                if found.state is State.OPEN:
                    answer = self._answer(found, there, now)
                    if not answer.task.done():
                        if not left:
                            break
                        # whoever goes away does not take the answer from the others.
                        # Then once more: the house may be another one by now.
                        await asyncio.shield(answer.task)
                        continue
                    found, times = self._shown(found, answer.task.result(), now)
            shown = self.device_view.describe(found, now, times or None)
            said = self._recommendation(shown, found, there, delay_step_min, now)
            # somebody may have reported something while this was put together
            if self.registry.snapshot(now).generation == before:
                return said
        raise NoAnswer("the house changes faster than it can be planned; ask again")

    def _recommendation(
        self,
        shown: dict,
        found: ProgramNeed,
        there: ProgramNeed | None,
        delay_step_min: int,
        now: datetime,
    ) -> dict:
        waits, delay = found.state in (State.OPEN, State.SET), None
        if waits and shown["start_at"]:
            if found.state is State.SET:
                found = self.rules.with_quiet_now(now, found)
            delay = self._delay_min(found, shown["start_at"], delay_step_min, now)
        # nor is it "now" when its place has been given to another machine
        until = shown["start_now_until"] if delay == 0 else None
        return {
            **{k: shown[k] for k in RECOMMENDED},
            "state": shown["state"] if there else "none",
            "delay_min": delay,
            "start_now": until is not None,
            "start_now_until": until,
        }

    @staticmethod
    def _shown(
        asked: ProgramNeed, schedule: Schedule | NoSolution, now: datetime
    ) -> tuple[ProgramNeed, dict]:
        """(the need with the program flexd has chosen, its time for describe())"""
        if isinstance(schedule, NoSolution):
            return asked, {asked.id: Shown(None, str(schedule))}
        name = schedule.programs.get(asked.id)
        found = next((v for v in asked.variants if v.program.id == name), asked)
        start, why = schedule.start_for(found), schedule.reasons.get(found.id)
        if start and start < now:  # its step has begun
            start = now if found.may_start(now) else None
            why = why or (None if start else PLANNING)
        return found, {found.id: Shown(start, why)}

    def _answer(
        self, asked: ProgramNeed, there: ProgramNeed | None, now: datetime
    ) -> Answer:
        """The starts with this need, in the place of `there`. Whoever asks the same again gets
        the same ones, as long as nothing has changed in the house and in the plan."""
        schedule = self.scheduler.planner.schedule
        key = self.registry.snapshot(now).generation, there and there.id, asked.planned
        self._answers = {
            k: a
            for k, a in self._answers.items()
            if a.schedule is schedule and now < a.until
        }
        if key in self._answers:
            return self._answers[key]
        if len(self._questions) >= MAX_ASKED:
            raise NoAnswer("too many questions at once; ask again")

        def ask(now: datetime) -> tuple[list, list]:
            house = self.registry.snapshot(now)
            others = [n for n in house.as_shown if not there or n.id != there.id]
            return house.demands, [*others, asked]

        async def solve() -> Schedule | NoSolution:
            async with self._asking:  # one by one: there is room for a few questions
                try:
                    return await self.scheduler.what_fits(ask)
                except NoSolution as exc:
                    return exc
                except (StaleInputs, PlanRejected) as exc:
                    raise NoAnswer(str(exc)) from exc
                except TimeoutError as exc:
                    raise NoAnswer(
                        "EMHASS is busy or takes too long; ask again"
                    ) from exc
                except httpx.HTTPError as exc:
                    why = f"EMHASS gives no answer ({type(exc).__name__})"
                    raise NoAnswer(why) from exc

        def is_over(task: asyncio.Task) -> None:
            self._questions.discard(task)
            failed = task.cancelled() or task.exception()
            if failed and self._answers.get(key) is answer:  # no answer to keep
                del self._answers[key]

        answer = Answer(schedule, now + ANSWER_HOLDS, asyncio.create_task(solve()))
        self._questions.add(answer.task)
        answer.task.add_done_callback(is_over)
        self._answers[key] = answer
        return answer

    @undoable
    def announce(self, device: str, *, source: str, **wishes) -> tuple[dict, bool]:
        """(need, is it new). `announced` in it says whether this was `new`, has `changed`
        the need that was there, or left it `unchanged`."""
        now, then = self.clock(), wishes.pop("then", None)
        before = drum = None
        if then is not None:
            drum = self.devices.full(now).get(device)
            before = self.devices.check_follower(device, then, now, **wishes)
        with self._meters.at_rest(device, now) as end_run:
            # one that is refused ends nothing
            wishes["instead_of"] = end_run and end_run.need
            need, how = self.devices.announce(device, source=source, now=now, **wishes)
            if end_run and how == "new":
                with journal.follows():  # its meter knew already
                    end_run(now)
            if how == "new":
                self.devices.note_drum(need, now)
        follower = then and self._then(need, then, source, how, before, drum, now)
        if wishes.get("take") and how != "new":  # there may be a time already
            self.devices.take_times(now)
            need = self.devices.find(need.id, now)
        answer = self.device_view.describe(need, now) | {"announced": how}
        if follower:
            answer["then"] = follower
        return answer, how == "new"

    def _then(
        self, need: ProgramNeed, device: str, source: str, how: str, before, drum, now
    ) -> str:
        """The need of the machine that takes the load over; one for each load. `before`:
        the need as it was, and `drum` the load that was in the machine, for when that is
        refused: both or none."""
        known = follower_of(self.registry.program_needs(now), need.id)
        if known is not None:
            if known.load != need.load:
                self.registry.update_program_need(known.id, now, load=need.load)
            return known.id
        wishes = {"after": need.id, "load": need.load, "another": True}
        try:
            return self.announce(device, source=source, **wishes)[0]["id"]
        except Refused:
            if how == "new":
                self.devices.cancel(need.id, now=now)
                if drum:
                    self.registry.update_program_need(drum.id, now, taken_out=False)
            elif before is not None:
                self.registry.update_program_need(need.id, now, **before)
            raise

    @staticmethod
    def announced_since(said: dict, now: dict) -> str:
        """`announced` for somebody who has waited for the times: `changed-since` when
        another one has announced other wishes meanwhile."""

        def wishes(need: dict) -> list:
            chosen_by_flexd = need["state"] == "open" and need["programs"]
            keys = "ready_by", "not_before", "after", "transfer_min"
            return [None if chosen_by_flexd else need["program"], *map(need.get, keys)]

        same = wishes(said) == wishes(now)
        return said["announced"] if same else "changed-since"

    def reading(self, device: str, watts: float, at: str | None = None) -> None:
        """What the machine's meter says it draws, since `at` or now."""
        now = self.clock()
        if not (is_number(watts) and 0 <= watts <= MAX_POWER_W):
            raise Invalid(f"watts must be 0 to {MAX_POWER_W:.0f}, got {watts!r}")
        when = now if at is None else past_instant(at, "at", now)
        self._meters.feed(device, float(watts), at=when, now=now)

    def tick(self) -> None:
        """The end of a run a meter saw is only known some minutes later."""
        self._meters.tick(self.clock())
        with self._saying:  # not between a machine and the run it was reported for
            for device in self.devices.forget_past_trial(self.clock()):
                self._meters.forget(device)
        self._fault(self.clock())

    @undoable
    def name_learned(self, device: str, learned: str, program: str) -> dict:
        """These runs a meter saw were this program."""
        return self.catalog.name_learned(device, learned, program)

    @undoable
    def forget_learned(self, device: str, learned: str) -> None:
        self.catalog.forget_learned(device, learned)

    @undoable
    def choose(self, device: str, program: str, *, source: str) -> dict:
        """The program of the load that waits, and of all that are announced without one."""
        self.devices.choose(device, program, source=source, now=self.clock())
        return self.catalog.describe_device(device)

    # `need` is the id of a need, or of a device for its newest one

    @undoable
    def set_start(
        self,
        need: str,
        start: str | None,
        *,
        in_min: float | None = None,
        program: str | None = None,
    ) -> dict:
        """The household has taken this time: ISO 8601, HH:MM, "suggested" or "now", or a
        delay from now in minutes. `program`: another one than the suggested."""
        if in_min is not None:
            start = (self.clock() + timedelta(minutes=in_min)).isoformat()
        return self._report(self.devices.set, need, start=start, program=program)

    @undoable
    def running(
        self,
        need: str,
        *,
        source: str,
        started_at: str | None = None,
        program: str | None = None,
        name: str | None = None,
        power_w: float | None = None,
        duration_min: float | None = None,
        which: str | None = None,
    ) -> dict:
        """`power_w` and `duration_min`: for a machine nobody has described."""
        now = self.clock()
        since = started_at and past_instant(started_at, "started_at", now)
        if not (name is power_w is duration_min is None):
            size = {"power_w": power_w, "duration_min": duration_min}
            self.devices.take_in(need, name=name, program=program, now=now, **size)
        said = {"source": source, "started_at": since, "program": program}
        said["which"] = which
        try:
            return self._report(self.devices.running, need, **said)
        except Unknown as exc:
            if self.catalog.knows(need):  # but not the program
                raise
            raise Unknown(f"{exc}. Or, {SAY_BOTH}") from exc

    @undoable
    def loaded(self, need: str, *, source: str, moved_over: bool = False) -> dict:
        """A load that waited is in the machine now, and whoever put it in does what flexd
        says. `moved_over`: what was in there before goes on in the next machine at the
        same moment, washing in the dryer."""
        now = self.clock()
        found = self.devices.find(need, now)
        with self._meters.at_rest(found.device, now) as end_run:
            # a run its meter took for this load
            if found.has_waited and end_run and end_run.need == found.id:
                with journal.follows():  # its meter knew already
                    end_run(now)
        if self._meters.draws(found.device):
            raise Conflict(f"{found.device} runs, says its meter")
        before = moved_over and self.devices.full(now).get(found.device)
        then = None
        if before and before.id != found.id:  # else it was somebody else's washing
            then = follower_of(self.registry.program_needs(now), before.id)
        self.devices.loaded(need, now=now)  # refused, or all of it
        if then:
            self.running(then.id, source=source)
        return self.need(need)

    @undoable
    def go_first(self, need: str) -> dict:
        """Before the other loads that wait for its machine."""
        return self._report(self.devices.go_first, need)

    @undoable
    def done(self, need: str, *, if_running: bool = False) -> dict:
        return self._report(self.devices.done, need, if_running=if_running)

    @undoable
    def taken_out(self, need: str) -> dict:
        """The machine is empty again, also when its meter does not know yet that it is
        over."""
        found = self.devices.find(need, self.clock())
        with self._meters.at_rest(found.device, self.clock()) as end_run:
            if end_run and end_run.need == found.id:
                with journal.follows():
                    end_run(self.clock())
        return self._report(self.devices.taken_out, need)

    @undoable
    def remind(self, need: str, *, in_min: float = REMIND_MIN) -> dict:
        if not 0 < in_min <= 12 * 60:
            raise Invalid("in_min must be more than 0 and at most half a day")
        return self._report(self.devices.remind, need, in_min=in_min)

    def messages(self, *, starts: bool = False) -> list[dict]:
        """What somebody has to know now, for the `household` or for the `keeper` of flexd.
        The same id is the same message; one that is not in here any more was answered or is
        no longer true. `starts`: see DeviceView.messages."""
        now = self.clock()
        fault = self._fault(now)
        told = for_the_keeper(fault, self._fault_since or now, now, self.catalog.words)
        return self.device_view.messages(now, starts=starts) + told

    def _problem(self, state: str, evcc: dict | None) -> dict | None:
        token_problem = self._driver.token_problem if self._driver else None
        return problem(state, self.scheduler, evcc, token_problem)

    def _fault(self, now: datetime) -> dict | None:
        """What is wrong, and since when it has been seen (`tick` looks every minute)."""
        evcc = self.evcc and self.evcc.said(now)
        fault = self._problem(self.state(now), evcc)
        self._fault_since = (self._fault_since or now) if fault else None
        return fault

    @undoable
    def answer(self, message: str, do: str) -> dict:
        """What somebody says to a message. The first answer counts; one to a message that
        was answered, or is no longer true, is refused and changes nothing."""
        with self.devices.held():  # nobody changes what was read
            said = self._still_true(message, do)
            need = said["need"]
            if do == "moved-over":
                return self.running(said["id"].split("~")[1], source=BY_HAND)
            if do == "running":
                return self.running(need, source=BY_HAND)
            if do == "remind":
                return self.remind(need)
            if do == "cancel":
                return self.cancel(need)
        return self.taken_out(need)  # the meters come first; twice is the same

    def _still_true(self, message: str, do: str) -> dict:
        found = self.device_view.messages(self.clock(), starts=True)
        current = {ring(m): m for m in found}
        said = current.get(ring({"id": message}))
        # who has read of another machine means that one
        if said is None or do == "moved-over" and said["id"] != message:
            raise Conflict("somebody has answered already, or it is over")
        if do not in (a["do"] for a in said["answers"]):
            raise Invalid(f"{do!r} is no answer to this message")
        return said

    def news(
        self, client: str, messages: list[dict] | None = None, *, again: bool = False
    ) -> dict:
        """For a client that hands messages on: `new` ones since it asked last, those that
        have `changed` (no reason to ring again), and those that are `gone`. After a restart
        of flexd it gets the ones that still count again. `messages`: the ones it wants,
        messages() when left out. `again`: it may have missed some, so those that it had and
        that still count come once more, as `changed`."""
        messages = self.messages() if messages is None else messages
        # A message that is gone leaves its tag without an id. One that asks keeps its place,
        # whoever else turns up
        now = self.clock()
        self._handed = {
            c: kept for c, kept in self._handed.items() if now - kept[0] < SILENT
        }
        if client not in self._handed and len(self._handed) >= MAX_CLIENTS:
            raise Conflict(f"{MAX_CLIENTS} clients hand messages on already")
        _, had = self._handed.get(client, (now, {}))
        current = {ring(m): m for m in messages}
        if not self.rules.is_anybody_there(self.clock()):  # a client may come late
            waits = {k for k, m in current.items() if not m["at_night"]}
            current = {k: m for k, m in current.items() if k in had or k not in waits}
        tags = {m["tag"] for m in current.values()}
        gone = {
            m["tag"]: m["to"]
            for m in had.values()
            if ("id" in m or again) and m["tag"] not in tags
        }
        news = {
            "new": [m for k, m in current.items() if k not in had],
            "changed": [
                m for k, m in current.items() if k in had and (again or had[k] != m)
            ],
            "gone": [{"tag": tag, "to": to} for tag, to in gone.items()],
        }
        before = {k: {"tag": m["tag"], "to": m["to"]} for k, m in had.items()}
        kept = dict([*(before | current).items()][-MAX_HANDED:])
        self._handed[client] = now, kept
        return news

    def exceptions(self) -> dict:
        return self.rules.exceptions(self.clock())

    @undoable
    def set_exception(
        self, kind: str, *, until: str | None = None, since: str | None = None
    ) -> dict:
        """`quiet` until a time (no machine runs), `away` until a date (nor is anybody told
        anything) or `holidays` (every day is a Sunday for at_home). It ends by itself, or
        now without `until`."""
        now = self.clock()
        return self.devices.set_exception(kind, until=until, since=since, now=now)

    def at_a_glance(self) -> dict:
        """For a wall display: what somebody has to do now, and what runs."""
        now = self.clock()
        return {"now": self.rules.iso(now)} | self.device_view.at_a_glance(now)

    def _keep_press(self, name: str | None, noted: dict) -> None:
        now = self.clock()

        def is_settled(at: datetime, before: dict) -> bool:
            too_late = now - at > CAN_UNDO + LATE_PRESS
            return too_late or any(
                changes.keys() & noted.get(put_back, {}).keys()
                for put_back, changes in before.items()
            )

        self._presses.pop(name, None)
        kept = {k: p for k, p in self._presses.items() if not is_settled(*p)}
        if name is not None:
            kept[name] = now, noted
        self._presses = dict([*kept.items()][-MAX_PRESSES:])

    def undo(self, name: str) -> None:
        """What a press has changed for a machine or as an exception, for a minute. Not what a
        machine has done meanwhile, nor what was sent to others. Refused when somebody has
        changed the same since."""
        with self._saying:
            at, noted = self._presses.pop(name, (None, None))
            now = self.clock()
            if at is None or now - at > CAN_UNDO + LATE_PRESS:
                raise Conflict(
                    "there is nothing to take back: a minute has passed, or somebody has "
                    "said something else since"
                )
            self.devices.take_back(noted, now)

    def make_link(self, view: str, name: str, *, token: str | None = None) -> dict:
        """`token`: the one of flexd with which somebody asks for it."""
        return self.links.make(view, name, self.rules.iso(self.clock()), token)

    @undoable
    def cancel(self, need: str) -> dict:
        return self._report(self.devices.cancel, need)

    def _report(self, action: Callable[..., ProgramNeed], need: str, **details) -> dict:
        now = self.clock()
        return self.device_view.describe(action(need, now=now, **details), now)

    def list_devices(self) -> list[dict]:
        return self.device_view.list_devices(self.clock())

    def list_energy(self) -> list[dict]:
        """The needs that are neither a run of a machine nor a car."""
        others = [d for d in self.list_demands() if d.type != "ev"]
        return [self._describe(d, self.clock()) for d in others]

    @staticmethod
    def _due(need: dict) -> datetime:
        """Nobody waits for a machine that is only watched."""
        by = need["ready_by"]
        return datetime.fromisoformat(by) if by else datetime.max.replace(tzinfo=UTC)

    def list_needs(self, ended: bool = False) -> list[dict]:
        """Every need in the house, energy and programs, the earliest deadline first."""
        now = self.clock()
        house = self.registry.snapshot(now)  # both kinds from one moment
        needs = [self._describe(d, now) for d in house.demands]
        needs += self.device_view.describe_all(house.programs, now, ended=ended)
        return sorted(needs, key=lambda n: (self._due(n), n["id"]))

    def _describe(self, d: Demand, now: datetime) -> dict:
        planned, _ = self.setpoint(d.id, now)
        return {
            "id": d.id,
            "device": None,
            "type": d.type,
            "name": d.name,
            "source": d.source,
            "state": State.OPEN,
            "ready_by": self.rules.iso(d.deadline),
            "not_before": self.rules.iso(d.window_start),
            "on": bool(planned and planned.on),
            "pending": planned is None,  # not solved for yet
            "requirement": {
                "kind": "energy",
                "remaining_wh": d.energy_target_wh,
                "min_w": d.p_min_w,
                "max_w": d.nominal_power_w,
                "modulating": d.modulating,
            },
        }

    def newest_need(self, device: str) -> dict | None:
        return self.device_view.newest(device, self.clock())

    # -- the plan --------------------------------------------------------------------
    def state(self, now: datetime | None = None) -> str:
        """One word for people and automations: the last cycle's result when it brought no
        plan, else the age of the adopted plan (`ok`, `stale`, `no-run`). It explains
        the setpoints and does not gate them: see PlanView.usable for the reason."""
        last = self.scheduler.last_result
        if last in (*FAILED, "skipped"):
            return last
        return self.view.state(now=now or self.clock())

    def status(self, now: datetime | None = None) -> tuple[str, str | None]:
        """state(), and why, where the last cycle has a reason."""
        return self.state(now), self.scheduler.last_reason

    def plan(self) -> dict:
        return {**(self.view.raw_plan or {}), "flexd_meta": {"state": self.state()}}

    def demand_plan(self, demand_id: str) -> dict:
        """setpoint() in words for clients that read JSON. `pending`: registered and not
        solved for yet. `valid_until`: the value holds until then if flexd falls
        silent."""
        dv, status = self.setpoint(demand_id)
        if status == "unknown":
            raise Unknown("unknown demand")
        return {
            "setpoint_w": dv.setpoint_w if dv else 0,
            "on": bool(dv and dv.on),
            "clamped": bool(dv and dv.clamped),
            "truncated": bool(dv and dv.truncated),
            "unschedulable": bool(dv and dv.unschedulable)
            or self.scheduler.unmet.has(self.registry.get(demand_id)),
            "state": self.state(),
            "pending": dv is None,
            "expired": status == "expired",
            "valid_until": dv and dv.valid_until,
        }

    def setpoint(
        self, demand_id: str, now: datetime | None = None
    ) -> tuple[DemandView | None, str]:
        """What the device behind a demand may do now; a car whose reserve is charged first
        has one charger with one name."""
        now = now or self.clock()
        if self.registry.get(demand_id) and (reserve := self._reserve_of(demand_id)):
            if now < reserve.deadline:
                return self._setpoint_of(reserve.id, now)
        return self._setpoint_of(demand_id, now)

    def _setpoint_of(
        self, demand_id: str, now: datetime
    ) -> tuple[DemandView | None, str]:
        """What the device behind a demand may do now, for every transport the same.
        The word says why: "unknown", "expired", "pending" (not solved for yet),
        "outside-window" or "ok".

        The registry has the last word, because the plan may still hold a slot for a
        demand that was withdrawn, has ended, or was registered again since: the
        revision names the run it was solved for. The window is checked too, as a slot
        runs to its end and could outlive the deadline."""
        now = now or self.clock()
        demand = self.registry.get(demand_id)
        if demand is None:
            return None, "unknown"
        if demand.expires_at <= now:
            return OFF, "expired"
        dv = self.view.demand_view(demand_id, now=now)
        if (
            dv is None
            or (dv.revision is not None and demand.revision > dv.revision)
            # declared again with other limits since the solve: that value is not for it
            or not can_draw(dv.setpoint_w, demand.nominal_power_w, demand.lowest_w)
        ):
            return None, "pending"
        opens = demand.window_start
        closed = is_quiet(demand.quiet, now, now + timedelta(seconds=1))
        if (opens is not None and now < opens) or now >= demand.deadline or closed:
            return OFF, "outside-window"
        if dv.valid_until is not None:
            soon = [begins for begins, _ in demand.quiet if begins > now]
            end = min(dv.valid_until, demand.deadline, demand.expires_at, *soon)
            dv = replace(dv, valid_until=end)
        return dv, "ok"

    async def solve(self) -> str:
        """All who ask before it begins share it, so that nobody can make a long queue."""
        result = await asyncio.shield(self.scheduler.next_cycle())
        return result or self.scheduler.last_result

    async def health(self) -> dict:
        answers = self._driver is None or await self._driver.healthy()
        return {"status": "ok", "emhass": "ok" if answers else "down"}

    async def overview(self) -> dict:
        """Is it working, since when, and what to do if not; the cars, and what the plan
        says about this moment."""
        # first: it takes its time, and the rest is of one moment
        emhass = "ok" if self._driver is None else await self._driver.reach()
        now, iso, cycle = self.clock(), self.rules.iso, self.scheduler
        state, made_at = self.state(now), self.view.adopted_at
        cars, evcc = self.list_cars(), self.evcc and self.evcc.said(now)
        # it may have gone since the last cycle
        wrong = "down" if emhass == "down" else state
        return {
            "now": iso(now),
            "timezone": self.rules.tz.key,
            "currency": self._currency or (evcc and evcc["currency"]),
            "state": state,
            "emhass": emhass,
            "problem": self._problem(wrong, evcc),
            "cycle": {
                "at": iso(cycle.last_at),
                "result": cycle.last_result,
                "reason": cycle.last_reason,
            },
            "plan": made_at
            and {"made_at": iso(made_at), "usable_until": iso(self.view.usable_until)},
            "house": at_the_moment(self._timeline(cars, now), now),
            "cars": cars,
            "evcc": evcc,
            # the house's own automation, when it asks EMHASS through flexd
            "caller": self.scheduler.follows
            and {"last": iso(cycle.caller.last)}
            or None,
        }

    def house_values(
        self, now: datetime | None = None
    ) -> tuple[dict[str, int], datetime | None, datetime | None]:
        """What the plan says for the house at this moment, until when that plan is in
        force, and when its next step begins. No values: there is none."""
        now = now or self.clock()
        values = house_values(self.view, now)
        steps = self.view.column(FLOWS["house"], now)
        ahead = [at for a, b, _ in steps for at in (a, b) if at > now]
        if values:
            # a night without sun, or a load less than before: whoever reads hears of it
            gone = {k: 0 for k in self.house_names if k.endswith("_w")}
            values = gone | values
            self.house_names = tuple(values)
        until = min(self.view.usable_until, max(ahead)) if values and ahead else None
        return values, until, min(ahead, default=None)

    def lead_again(self) -> None:
        """The house's automation asks EMHASS itself again, or not at all: flexd asks by
        itself from now on."""
        if self.scheduler.caller is not None:
            self.scheduler.caller.leave()
        self.scheduler.notify_change()

    def timeline(self) -> dict:
        """The next 24 hours: when each machine, demand and fixed load draws power, sun,
        house, battery and grid, and the price."""
        return self._timeline(self.list_cars(), self.clock())

    def _timeline(self, cars: list[dict], now: datetime) -> dict:
        loads = self.view.loads
        return timeline(
            self.list_needs(),
            self.catalog.names(),
            cars,
            self.view,
            (self.load_names + [""] * loads)[:loads],
            now,
            self.rules.iso,
        )
