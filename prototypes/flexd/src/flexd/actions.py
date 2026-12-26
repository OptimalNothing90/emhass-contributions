"""Everything a client can do with flexd, once. REST, the simple API, MQTT and evcc turn
their messages into one of these calls and its answer or errors.Refused back into
theirs; checks, wording and side effects live here.

Words: a **device** is a machine that runs programs. A **need** is what the house wants
done by a time: one run of a device, or a **demand**, an amount of energy a client
sends. The **plan** is EMHASS's answer for all of them. A template is an older way to
send a demand, a standing demand one that flexd.yaml repeats every day.
"""

import asyncio
import contextlib
import itertools
import math
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from pydantic import ValidationError

from flexd import what_if
from flexd.cars import BY_HAND, EVCC, cars
from flexd.config import DeviceDefinition
from flexd.device_types import DEVICE_TYPES
from flexd.devices import DeviceManager, as_json, in_short, past_instant
from flexd.emhass_driver import NoSolution, PlanRejected
from flexd.errors import Conflict, Invalid, NoAnswer, Unknown
from flexd.explain import reasons, run_costs
from flexd.meters import Meters
from flexd.localtime import is_quiet
from flexd.models import (
    CONFIG,
    MAX_ENERGY_WH,
    MAX_POWER_W,
    Demand,
    is_number,
    utcnow,
)
from flexd.needs import PLANNING, ProgramNeed, State
from flexd.overview import at_the_moment, problem, timeline
from flexd.plan_view import DemandView
from flexd.runtime_params import StaleInputs
from flexd.scheduler import Imagined

