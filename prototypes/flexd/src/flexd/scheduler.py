"""Cycle loop: sweep -> materialize standing -> aggregate -> solve -> adopt.

Also writes last_cycle.json debug crumb and exposes a debounced change trigger.
"""

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import httpx

from flexd.aggregator import build_runtimeparams, grid_anchor
from flexd.caller import Caller, Inputs, rounding
from flexd.emhass_driver import NoSolution, PlanRejected
from flexd.fixed_loads import check_complete
from flexd.joint import NO_ANSWER, JointPlanner, Proposal, Schedule
from flexd.models import Demand, utcnow
from flexd.needs import ProgramNeed
from flexd.plan_check import (
    PlanStartMoved,
    check_groups,
    check_on_off,
    check_solution,
    verify_plan_structure,
)
from flexd.runtime_params import MAX_ERROR_BODY_CHARS, StaleInputs
from flexd.storage import write_json

log = logging.getLogger(__name__)

TOGETHER_S = 0.5  # two machines announced one after the other share a solve
# no cycle: the plan before holds until the house's automation asks
NOT_ASKED = "your automation has not asked in this step yet"
CALLER_WAITS_S = 90  # in which the house's automation gets its answer
SHARE_WITH_MACHINES = 0.7  # the rest is for its own request, when that brings no plan
TOO_SHORT_S = 14
LIVE_SHARE = 1 / 3  # of a cycle's time that dry runs must leave
# for the plan a question needs, waiting for a cycle included; also for a cycle of flexd's
# own once the house's automation asks, because its request may have to wait for that
QUESTION_BUDGET_S = 60.0


class Solved(NamedTuple):
    """What the live solve brought; no plan when there is nothing to solve."""

    plan: dict | None
    mapping: dict
    schedule: Schedule
    loads: int = 0  # EMHASS's own ones, before flexd's


class Outdated(PlanRejected):
    """The house has changed since the question. The next cycle asks again."""


class Unmet(NamedTuple):
    """Demands a plan had to do without, and what EMHASS says with them."""

    runs: dict[str, int] = {}  # id -> revision; registered anew it is another one
    why: str = ""

    def has(self, demand: Demand | None) -> bool:
        return demand is not None and self.runs.get(demand.id) == demand.revision


