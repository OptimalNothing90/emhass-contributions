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
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

from pydantic import ValidationError

from flexd.config import DeviceDefinition
from flexd.device_types import DEVICE_TYPES
from flexd.devices import DeviceManager, as_json, past_instant
from flexd.errors import Conflict, Invalid, Unknown
from flexd.explain import reasons, run_costs
from flexd.meters import Meters
from flexd.models import (
    CONFIG,
    MAX_POWER_W,
    Demand,
    is_number,
    utcnow,
)
from flexd.needs import PLANNING, ProgramNeed, State
from flexd.overview import problem, timeline
from flexd.plan_view import DemandView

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
        fixed_loads: int = 0,
        default_ttl_s: int = 3600,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.registry, self.view, self.scheduler = registry, view, scheduler
        self.devices = devices or DeviceManager([], tz="UTC", registry=registry)
        self._driver, self._standing = driver, standing
        self._fixed_loads = fixed_loads
        self._meters = Meters(self.devices)
        self.settings, self._ttl_s, self.clock = settings, default_ttl_s, clock

    # -- energy ----------------------------------------------------------------------
    def is_standing(self, demand_id: str) -> bool:
        return self._standing is not None and self._standing.is_standing(demand_id)

    def _saved(self, before: Demand | None, saved: Demand) -> Demand:
        """Solve again, unless nothing is new and the last cycle went well."""
        if self.scheduler.last_result != "ok" or not saved.prolongs(before):
            self.scheduler.notify_change()
        return saved

    def register(self, demand: Demand) -> Demand:
        """A new demand, or new values for one this source owns."""
        if self.is_standing(demand.id):
            # reserved even while no window is open, or a client could take the id
            raise Conflict(f"{demand.id} is a standing demand; correct it with PUT")
        if self.devices.knows(demand.id):
            raise Conflict(f"{demand.id} is a device; announce it instead")
        before = self.registry.get(demand.id)
        return self._saved(before, self.registry.upsert(demand, now=self.clock()))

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
        hours = self._standing.correct(
            demand_id,
            remaining_wh=remaining_wh,
            nominal_power_w=power_w,
            now=self.clock(),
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
        self, device: str, definition: dict, **how: bool
    ) -> tuple[dict, bool]:
        """(device, is it new). `how`: see DeviceManager.save_device."""
        return self.devices.save_device(device, definition, now=self.clock(), **how)

    def remove_device(self, device: str) -> None:
        self.devices.remove_device(device, now=self.clock())

    @staticmethod
    def device_types() -> dict[str, dict]:
        """The machines flexd knows: what a definition with nothing but the type becomes."""
        return {kind: as_json(DeviceDefinition(type=kind)) for kind in DEVICE_TYPES}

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
            house = self.registry.program_needs(now)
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
            fits = [k for k in steps if found.may_start(now + k * step)]
            answer["delay_min"] = fits[0] * delay_step_min if fits else None
        return answer

    def explain(self, need: str) -> dict:
        """Why a need has the time it has, and what other starts would cost."""
        now = self.clock()
        found = self.devices.find(need, now)
        answer = self.devices.describe(found, now)
        costs = {}
        if found.state in (State.OPEN, State.SET) and self.view.usable(now):
            costs = run_costs(
                found,
                start=self.scheduler.planner.schedule.start_of(found.id),
                shown=answer["start_at"],
                records=self.view.records(),
                step=self.view.timestep,
                now=now,
            )
        if "by_start" in costs:
            hours = costs["by_start"].items()
            costs["by_start"] = {self.devices.iso(t): cost for t, cost in hours}
        limits = self.scheduler.planner.limits_of(found.device)
        return answer | {"costs": costs, "because": reasons(answer, costs, limits)}

    def announce(self, device: str, *, source: str, **wishes) -> tuple[dict, bool]:
        """(need, is it new)."""
        now = self.clock()
        need, new = self.devices.announce(device, source=source, now=now, **wishes)
        return self.devices.describe(need, now), new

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
        self, need: str, start: str | None, *, in_min: float | None = None
    ) -> dict:
        """The household has taken this time: ISO 8601, HH:MM, "suggested" or "now", or a
        delay from now in minutes."""
        if in_min is not None:
            start = (self.clock() + timedelta(minutes=in_min)).isoformat()
        return self._report(self.devices.set, need, start=start)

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
        """The needs that are no run of a machine."""
        return [self._describe(d, self.clock()) for d in self.list_demands()]

    def list_needs(self, ended: bool = False) -> list[dict]:
        """Every need in the house, energy and programs, the earliest deadline first."""
        now = self.clock()
        house = self.registry.snapshot(now)  # both kinds from one moment
        needs = [self._describe(d, now) for d in house.demands]
        needs += self.devices.describe_all(house.programs, now, ended=ended)
        return sorted(
            needs, key=lambda n: (datetime.fromisoformat(n["ready_by"]), n["id"])
        )

    def _describe(self, d: Demand, now: datetime) -> dict:
        planned, _ = self.setpoint(d.id, now)
        return {
            "id": d.id,
            "device": None,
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
            or (demand.modulating and 0 < dv.setpoint_w < demand.p_min_w * 0.99)
        ):
            return None, "pending"
        opens = demand.window_start
        if (opens is not None and now < opens) or now >= demand.deadline:
            return OFF, "outside-window"
        if dv.valid_until is not None:
            end = min(dv.valid_until, demand.deadline, demand.expires_at)
            dv = replace(dv, valid_until=end)
        return dv, "ok"

    async def solve(self) -> str:
        return await self.scheduler.run_once()

    async def health(self) -> dict:
        answers = self._driver is None or await self._driver.healthy()
        return {"status": "ok", "emhass": "ok" if answers else "down"}

    async def overview(self) -> dict:
        """Is it working, since when, and what to do if not."""
        now, iso, cycle = self.clock(), self.devices.iso, self.scheduler
        state, made_at = self.state(now), self.view.adopted_at
        emhass = "ok" if self._driver is None else await self._driver.reach()
        # it may have gone since the last cycle
        wrong = "down" if emhass == "down" else state
        return {
            "now": iso(now),
            "timezone": self.devices.timezone,
            "state": state,
            "emhass": emhass,
            "problem": problem(wrong, cycle),
            "cycle": {
                "at": iso(cycle.last_at),
                "result": cycle.last_result,
                "reason": cycle.last_reason,
            },
            "plan": made_at
            and {"made_at": iso(made_at), "usable_until": iso(self.view.usable_until)},
        }

    def timeline(self) -> dict:
        """The next 24 hours: when each machine, demand and fixed load draws power, and
        the price."""
        return timeline(
            self.list_needs(),
            self.devices.names(),
            self.view,
            self._fixed_loads,
            self.clock(),
            self.devices.iso,
        )