OFF = DemandView(setpoint_w=0.0, on=False, clamped=False)
# cycle results that leave the adopted plan as it was
FAILED = ("rejected", "down", "stale_inputs")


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
    ):
        self.registry, self.view, self.scheduler = registry, view, scheduler
        self.devices = devices or DeviceManager([], tz="UTC", registry=registry)
        self._driver, self._standing = driver, standing
        self._fixed_loads = fixed_loads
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
        if self.devices.knows(demand_id):
            raise Conflict(f"{demand_id} is a device; announce it instead")

    def register(self, demand: Demand, **how: bool | None) -> Demand:
        """A new demand, or new values for one this source owns. `how`: see
        Registry.upsert."""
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
    ) -> dict:
        """A car that evcc does not know, entered by a person or an agent; again with other
        values to change it (`known`: see Registry.upsert). flexd does not see what it has
        charged."""
        now = self.clock()
        if car.startswith(f"{EVCC}-"):
            raise Conflict(f"{car}: names that begin with evcc- are evcc's")
        opens, due = self.devices.times(ready_by, not_before, now)
        if due <= now:
            raise Invalid("ready_by has passed")
        wanted = {
            "id": car,
            "source": BY_HAND,
            "type": "ev",
            "name": name,
            "energy_target_wh": energy_wh,
            "nominal_power_w": max_w,
            "p_min_w": min_w,
            "modulating": True,
            "window_start": opens,
            "deadline": due,
            "expires_at": due,
        }
        try:
            demand = Demand(**wanted)
        except ValidationError as exc:
            raise Invalid(in_short(exc)) from exc
        self.register(demand, known=known)
        for saved in self.list_cars():
            if saved["id"] == car:
                return saved
        raise Conflict(f"{car} was withdrawn at the same moment")

    def list_cars(self) -> list[dict]:
        """Every car: goal, charge, what the plan has for it (flexd.cars)."""
        now = self.clock()
        reported = self.evcc.cars(now) if self.evcc else []
        demands, iso = self.registry.list_active(now=now), self.devices.iso
        return cars(demands, reported, self.view, self.setpoint, now, iso)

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
            self.registry.delete(demand_id, source=source)
        if tell_mqtt:
            self.scheduler.notify_off(demand_id)
        self.scheduler.notify_change()

    def start_template(self, template_id: str, source: str) -> Demand:
        before = self.registry.get(template_id)
        run = self.devices.start_template(template_id, source=source, now=self.clock())
        return self._saved(before, run)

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

        def planning() -> bool:
            now = self.clock()
            house = self.registry.snapshot(now).live
            needs = self.devices.describe_all(house, now)
            return any(
                n["phase"] == PLANNING and need in (None, n["id"]) for n in needs
            )

        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                if not ask:
                    while planning():
                        await asyncio.sleep(0.5)
                    return
                # a change by somebody else can cost a plan: a second and a third try
                for attempt in range(3):
                    if not planning() and not (fresh and attempt == 0):
                        return
                    await asyncio.shield(self.scheduler.next_cycle())

    def need(self, need: str, *, delay_step_min: int | None = None) -> dict:
        """One need, by its id or as the newest of a device. `delay_step_min` adds
        `delay_min`: what to set as the machine's delay when it counts in such steps, the
        nearest one to the start at which it may run; None when there is none."""
        now = self.clock()
        found = self.devices.find(need, now)
        answer = self.devices.describe(found, now)
        if delay_step_min and answer["start_at"]:
            step = timedelta(minutes=delay_step_min)
            exact = max(datetime.fromisoformat(answer["start_at"]) - now, timedelta(0))
            below = exact // step
            steps = sorted((below, below + 1), key=lambda k: abs(k * step - exact))
            house, planner = self.registry.snapshot(now), self.scheduler.planner
            loads = [
                (d.id, begins, ends, watts)
                for d in house.demands
                for begins, ends, watts, _ in self.view.intervals(d.id)
                if watts > 0
            ]
            fits = [
                k
                for k in steps
                if planner.fits_beside(found, now + k * step, house.live, now, loads)
            ]
            answer["delay_min"] = fits[0] * delay_step_min if fits else None
        return answer

    def _costs(self, need: ProgramNeed, shown: str | None, now: datetime) -> dict:
        if need.state not in (State.OPEN, State.SET) or not self.view.usable(now):
            return {}
        return run_costs(
            need,
            start=self.scheduler.planner.schedule.start_of(need.id),
            shown=shown,
            records=self.view.records(),
            step=self.view.timestep,
            now=now,
        )

    def explain(self, need: str) -> dict:
        """Why a need has the time it has, and what other starts would cost."""
        now = self.clock()
        found = self.devices.find(need, now)
        answer = self.devices.describe(found, now)
        costs = self._costs(found, answer["start_at"], now)
        if "same_cost" in costs:
            same = costs["same_cost"].items()
            costs["same_cost"] = {name: self.devices.iso(t) for name, t in same}
        if "by_start" in costs:
            hours = costs["by_start"].items()
            costs["by_start"] = {self.devices.iso(t): cost for t, cost in hours}
        limits = self.scheduler.planner.limits_of(found.device)
        return answer | {"costs": costs, "because": reasons(answer, costs, limits)}

    # -- questions: nothing is changed or written ------------------------------------
    async def _imagine(self, ask) -> list[Imagined | NoSolution]:
        try:
            return await self.scheduler.imagine(ask)
        except (StaleInputs, PlanRejected) as exc:
            raise NoAnswer(str(exc)) from exc
        except TimeoutError as exc:
            raise NoAnswer("EMHASS is busy or takes too long; ask again") from exc
        except httpx.HTTPError as exc:
            raise NoAnswer(f"EMHASS gives no answer ({type(exc).__name__})") from exc

    async def what_if(self, demand: Demand) -> dict:
        """The plan if this demand were registered, or registered anew: its slots, what
        the house would pay more, and what would move. Refused like a registration."""
        self._check_id(demand.id)
        live: list[ProgramNeed] = []

        def ask(now: datetime) -> list:
            if min(demand.expires_at, demand.deadline) <= now:
                raise Invalid("its deadline or expires_at has passed")
            new = self.registry.as_if_registered(demand, now)
            house = self.registry.snapshot(now)
            live.extend(house.as_shown)
            others = [d for d in house.demands if d.id != demand.id]
            return [(house.demands, live), ([*others, new], live)]

        before, after = await self._imagine(ask)
        return what_if.with_demand(demand, before, after, live, self.devices.iso)

    async def what_if_energy(
        self,
        *,
        energy_wh: float,
        power_w: float,
        ready_by: str,
        not_before: str | None = None,
        instead_of: str | None = None,
    ) -> dict:
        """what_if() for somebody who speaks of kWh and a time: any power up to `power_w`.
        `instead_of`: the id of a demand this would take the place of."""
        there = {d.id: d for d in self.registry.list_active(now=self.clock())}
        if instead_of is not None and instead_of not in there:
            raise Unknown(f"unknown demand {instead_of!r}")
        name = instead_of or next(
            i for n in itertools.count(1) if (i := f"what-if-{n}") not in there
        )
        opens, due = self.devices.times(ready_by, not_before, self.clock())
        try:
            demand = Demand(
                id=name,
                source=there[name].source if instead_of else "what-if",
                energy_target_wh=energy_wh,
                nominal_power_w=power_w,
                window_start=opens,
                deadline=due,
                expires_at=due,
                modulating=True,
            )
        except ValidationError as exc:
            raise Invalid(in_short(exc)) from exc
        return await self.what_if(demand)

    async def choices(self, need: str) -> dict:
        """A few other starts for a machine that waits, `now` among them, and the best one
        with each other program that will do. What each would cost more than the
        suggested one, with everything else planned around it and every rule kept."""
        iso, shown = self.devices.iso, None
        others_live: list[ProgramNeed] = []
        # (as this, start, the house with it if it may start then)
        tries: list[tuple[ProgramNeed, datetime | None, list | None]] = []

        def ask(now: datetime) -> list:
            nonlocal shown, found
            found = self.devices.find(need, now)
            if found.state is not State.OPEN:
                raise Conflict(
                    f"{found.id} is {found.state}; there is nothing to choose"
                )
            shown = self.devices.describe(found, now)["start_at"]
            taken = shown and datetime.fromisoformat(shown)
            variants = [
                v for v in found.still_fitting(now) if v.program.id != found.program.id
            ]
            # the ones the plan has found to be cheap, when there are many
            known = self.scheduler.planner.schedule.tried.get(found.id, {})
            variants.sort(key=lambda v: known.get(v.program.id, (now, math.inf))[1])
            found = found.on(found.program)
            costs = self._costs(found, shown, now).get("by_start", {})
            starts = what_if.other_starts(costs, taken, now)
            house = self.registry.snapshot(now)
            others_live.extend(n for n in house.as_shown if n.id != found.id)

            def with_this(this: ProgramNeed) -> list[ProgramNeed]:
                return [this if n.id == found.id else n for n in house.as_shown]

            def only_at(at: datetime) -> list[ProgramNeed]:
                # What a run draws before the plan begins is in no plan. Now is then the
                # first step, a few minutes from now.
                begins = self.scheduler.plan_begins(now)
                if at < begins and found.may_start(begins):
                    at = begins
                due = at + found.program.duration
                limits = {"not_before": at, "ready_by": due}
                return with_this(found.model_copy(update=limits))

            tries.extend(
                (v, None, with_this(v)) for v in variants[: what_if.OTHER_STARTS]
            )
            tries.extend(
                (found, at, only_at(at) if found.may_start(at) else None)
                for at in starts
            )
            can = taken and found.may_start(taken)
            houses = [only_at(taken) if can else with_this(found)]
            houses += [asked for _, _, asked in tries if asked]
            return [(house.demands, h) for h in houses]

        found = self.devices.find(need, self.clock())
        before, *plans = await self._imagine(ask)
        others, answers = [], iter(plans)
        for this, at, asked in tries:
            plan = next(answers) if asked else None
            if at is None and not isinstance(plan, NoSolution):
                at = plan.schedule.starts.get(this.id)
            entry = {
                "program": this.program.id,
                "start": iso(at),
                "ready": iso(at and at + this.program.duration),
            }
            if plan is None:
                why = "it may not run then, or would be ready too late"
            elif isinstance(plan, NoSolution):
                why = str(plan)
            else:
                why = plan.schedule.reasons.get(found.id)
            if why:
                entry |= {"fits": False, "reason": why}
            else:
                cost = what_if.extra_cost(before, plan)
                entry |= {"fits": True, "extra_cost": cost}
                if cost is not None:
                    entry["moved"] = what_if.moved(before, plan, others_live, iso)
            others.append(entry)
        return {
            "device": found.device,
            "program": found.program.id,
            "suggested": shown,
            "others": others,
        }

    def announce(self, device: str, *, source: str, **wishes) -> tuple[dict, bool]:
        """(need, is it new). `announced` in it says whether this was `new`, has `changed`
        the need that was there, or left it `unchanged`."""
        now = self.clock()
        with self._meters.at_rest(device, now) as end_run:
            # one that is refused ends nothing
            wishes["instead_of"] = end_run and end_run.need
            need, how = self.devices.announce(device, source=source, now=now, **wishes)
            if end_run and how == "new":
                end_run(now)
        return self.devices.describe(need, now) | {"announced": how}, how == "new"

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

    def name_learned(self, device: str, learned: str, program: str) -> dict:
        """These runs a meter saw were this program."""
        return self.devices.name_learned(device, learned, program)

    def forget_learned(self, device: str, learned: str) -> None:
        self.devices.forget_learned(device, learned)

    # `need` is the id of a need, or of a device for its newest one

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

    def running(
        self,
        need: str,
        *,
        source: str,
        started_at: str | None = None,
        program: str | None = None,
    ) -> dict:
        since = started_at and past_instant(started_at, "started_at", self.clock())
        return self._report(
            self.devices.running,
            need,
            source=source,
            started_at=since,
            program=program,
        )

    def go_first(self, need: str) -> dict:
        """Before the other loads that wait for its machine."""
        return self._report(self.devices.go_first, need)

    def done(self, need: str) -> dict:
        return self._report(self.devices.done, need)

    def cancel(self, need: str) -> dict:
        return self._report(self.devices.cancel, need)

    def _report(self, action: Callable[..., ProgramNeed], need: str, **details) -> dict:
        now = self.clock()
        return self.devices.describe(action(need, now=now, **details), now)

    def list_devices(self) -> list[dict]:
        return self.devices.devices(self.clock())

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
        needs += self.devices.describe_all(house.programs, now, ended=ended)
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
            "ready_by": self.devices.iso(d.deadline),
            "not_before": self.devices.iso(d.window_start),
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
        return self.devices.newest(device, self.clock())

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
            "unschedulable": bool(dv and dv.unschedulable),
            "state": self.state(),
            "pending": dv is None,
            "expired": status == "expired",
            "valid_until": dv and dv.valid_until,
        }

    def setpoint(
        self, demand_id: str, now: datetime | None = None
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
            or dv.setpoint_w > demand.nominal_power_w * 1.01
            or 0 < dv.setpoint_w < demand.lowest_w * 0.99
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
        return await self.scheduler.run_once()

    async def health(self) -> dict:
        answers = self._driver is None or await self._driver.healthy()
        return {"status": "ok", "emhass": "ok" if answers else "down"}

    async def overview(self) -> dict:
        """Is it working, since when, and what to do if not; the cars, and what the plan
        says about this moment."""
        now, iso, cycle = self.clock(), self.devices.iso, self.scheduler
        state, made_at = self.state(now), self.view.adopted_at
        emhass = "ok" if self._driver is None else await self._driver.reach()
        cars, evcc = self.list_cars(), self.evcc and self.evcc.said(now)
        # it may have gone since the last cycle
        wrong = "down" if emhass == "down" else state
        return {
            "now": iso(now),
            "timezone": self.devices.timezone,
            "state": state,
            "emhass": emhass,
            "problem": problem(wrong, cycle, evcc),
            "cycle": {
                "at": iso(cycle.last_at),
                "result": cycle.last_result,
                "reason": cycle.last_reason,
            },
            "plan": made_at
            and {"made_at": iso(made_at), "usable_until": iso(self.view.usable_until)},
            "house": at_the_moment(self._timeline(cars), now),
            "cars": cars,
            "evcc": evcc,
        }

    def timeline(self) -> dict:
        """The next 24 hours: when each machine, demand and fixed load draws power, sun,
        house, battery and grid, and the price."""
        return self._timeline(self.list_cars())

    def _timeline(self, cars: list[dict]) -> dict:
        return timeline(
            self.list_needs(),
            self.devices.names(),
            cars,
            self.view,
            self._fixed_loads,
            self.clock(),
            self.devices.iso,
        )