class Scheduler:
    def __init__(
        self,
        *,
        registry,
        driver,
        view,
        standing,
        timestep_min: int,
        horizon_steps: int,
        extra_runtime_params: dict,
        runtime_params_provider=None,
        crumb_path: Path | None = None,
        on_cycle_end=None,
        on_demand_off=None,
        clock=None,
        ts_round: str = "nearest",
        cycle_offset_s: float = 5.0,
        fixed_loads: int = 0,
        solve_without_demands: bool = False,
        joint: JointPlanner | None = None,
        planning_budget_s: float = 300.0,
        caller: Caller | None = None,
    ):
        self.caller = caller  # the house's own automation, when it asks through flexd
        self._registry = registry
        self._driver = driver
        self._view = view
        self._standing = standing
        self._timestep_min, self._step = timestep_min, timedelta(minutes=timestep_min)
        self._horizon = horizon_steps
        self._extra = extra_runtime_params
        self._provider = runtime_params_provider  # None: static dict only
        self._crumb_path = crumb_path
        # for MQTT: async (state, ids whose topics must go, reason) and async (id)
        self._on_cycle_end, self._on_demand_off = on_cycle_end, on_demand_off
        # injectable wall clock: the plan adoption instant is read here
        self._clock = clock or utcnow
        self._clock_injected = clock is not None
        self._ts_round = ts_round  # grid anchor rule, must equal EMHASS method_ts_round
        self._fixed_loads = fixed_loads  # see flexd.fixed_loads
        self._solve_without_demands = solve_without_demands
        self.loads = fixed_loads  # EMHASS's own ones in the plan that is in force
        registry.suggested_programs = lambda at: self.planner.programs_at(at)
        self.planner = joint or JointPlanner(
            driver=driver,
            step=self._step,
            horizon_steps=horizon_steps,
        )
        # a whole cycle: dry runs, retries and the live solve
        self._budget_s = self._has_s = planning_budget_s
        # run_forever fires this many seconds after each grid boundary
        self.cycle_offset_s = cycle_offset_s
        self.debounce_s = 10.0
        self._change_timer: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task] = set()
        self._next: asyncio.Task | None = None  # see next_cycle
        self.last_result: str = "no-run"
        # why the last cycle was stale_inputs or rejected; None on every other result
        self.last_reason: str | None = None
        self.last_at: datetime | None = None
        self.last_error: PlanRejected | None = None  # tells the kinds of rejected apart
        self.unmet = Unmet()  # by the plan in force
        self._cycle_lock = asyncio.Lock()
        # for the REST handlers, which run in threads of their own
        self._loop: asyncio.AbstractEventLoop | None = None

    # what follows from a plan (Actions.adopted)
    on_adopted: Callable[[datetime], None] = staticmethod(lambda now: None)

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def _solves_anyway(self) -> bool:
        return self._solve_without_demands or self.follows

    @property
    def follows(self) -> bool:
        """flexd plans when the house's automation asks, and never without it."""
        return self.caller is not None and self.caller.last is not None

    async def run_for(
        self,
        body: dict | None,
        saved: dict | None,
        arrived: datetime,
        direct: Callable[[], Coroutine],
    ) -> httpx.Response:
        """For the house's automation, which waits: EMHASS's answer to its request with the
        needs of the house, else to the request alone. `saved`: how EMHASS is configured.
        Its lists begin at the first step of a plan asked for when it `arrived`; they are
        wrong for any other. `direct()` sends the request as it came. All of it is one turn,
        or EMHASS would mix up two plans. flexd goes on when the automation hangs up: what
        EMHASS has in the end is then still a plan that flexd knows."""
        async with self._cycle_lock:
            now = self._clock()
            waited = (now - arrived) / timedelta(seconds=1)
            self.caller.ts_round = rounding(body)
            first_step = self.plan_begins(arrived)
            left = self._seconds_left(now, first_step)
            until = time.monotonic() + left + CALLER_WAITS_S
            is_answered = self.follows  # what EMHASS refuses is no house's automation
            try:
                try:
                    self.caller.called(body, saved, now, first_step)
                    self._begin(now)
                    self._has_s = min(
                        CALLER_WAITS_S - waited, SHARE_WITH_MACHINES * left
                    )
                    if self._has_s >= TOO_SHORT_S:
                        if await self._run(now, live=True) == "ok":
                            is_answered = True
                            return self._driver.last_answer
                except Exception:  # no fault of flexd costs the house its plan
                    log.exception("planning for the house's automation failed")
                answer = await direct()
                # one that took too long for flexd may still be under way there
                while answer.status_code == 429 and time.monotonic() < until:
                    await asyncio.sleep(2)
                    answer = await direct()
                is_answered |= answer.is_success
            finally:
                if not is_answered:
                    self.caller.leave()
            if answer.is_success:
                try:
                    await self._is_without_the_machines(self._clock())
                except Exception:
                    log.exception("the plan before could not be put away")
            return answer

    async def _is_without_the_machines(self, now: datetime) -> None:
        """The plan EMHASS has made now: nothing may act on the one before."""
        try:
            self._standing.accrue(now=now, elapsed_lookup=self._view.on_hours_elapsed)
        finally:
            self._view.void()
            self.unmet = Unmet()
        why = self.planner.problem
        self.planner.adopted(Schedule(), now)
        self.planner.failed(why)
        await self._deliver(self.last_result, self.last_reason)

    def _seconds_left(self, now: datetime, first_step: datetime) -> int:
        """Until a plan that is asked for would begin at the next step."""
        left = 0
        while first_step == self.plan_begins(now + timedelta(seconds=left + 5)):
            left += 5
        return left

    def now(self) -> datetime:
        return self._clock()

    def waits_for_the_caller(self, now: datetime) -> bool:
        """It has not asked in this step yet, and will."""
        first = self.plan_begins(now)
        return self.follows and self.caller.is_quiet_for_now(first, self._step)

    def _begin(self, now: datetime) -> None:
        # this cycle sees every change so far
        self._next = None
        if self._change_timer is not None:
            self._change_timer.cancel()
        self._registry.sweep(now=now)

    async def run_once(
        self, now: datetime | None = None, *, by_the_clock: bool = False
    ) -> str:
        """One cycle. One at a time: EMHASS has a single place for its result.
        `by_the_clock`: nothing is new, only the time; then the plan that the house's
        automation has asked for in this step stays."""
        async with self._cycle_lock:
            live = now is None or self._clock_injected
            now = now or self._clock()
            self._begin(now)
            if self.waits_for_the_caller(now) or (
                by_the_clock
                and self.follows
                and self.caller.has_asked_for(self.plan_begins(now))
            ):
                await self._deliver(self.last_result, self.last_reason)
                return NOT_ASKED
            most = QUESTION_BUDGET_S if self.follows else self._budget_s
            self._has_s = min(self._budget_s, most)
            return await self._run(now, live)

    async def _run(self, now: datetime, live: bool) -> str:
        if self._on_cycle_end is None:  # nobody to deliver to
            self._registry.clear_delivered(self._registry.pending_clear_ids())
        self._payload, self._solved_at = None, now
        self.last_error = None
        try:
            result, reason = await self._cycle(now, live), None
        except StaleInputs as exc:
            result, reason = "stale_inputs", str(exc)
        except PlanRejected as exc:
            result, reason = "rejected", str(exc)
            self.last_error = exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            result, reason = "down", None
            if 400 <= status < 500:
                # it answered and refused the request or its own configuration; the
                # body is the end of its log
                said = exc.response.text[:MAX_ERROR_BODY_CHARS]
                log.error("EMHASS answered HTTP %d: %s", status, said)
                result = "rejected"
                reason = (
                    f"EMHASS refused the optim request (HTTP {status}); flexd's log "
                    "has its answer"
                )
        except httpx.HTTPError as exc:
            log.error("EMHASS cannot be reached: %s", exc)
            result, reason = "down", None
        if result not in ("ok", "skipped"):
            log.warning("cycle %s: %s", result, reason or "see above")
            # after an outdated one its machines are simply still being planned
            if not isinstance(self.last_error, Outdated):
                self.planner.failed(reason or "EMHASS cannot be reached")
        self.last_result, self.last_reason = result, reason
        self.last_at = self._solved_at
        self._write_crumb(result, reason)
        await self._deliver(result, reason)
        return result

    async def _cycle(self, now: datetime, live: bool) -> str:
        """`live`: the clock goes on while EMHASS solves; a test may pin it."""

        def later() -> datetime:
            return max(now, self._clock()) if live else now

        until = time.monotonic() + self._has_s
        demands, house = self._demands_at(now), self._machines_at(now)

        async def solve(demands: list[Demand]) -> Solved:
            return await self._solve(demands, house, now, until)

        if not demands and not house and not self._solves_anyway:
            self.unmet = Unmet()
            return "skipped"
        try:
            solved, unmet = await self._with_what_fits(
                solve, demands, house, now, until
            )
        except PlanStartMoved as exc:
            # the request crossed a step: windows and forecasts are off by one. Once more
            log.info("%s; solving again", exc)
            self._solved_at = now = later()
            demands, house = self._demands_at(now), self._machines_at(now)
            solved, unmet = await self._with_what_fits(
                solve, demands, house, now, until
            )
        plan, mapping, schedule, loads = solved
        # the plan before was served until this moment, and is credited until then
        switch_at = later()
        self._check_still_asked(demands, house, switch_at)
        if plan is not None:
            self._standing.accrue(
                now=switch_at, elapsed_lookup=self._view.on_hours_elapsed
            )
            self._view.adopt(plan, mapping, now=switch_at, schedule=schedule.to_json())
            self.loads = loads
        self.unmet = unmet
        self.planner.adopted(schedule, switch_at)
        self.on_adopted(switch_at)
        # without a plan nothing lies within the horizon yet
        return "skipped" if plan is None else "ok"

    async def _deliver(self, result: str, reason: str | None) -> None:
        if self._on_cycle_end is None:
            return
        gone = self._registry.pending_clear_ids()
        try:
            await self._on_cycle_end(result, gone, reason)
            # only what was delivered: another one may be withdrawn meanwhile
            self._registry.clear_delivered(gone)
        except Exception:
            log.exception("on_cycle_end failed; swept ids kept for redelivery")

    def plan_begins(self, now: datetime) -> datetime:
        """The first step of a plan asked for now."""
        return grid_anchor(now, self._timestep_min, self._rounding)

    @property
    def _rounding(self) -> str:
        """What a request says counts for more than what EMHASS has saved, as in EMHASS."""
        return (self.caller and self.caller.ts_round) or self._ts_round

    def _machines_at(self, now: datetime) -> list[ProgramNeed]:
        return self._registry.snapshot(now).live

    def _check_still_asked(self, demands: list, house: list, now: datetime) -> None:
        """Drop a result for a house that is not this one any more: a machine changed, or
        a device's power. What the demands still need may change with every reading of a
        meter; a plan that is a little off there is better than none. A change from here
        on is caught when a time is read (JointPlanner.times)."""
        power = {d.id: d.power for d in demands}
        after = self._registry.list_active(now=now) if house else []
        if [n.planned for n in self._machines_at(now)] != [
            n.planned for n in house
        ] or any(power.get(d.id, d.power) != d.power for d in after):
            self.notify_change()  # it may have been the clock's change
            raise Outdated(
                "something was announced, set or reported while EMHASS was planning; "
                "planning again"
            )

    async def _with_what_fits(
        self, solve, demands: list[Demand], house: list, now: datetime, until: float
    ) -> tuple[Solved, Unmet]:
        """_calmly(), and what it had to do without: a demand that cannot be met must not
        cost the house its plan."""
        try:
            return await self._calmly(solve, demands, house, now), Unmet()
        except NoSolution as exc:
            why = exc
        for rest in (await self._that_fit(demands, house, now, until), []):
            if len(rest) == len(demands):
                continue
            try:
                solved = await self._calmly(solve, rest, house, now)
            except NoSolution:
                continue
            if solved.plan is not None:
                planned = {d.id for d in rest}
                runs = {d.id: d.revision for d in demands if d.id not in planned}
                log.warning("planned without %s: %s", ", ".join(runs), why)
                return solved, Unmet(runs, str(why))
        raise why

    async def _that_fit(
        self, demands: list[Demand], house: list, now: datetime, until: float
    ) -> list[Demand]:
        """Those EMHASS finds a plan for together, by dry runs beside the machines that are
        set or running. The one that wants the least power comes first, so that a large one
        costs nobody else."""

        def wants_w(d: Demand) -> float:
            opens = max(now, d.window_start or now)
            hours = max((d.deadline - opens) / timedelta(hours=1), 0.25)
            return max(d.lowest_w, d.energy_target_wh / hours)

        fits: list[Demand] = []
        order = sorted(demands, key=wants_w)
        inputs, begins = await self._inputs(now), self.plan_begins(now)
        programs, groups = self.planner.held(house, begins)
        sent = [q.as_sent for q in programs]
        until -= self._has_s * LIVE_SHARE
        for demand in order:
            left = until - time.monotonic()
            if left <= 1:
                return fits or order[:-1]
            try:
                build = self._builder([*fits, demand], now, inputs)
                payload, mapping = build(programs, groups)
                records = await self._driver.dry_run(payload, timeout_s=left)
                check_solution(
                    records, payload, mapping, sent, groups, self._step, begins
                )
                fits.append(demand)
            except NoSolution:
                continue
            except NO_ANSWER:  # as good a guess as any: the largest is at fault
                return fits or order[:-1]
        return fits

    async def _calmly(self, solve, demands: list[Demand], house: list, now: datetime):
        """solve(demands) with the beginning step of steady demands as announced, unless
        that costs the house its plan or a machine its place."""
        held = [self._as_announced(d, now) for d in demands]
        if held != demands:
            try:
                solved = await solve(held)
                ahead = self.plan_begins(now) + self.planner.steps * self._step
                if not self._left_out(solved.schedule, house, ahead):
                    return solved
            except PlanStartMoved:
                raise
            except PlanRejected as exc:
                log.info("solving without what was announced: %s", exc)
        return await solve(demands)

    @staticmethod
    def _left_out(schedule: Schedule, house: list, ahead: datetime) -> bool:
        """Is a machine without a time that could have one?"""
        hopeless: set[str] = set()
        for n in house:  # in order of announcement: who is waited for comes first
            no_moment = n.latest_start is None or n.latest_start >= ahead
            if n.blocked or no_moment or n.after in hopeless:
                hopeless.add(n.id)
            elif not n.is_fixed and n.id not in schedule.starts:
                return True
        return False

    def _as_announced(self, d: Demand, now: datetime) -> Demand:
        steady = d.steady and d.course_w is None
        view = self._view.demand_view(d.id, now) if steady else None
        if view is None or view.revision != d.revision or not self._view.usable(now):
            return d
        begins = self.plan_begins(now)
        after = begins + self._step
        for start, end, watts, _ in self._view.intervals(d.id):
            if not start <= begins < end:
                continue
            if watts:
                return d.model_copy(update={"current_power_w": watts})
            left = (d.deadline - after) / timedelta(hours=1) * d.nominal_power_w
            if d.energy_target_wh <= left:
                opens = max(after, d.window_start or after)
                return d.model_copy(update={"window_start": opens})
        return d

    def _builder(self, demands: list[Demand], now: datetime, inputs: Inputs):
        """(sequences, groups) -> (payload, mapping) for these demands and forecasts."""

        def build(sequences, groups):
            if inputs.body is not None and not demands and not sequences:
                return dict(inputs.body), {}  # as if flexd were not there
            try:
                return build_runtimeparams(
                    demands,
                    now=now,
                    extra=inputs.extra,
                    timestep_min=self._timestep_min,
                    horizon_steps=inputs.steps,
                    ts_round=self._rounding,
                    fixed_loads=inputs.loads,
                    sequences=sequences,
                    groups=groups,
                )
            # more than EMHASS takes in one request, or a number nobody can reckon with
            except (ValueError, ArithmeticError) as exc:
                raise PlanRejected(str(exc)) from exc

        return build

    async def what_fits(
        self, ask: Callable[[datetime], tuple[list[Demand], list[ProgramNeed]]]
    ) -> Schedule:
        """The starts EMHASS would find for the house that `ask` names, by the clock and the
        forecasts of the moment it is asked. Nothing is adopted or written. TimeoutError
        when the answer, waiting for a cycle included, takes too long."""
        async with asyncio.timeout(QUESTION_BUDGET_S):
            until = time.monotonic() + QUESTION_BUDGET_S
            async with self._cycle_lock:
                now = self._clock()
                (demands, house), inputs = ask(now), await self._inputs(now)
                demands = [d for d in demands if not self.unmet.has(d)]
                planner = self.planner.for_a_question()

                async def solve(demands: list[Demand]) -> Proposal:
                    best, *_ = await planner.plan(
                        house,
                        now=now,
                        anchor=self.plan_begins(now),
                        build=self._builder(demands, now, inputs),
                        steps=inputs.steps,
                        until=until,
                        solve_anyway=True,
                    )
                    if planner.unanswered is not None:
                        raise planner.unanswered
                    return best

                return (await self._calmly(solve, demands, house, now)).schedule

    async def _solve(
        self, demands: list, house: list, now: datetime, until: float
    ) -> Solved:
        """(plan, mapping, start times), checked against what was submitted. No plan when
        there is nothing to solve. Raises PlanRejected."""
        inputs = await self._inputs(now)
        anchor, build = self.plan_begins(now), self._builder(demands, now, inputs)
        proposals = await self.planner.plan(
            house,
            now=now,
            anchor=anchor,
            build=build,
            steps=inputs.steps,
            # the live solve needs its share
            until=until - self._has_s * LIVE_SHARE,
        )
        for number, proposal in enumerate(proposals, start=1):
            if not (demands or proposal.sequences or self._solves_anyway):
                return Solved(None, {}, proposal.schedule)
            try:
                plan, mapping = await self._solve_live(build, proposal, anchor, until)
                return Solved(plan, mapping, proposal.schedule, inputs.loads)
            except PlanStartMoved:
                raise
            except PlanRejected as exc:
                if number == len(proposals):
                    raise
                log.warning("%s; solving without the starts shown before", exc)
        raise AssertionError("the planner proposed nothing")

    async def _solve_live(
        self, build, proposal: Proposal, anchor: datetime, until: float
    ) -> tuple[dict, dict]:
        self._payload, mapping = build(proposal.sequences, proposal.groups)
        try:
            async with asyncio.timeout(until - time.monotonic()):
                plan = await self._driver.run_cycle(self._payload)
        except TimeoutError as exc:
            raise PlanRejected(
                f"EMHASS needs longer than the {self._has_s:.0f} s there are for a plan"
            ) from exc
        verify_plan_structure(plan, mapping, self._step, anchor=anchor)
        if proposal.sequences:
            programs, groups = proposal.sequences, proposal.groups
            check_solution(
                plan["plan"],
                self._payload,
                mapping,
                programs,
                groups,
                self._step,
                anchor,
            )
        else:
            check_on_off(plan["plan"], self._payload, mapping)
            check_groups(plan["plan"], mapping, proposal.groups, [], {})
        return plan, mapping

    def _demands_at(self, now: datetime) -> list:
        # ORDER MATTERS: materialize accrues the OLD plan's on-hours into the standing
        # ledger up to now; the tail until the real switch is accrued before adoption.
        self._standing.materialize(
            now=now,
            elapsed_lookup=self._view.on_hours_elapsed,
            plan_starts=self.plan_begins(now),
        )
        return self._registry.list_active(now=now)

    async def _inputs(self, now: datetime) -> Inputs:
        """What the plan is made from: the request of the house's automation when flexd
        follows, else the static extra_runtime_params under the provider document (provider
        wins); raises StaleInputs. flexd's own keys are filtered by build_runtimeparams."""
        # the same step 0 build_runtimeparams anchors on
        first_step = self.plan_begins(now)
        if self.follows:
            return self.caller.inputs(first_step)
        extra = self._extra
        if self._provider is not None:
            fresh = await self._provider.fetch(now=now, first_step_start=first_step)
            extra = {**self._extra, **fresh}
        if self._fixed_loads:
            try:
                check_complete(extra, self._fixed_loads)
            except ValueError as exc:
                raise StaleInputs(str(exc)) from exc
        return Inputs(self._horizon, self._fixed_loads, extra)

    def _write_crumb(self, result: str, reason: str | None) -> None:
        """last_cycle.json, for whoever looks for a fault."""
        if self._crumb_path is None:
            return
        try:
            sent = self._payload and json.dumps(self._payload, sort_keys=True)
            crumb = {
                "at": self._solved_at.isoformat(),
                "payload_sha256": sent and hashlib.sha256(sent.encode()).hexdigest(),
                "result": result,
                "reason": reason,
            }
            write_json(self._crumb_path, crumb, needed=False)
        except (TypeError, ValueError) as exc:
            log.warning("%s cannot be written: %s", self._crumb_path, exc)

    # -- asked for from outside ------------------------------------------------------
    def _on_loop(self, call: Callable[[], object], what: str) -> None:
        """Run it on the event loop, also from the threads of the REST handlers."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if self._loop is None:
                log.warning("%s before the start; the next cycle covers it", what)
            else:
                self._loop.call_soon_threadsafe(call)
            return
        call()

    def _background(self, work: Coroutine, what: str) -> asyncio.Task:
        async def logged():
            try:
                return await work
            except Exception:
                log.exception("%s failed; the next cycle covers it", what)

        task = asyncio.ensure_future(logged())
        self._tasks.add(task)  # the loop itself keeps no reference
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(lambda _: work.close())  # it may end before it began
        return task

    def notify_change(self) -> None:
        """Something is new: solve again, once for all changes within debounce_s."""

        self._on_loop(self._arm, "a change")

    def _arm(self) -> None:
        if self._change_timer is not None:
            self._change_timer.cancel()
        loop = asyncio.get_running_loop()
        self._change_timer = loop.call_later(self.debounce_s, self._solve_change)

    def _solve_change(self) -> None:
        if self._cycle_lock.locked():
            self._arm()  # one solve after the running one, however many changes come
        else:
            self._background(self.run_once(), "solving after a change")

    def next_cycle(self) -> asyncio.Task:
        """The next cycle, for somebody who waits for its times. It begins almost at
        once; everybody who asks before it does shares it."""

        async def begin() -> str:
            await asyncio.sleep(TOGETHER_S)
            if self._next is asyncio.current_task():
                return await self.run_once()
            # another cycle has begun since and saw the same; wait for its end
            async with self._cycle_lock:
                return self.last_result

        if self._next is None:
            self._next = self._background(begin(), "solving for a waiting client")
        return self._next

    async def stop(self) -> None:
        """Leave EMHASS and the files to somebody else."""
        if self._change_timer is not None:
            self._change_timer.cancel()
        self.notify_change = lambda: None  # what still runs must not start anything
        tasks = [*self._tasks]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def notify_off(self, demand_id: str) -> None:
        """Tell MQTT consumers now that a demand is gone. Nothing without MQTT: the other
        transports read the registry."""
        if self._on_demand_off is None:
            return
        what = f"switching off {demand_id}"
        self._on_loop(
            lambda: self._background(self._on_demand_off(demand_id), what), what
        )

    # -- the clock -------------------------------------------------------------------
    def next_cycle_delay(self, now: datetime) -> float:
        """Seconds until the next grid boundary plus cycle_offset_s.

        Cycles fire just after each boundary instead of every `timestep` seconds
        after the previous run, so the cadence does not drift by the solve duration
        and nearest/first/last all resolve to the same anchor at cycle time. The
        boundary whose offset has already passed is skipped in favour of the next one.
        """
        offset = (
            timedelta(seconds=self.cycle_offset_s) % self._step
        )  # beyond a step: the same
        target = grid_anchor(now, self._timestep_min, "first") + offset
        if target <= now:
            target += self._step
        return (target - now).total_seconds()

    async def run_forever(self) -> None:
        while True:
            try:
                await self.run_once(by_the_clock=True)
            except Exception:
                log.exception("cycle crashed; continuing")
            await asyncio.sleep(self.next_cycle_delay(self._clock()))
