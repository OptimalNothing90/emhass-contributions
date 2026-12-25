"""Good start times for a machine that has to be finished by a fixed hour.

The household asks, flexd answers, the household starts the machine. Asking changes no
file and no plan: every solve is an EMHASS dry run. Confirming puts the run into the plan
at the place the household has chosen.

How the costs are found. One dry run without the program is the reference, one with the
program free in its window finds the best start (one per stretch between quiet windows).
Pricing the other starts on the reference plan would be wrong as a result, because its
battery was planned for something else; it is good enough to choose which ones to solve.
Those few and "now" are then solved at a fixed place. Every cost in an answer is therefore
the difference between two plans with the same forecasts and demands. EMHASS runs one dry
run at a time, so they go one after the other.
"""

import asyncio
import logging
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from flexd.emhass_driver import NoSolution, PlanRejected
from flexd.localtime import is_quiet, latest_start, parse_when, quiet_blocks
from flexd.models import parse_generated_at, utcnow
from flexd.plan_view import PlanStartMoved, verify_plan_structure
from flexd.programs import Program, Run, RunStore, Sequence
from flexd.registry import OwnershipError
from flexd.runtime_params import StaleInputs

log = logging.getLogger(__name__)

ALTERNATIVES = 3
APART = timedelta(hours=1)
VALID_FOR = timedelta(hours=1)
# no further start is priced once an answer has taken this long
PRICING_BUDGET_S = 7.0
DRY_RUN_TIMEOUT_S = 60.0
# plans that differ by less (in the tariff's currency) are equal: the earlier start wins
SAME_COST = 0.0005
MAX_AHEAD = timedelta(days=7)
# "now" reaches flexd a little late; a start further back has been missed
JUST_NOW = timedelta(minutes=1)
KEPT_ANSWERS = 50
COST_COLUMNS = ("P_grid", "unit_load_cost", "unit_prod_price")


class NotFound(KeyError):
    """No such answer, program or run."""

    def __str__(self) -> str:
        return str(self.args[0])


class Conflict(Exception):
    """The chosen start no longer fits; `suggestion` is a new answer."""

    def __init__(self, reason: str, suggestion: dict):
        super().__init__(reason)
        self.suggestion = suggestion


@dataclass(frozen=True)
class Question:
    machine: str | None  # template name or the client's own id
    program: Program
    ready_by: datetime
    not_before: datetime | None
    quiet: tuple[str, ...]


def grid_cost(records: list[dict], step_h: float, extra: dict | None = None) -> float:
    """What a plan pays for its grid exchange, with `extra` watts added per step."""
    total = 0.0
    for i, rec in enumerate(records):
        watts = rec["P_grid"] + (extra or {}).get(i, 0.0)
        price = rec["unit_load_cost"] if watts > 0 else rec["unit_prod_price"]
        total += watts * step_h / 1000 * price
    return total


def stretches(starts: list[int]) -> list[tuple[int, int]]:
    """[3, 4, 5, 9] -> [(3, 5), (9, 9)]"""
    out: list[tuple[int, int]] = []
    for k in starts:
        if out and k == out[-1][1] + 1:
            out[-1] = (out[-1][0], k)
        else:
            out.append((k, k))
    return out


class _Solver:
    """The dry runs of one answer: one set of demands, runs and forecasts."""

    def __init__(self, advisor: "StartAdvisor", now, demands, runs, extra):
        self._a, self._now = advisor, now
        self._demands, self._runs, self._extra = demands, runs, extra
        scheduler = advisor._scheduler
        self._anchor, self._step = scheduler.anchor(now), scheduler.step
        self._step_h = self._step / timedelta(hours=1)

    async def records(self, candidate: Sequence | None = None) -> list[dict]:
        scheduler = self._a._scheduler
        payload, _ = scheduler.payload(
            self._demands,
            self._runs,
            now=self._now,
            extra=self._extra,
            candidate=candidate,
        )
        records = await self._a._driver.dry_run(payload, timeout_s=DRY_RUN_TIMEOUT_S)
        slot = payload["number_of_deferrable_loads"] - 1
        mapping = {} if candidate is None else {"candidate": {"slot": slot}}
        # raises PlanStartMoved when EMHASS planned from another step
        verify_plan_structure(
            {"plan": records}, mapping, self._step, anchor=self._anchor
        )
        for rec in records:
            if not all(isinstance(rec.get(c), (int, float)) for c in COST_COLUMNS):
                raise PlanRejected(f"the dry run lacks {' or '.join(COST_COLUMNS)}")
        if candidate is not None:
            self._column = [rec[f"P_deferrable{slot}"] for rec in records]
        return records

    async def place(self, powers: list[float], first: int, last: int):
        """(start step, cost) of the best start from `first` to `last`."""
        records = await self.records(Sequence(powers, first, last + len(powers)))

        def off_by(k: int) -> float:
            placed = [0.0] * len(self._column)
            placed[k : k + len(powers)] = powers
            return sum(abs(a - b) for a, b in zip(self._column, placed))

        k = min(range(first, last + 1), key=off_by)
        if off_by(k) > 1.0 + 0.01 * sum(powers):
            raise NoSolution("EMHASS did not keep the program in one piece")
        return k, grid_cost(records, self._step_h)


class StartAdvisor:
    def __init__(
        self, *, scheduler, driver, registry, runs: RunStore, templates, tz: str
    ):
        self._scheduler = scheduler
        self._driver = driver
        self._registry = registry
        self._runs = runs
        self._templates = templates
        self._tz = ZoneInfo(tz)
        # one question or confirmation at a time: EMHASS answers one dry run at a time,
        # and a confirmation must see the one before it
        self._lock = asyncio.Lock()
        self._answers: OrderedDict[str, tuple[Question, dict]] = OrderedDict()

    # -- ask ---------------------------------------------------------------------------
    async def ask(self, request: dict, now: datetime | None = None) -> dict:
        """`request`: machine, program, ready_by, not_before, quiet. ValueError or
        NotFound when the question itself is wrong, else always an answer."""
        async with self._lock:
            return await self._suggest(self._question(request, now or utcnow()), now)

    def _question(self, request: dict, now: datetime) -> Question:
        machine, program = request.get("machine"), request.get("program")
        ready_by, not_before = request.get("ready_by"), request.get("not_before")
        quiet = request.get("quiet")
        opens = None
        if program is None:
            defn = self._template(machine)
            program = self._program(defn)
            quiet = defn.quiet if quiet is None else quiet
            if ready_by is None:
                opens, deadline = self._templates.times(defn, now)
            else:
                deadline = parse_when(ready_by, now, self._tz)
        elif ready_by is None:
            raise ValueError("ready_by is required")
        else:
            deadline = parse_when(ready_by, now, self._tz)
        if not_before is not None:
            opens = parse_when(not_before, now, self._tz)
            if opens >= deadline:
                raise ValueError(
                    f"not_before is {self._iso(opens)}, after ready_by "
                    f"{self._iso(deadline)}; leave it out if that time has passed"
                )
        if deadline > now + MAX_AHEAD:
            raise ValueError("ready_by is more than 7 days ahead")
        question = Question(machine, program, deadline, opens, tuple(quiet or ()))
        quiet_blocks(list(question.quiet), self._tz, now, now)  # raises on a typo
        return question

    def _template(self, name: str | None):
        if name is None:
            raise ValueError("name a template, or describe the program")
        try:
            return self._templates.get(name)
        except KeyError:
            raise NotFound(f"unknown template {name!r}") from None

    @staticmethod
    def _program(defn) -> Program:
        if defn.program is None:
            raise ValueError(
                f"template {defn.id} says nothing about its duration: give it profile_w "
                "and profile_step_min, or duration_min"
            )
        return defn.program

    async def _suggest(self, q: Question, pinned: datetime | None) -> dict:
        now = pinned or utcnow()
        try:
            answer = await self._answer(q, now)
        except PlanStartMoved:  # a step boundary passed meanwhile: once more
            now = pinned or utcnow()
            try:
                answer = await self._answer(q, now)
            except PlanStartMoved as exc:
                answer = self._frame(q, now)[0] | {"reason": f"no plan: {exc}"}
        answer["id"] = uuid.uuid4().hex[:12]
        self._answers[answer["id"]] = (q, answer)
        while len(self._answers) > KEPT_ANSWERS:
            self._answers.popitem(last=False)
        return answer

    def _frame(self, q: Question, now: datetime):
        """What needs no planner: the answer without prices, and the bounds of a start."""
        length = q.program.duration
        blocks = quiet_blocks(
            list(q.quiet), self._tz, now, max(q.ready_by, now) + length
        )
        earliest = max(now, q.not_before or now)
        latest = latest_start(q.ready_by, length, blocks)
        answer = {
            "id": None,
            "machine": q.machine,
            "ready_by": self._iso(q.ready_by),
            "latest_start": self._iso(latest),
            "best": None,
            "alternatives": [],
            "now": None,
            "ready_if_started_now": self._iso(now + length),
            "estimate": q.program.is_estimate,
            "valid_until": self._iso(min(latest, now + self._scheduler.step)),
            "reason": None,
        }
        if latest < earliest:
            answer |= {"latest_start": None, "valid_until": None}
            answer["reason"] = (
                f"cannot be ready by {self._iso(q.ready_by)}; started now it would be "
                f"ready at {self._iso(now + length)}"
            )
        elif earliest == now and not is_quiet(blocks, now, now + length):
            answer["now"] = self._start(now, q, None)
        return answer, earliest, latest, blocks

    async def _answer(self, q: Question, now: datetime) -> dict:
        answer, earliest, latest, blocks = self._frame(q, now)
        if answer["reason"]:
            return answer
        step, horizon = self._scheduler.step, self._scheduler.horizon_steps
        anchor, length = self._scheduler.anchor(now), q.program.duration
        powers = q.program.on_grid(step)

        def begin(k: int) -> datetime:
            return max(anchor + k * step, now)

        # the whole program counts, phases without power included
        starts = [
            k
            for k in range(horizon - len(powers) + 1)
            if earliest <= begin(k) <= latest
            and not is_quiet(blocks, begin(k), begin(k) + length)
        ]
        if not starts:
            if latest - earliest < step:  # nothing left to optimise
                first = earliest
                if is_quiet(blocks, first, first + length):
                    first = latest
                answer["best"] = self._start(first, q, None)
            else:
                answer["reason"] = (
                    f"no start fits into the {horizon * step} that EMHASS plans ahead"
                )
            return answer

        try:
            costs, base = await self._price(q, now, powers, starts, begin, answer)
        except PlanStartMoved:
            raise
        except StaleInputs as exc:
            answer["reason"] = f"no usable inputs for the planner: {exc}"
            return answer
        except PlanRejected as exc:
            answer["reason"] = f"no plan: {exc}"
            return answer
        except httpx.HTTPError as exc:
            answer["reason"] = f"planner unreachable ({type(exc).__name__})"
            return answer

        def start(k: int) -> dict:
            return self._start(
                begin(k), q, None if base is None else round(costs[k] - base, 4)
            )

        if answer["now"] and 0 in costs:
            answer["now"] = start(0)
        allowed = [k for k in costs if k in starts]
        cheapest = min(costs[k] for k in allowed)
        best = min(k for k in allowed if costs[k] <= cheapest + SAME_COST)
        answer["best"] = start(best)
        chosen = [best]
        for k in sorted(allowed, key=costs.get):
            if len(chosen) <= ALTERNATIVES and self._apart(begin, k, chosen):
                chosen.append(k)
        answer["alternatives"] = [start(k) for k in chosen[1:]]
        # ask again when the best start comes, when prices may have changed, and never
        # after the last possible start
        until = max(min(begin(best), now + VALID_FOR), anchor + step)
        answer["valid_until"] = self._iso(min(until, max(latest, now)))
        return answer

    @staticmethod
    def _apart(begin, k: int, chosen: list[int]) -> bool:
        return all(abs(begin(k) - begin(c)) >= APART for c in chosen)

    async def _price(self, q, now, powers, starts, begin, answer):
        """({start step: cost of the plan}, cost of the plan without the program)."""
        began = time.monotonic()
        solver = await self._solver(q.machine, now)
        costs: dict[int, float] = {}
        failure: PlanRejected | None = None
        for first, last in stretches(starts):
            try:
                k, cost = await solver.place(powers, first, last)
                costs[k] = cost
            except NoSolution as exc:
                failure = exc
        if not costs:
            raise failure
        base = None
        try:
            records = await solver.records()
            step_h = self._scheduler.step / timedelta(hours=1)
            base = grid_cost(records, step_h)

            def rough(k: int) -> float:
                extra = {k + i: w for i, w in enumerate(powers)}
                return grid_cost(records, step_h, extra)

            wanted = [0] if answer["now"] and 0 not in costs else []
            chosen = [min(costs, key=costs.get)]
            for k in sorted(starts, key=rough):
                if len(chosen) <= ALTERNATIVES and self._apart(begin, k, chosen):
                    chosen.append(k)
            wanted += [k for k in chosen if k not in costs and k not in wanted]
            for k in wanted:
                if time.monotonic() - began > PRICING_BUDGET_S:
                    log.info("start suggestion: out of time, fewer starts priced")
                    break
                try:
                    costs[k] = (await solver.place(powers, k, k))[1]
                except NoSolution as exc:
                    log.info("a start at step %d has no plan: %s", k, exc)
        except PlanStartMoved:
            raise
        except (PlanRejected, httpx.HTTPError) as exc:
            log.warning("best start found, other prices are missing: %s", exc)
        return costs, base

    async def _solver(self, machine: str | None, now: datetime) -> _Solver:
        """The house without this machine: an earlier run or demand of it is replaced by
        the question, not added to it."""
        extra = await self._scheduler.fresh_extra(now)
        demands = [d for d in self._registry.list_active(now=now) if d.id != machine]
        runs = [r for r in self._runs.active(now) if r.id != machine]
        return _Solver(self, now, demands, runs, extra)

    # -- confirm -----------------------------------------------------------------------
    async def confirm(self, request: dict, now: datetime | None = None) -> dict:
        """`request`: source, start (a time, `now`, `best` or `latest`), and either the
        `answer` it refers to or machine / program / ready_by as in a question.
        Conflict when the start no longer fits; then nothing is stored."""
        async with self._lock:
            pinned, now = now, now or utcnow()
            if request.get("answer") is not None:
                try:
                    q, answer = self._answers[request["answer"]]
                except KeyError:
                    raise NotFound(
                        f"no answer {request['answer']!r}; ask again"
                    ) from None
            else:
                q, answer = self._question(request, now), None
            run_id = request.get("machine") or q.machine
            if run_id is None:
                raise ValueError("name the machine")
            begin = self._begin(request.get("start") or "best", answer, now)
            run = Run(
                id=run_id,
                source=request["source"],
                program=q.program,
                chosen_start=begin,
                ready_by=q.ready_by,
            )
            existing = self._claim(run_id, request["source"], now)
            if existing is not None and existing.chosen_start == run.chosen_start:
                return self.describe(existing, now)  # confirmed twice changes nothing
            if begin < now - JUST_NOW:
                raise Conflict(
                    f"{self._iso(begin)} has passed; report the machine as running if it "
                    "has started",
                    await self._suggest(q, pinned),
                )
            problem = await self._misfit(run, now)
            if problem is not None:
                raise Conflict(problem, await self._suggest(q, pinned))
            self._runs.put(run, now)
        self._scheduler.notify_change()
        return self.describe(run, now)

    def _begin(self, start: str, answer: dict | None, now: datetime) -> datetime:
        if start == "now":
            return now
        if start in ("best", "latest"):
            at = answer and (
                answer["latest_start"]
                if start == "latest"
                else (answer["best"] or {}).get("start")
            )
            if not at:
                raise ValueError(f"there is no answer with a {start} start; ask first")
            return datetime.fromisoformat(at).astimezone(UTC)
        begin = parse_when(start, now, self._tz)
        if begin > now + MAX_AHEAD:
            raise ValueError("start is more than 7 days ahead")
        return begin

    def _claim(self, run_id: str, source: str, now: datetime) -> Run | None:
        if any(d.id == run_id for d in self._registry.list_active(now=now)):
            raise OwnershipError(
                f"{run_id} is also registered as a demand; withdraw that first, or the "
                "machine is planned twice"
            )
        return self._runs.check_owner(run_id, source, now)

    async def _misfit(self, run: Run, now: datetime) -> str | None:
        """Why the house has no plan with this run in it, None when it has one. Without
        a planner nobody can tell, and the household decides."""
        try:
            solver = await self._solver(run.id, now)
            anchor, step = self._scheduler.anchor(now), self._scheduler.step
            seq = run.sequence(anchor, step, self._scheduler.horizon_steps)
            if seq is None:
                return None  # beyond what EMHASS plans ahead; the cycles will see it
            try:
                await solver.place(seq.powers, seq.start, seq.end - len(seq.powers))
                return None
            except NoSolution as exc:
                await (
                    solver.records()
                )  # is it the run, or has the house no plan anyway?
                return f"the house has no plan with a start at {self._iso(run.start)}: {exc}"
        except (PlanRejected, StaleInputs, httpx.HTTPError) as exc:
            log.warning("start of %s confirmed without a check: %s", run.id, exc)
            return None

    # -- the machine reports -------------------------------------------------------------
    def running(self, request: dict, now: datetime | None = None) -> dict:
        """It runs, since `started_at` or now. Always accepted: a plan that ignores a
        running machine is wrong, whatever the limits say. Repeated reports of the same
        run change nothing."""
        now = now or utcnow()
        run_id, source = request["machine"], request["source"]
        run = self._claim(run_id, source, now)
        told = request.get("started_at")
        at = now if told is None else parse_started_at(told, now)
        if run is None:
            program = request.get("program") or self._program(self._template(run_id))
            run = Run(
                id=run_id,
                source=source,
                program=program,
                chosen_start=at,
                actual_start=at,
            )
        elif run.actual_start is None or told is not None:
            run = run.model_copy(update={"actual_start": at})
        else:
            return self.describe(run, now)
        if run.end <= now:
            raise ValueError("a run that began then is over")
        self._runs.put(run, now)
        self._scheduler.notify_change()
        return self.describe(run, now)

    def remove(self, run_id: str, source: str, now: datetime | None = None) -> None:
        """Cancelled or finished: it leaves the plan with the next solve."""
        try:
            self._runs.remove(run_id, source, now or utcnow())
        except KeyError:
            raise NotFound(f"no run {run_id!r}") from None
        self._scheduler.notify_change()

    def list_runs(self, now: datetime | None = None) -> list[dict]:
        now = now or utcnow()
        return [self.describe(r, now) for r in self._runs.active(now)]

    def describe(self, run: Run, now: datetime) -> dict:
        return {
            "machine": run.id,
            "source": run.source,
            "state": run.state(now),
            "chosen_start": self._iso(run.chosen_start),
            "actual_start": run.actual_start and self._iso(run.actual_start),
            "end": self._iso(run.end),
            "ready_by": run.ready_by and self._iso(run.ready_by),
            "misses_ready_by": run.misses_ready_by,
        }

    def last_answer(self, machine: str) -> dict | None:
        """For clients that read one value per URL."""
        for q, answer in reversed(self._answers.values()):
            if q.machine == machine:
                return answer
        return None

    def _start(self, at: datetime, q: Question, extra_cost: float | None) -> dict:
        return {
            "start": self._iso(at),
            "end": self._iso(at + q.program.duration),
            "extra_cost": extra_cost,
        }

    def _iso(self, at: datetime) -> str:
        return at.astimezone(self._tz).isoformat(timespec="seconds")


def parse_started_at(value: str, now: datetime) -> datetime:
    at = parse_generated_at(value, field="started_at").astimezone(UTC)
    if at > now + JUST_NOW:
        raise ValueError("started_at lies in the future")
    return at
