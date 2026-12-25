"""A1: good start times, the last possible one, and runs the household has confirmed."""

import asyncio
import json
import math
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from flexd import emhass_driver
from flexd.config import TemplateDefinition, load_config
from flexd.emhass_driver import EmhassDriver, NoSolution, PlanRejected
from flexd.localtime import NoSuchTime, latest_start, next_local, quiet_blocks
from flexd.programs import Program, RunStore
from flexd.registry import OwnershipError, Registry
from flexd.start_times import Conflict, NotFound, StartAdvisor
from flexd.templates import TemplateManager
from flexd.transports import programs
from flexd.transports.mqtt_bridge import MqttBridge
from flexd.transports.programs import create_programs_router
from tests.conftest import make_demand
from tests.test_mqtt_bridge import FakePublisher
from tests.test_scheduler import FakeDriver, FakeView, make_scheduler, plan_from

TZ = ZoneInfo("Europe/Berlin")
STEP = timedelta(minutes=15)
HORIZON = 96
SEVEN = datetime(2026, 7, 6, 7, 0, tzinfo=TZ)
# the audit's 2 h program, 1.31 kWh (audits/2026-12-25-appliance-model.md)
PROFILE = [2100, 600, 100, 100, 100, 100, 2100, 50]
DISHWASHER = TemplateDefinition(
    id="dishwasher",
    profile_w=PROFILE,
    profile_step_min=15,
    deadline_rules=[
        {"if_started_between": "06:00-12:00", "finish_by": "17:00"},
        {"if_started_between": "12:00-06:00", "finish_by": "06:30"},
    ],
)
DRYER = TemplateDefinition(
    id="dryer",
    nominal_power_w=1000,
    energy_wh=2000,
    duration_min=120,
    quiet=["22:00-06:00"],
)
OLD = TemplateDefinition(id="pump", nominal_power_w=500, energy_wh=1000)


class Emhass:
    """EMHASS as the advisor needs it: places a sequence where the house pays least, on
    the audit's day (PV peak 3 kW, dynamic price), or says there is no plan."""

    PRICE = [22, 21, 20, 19, 20, 24, 31, 36, 34, 29, 25, 22]
    PRICE += [20, 19, 21, 25, 31, 38, 41, 39, 34, 30, 27, 24]

    def __init__(self, clock, limit=17000):
        self.clock, self.limit = clock, limit
        self.payloads, self.error, self.shift = [], None, []

    def day(self, anchor):
        hours = [
            (anchor + i * STEP).astimezone(TZ).hour
            + (anchor + i * STEP).astimezone(TZ).minute / 60
            for i in range(HORIZON)
        ]
        sun = [
            3000 * math.sin(math.pi * (h - 8) / 9) if 8 <= h <= 17 else 0 for h in hours
        ]
        load = [1200 if 17 <= h < 22 else 300 for h in hours]
        price = [self.PRICE[int(h)] / 100 for h in hours]
        return [a - b for a, b in zip(load, sun)], price

    @staticmethod
    def bill(grid, price):
        return sum(g * (p if g > 0 else 0.08) / 4000 for g, p in zip(grid, price))

    async def dry_run(self, payload, *, timeout_s):
        self.payloads.append(payload)
        if self.error:
            raise self.error
        stamp = round(self.clock().timestamp() / 900) * 900
        anchor = datetime.fromtimestamp(stamp, timezone.utc)
        if self.shift:
            anchor += self.shift.pop(0)
        grid, price = self.day(anchor)
        columns = {}
        loads = zip(
            payload["nominal_power_of_deferrable_loads"],
            payload["start_timesteps_of_each_deferrable_load"],
            payload["end_timesteps_of_each_deferrable_load"],
            strict=True,
        )
        for slot, (watts, first, end) in enumerate(loads):
            if not isinstance(watts, list):
                columns[slot] = [0.0] * HORIZON
                continue
            options = []
            for k in range(first, end - len(watts) + 1):
                placed = [0.0] * k + watts + [0.0] * (HORIZON - k - len(watts))
                total = [g + w for g, w in zip(grid, placed, strict=True)]
                if max(total) <= self.limit:
                    options.append((self.bill(total, price), k, placed, total))
            if not options:
                raise NoSolution("dry run is 'infeasible'")
            _, _, columns[slot], grid = min(options)
        return [
            {
                "timestamp": (anchor + i * STEP).isoformat(),
                "P_grid": grid[i],
                "unit_load_cost": price[i],
                "unit_prod_price": 0.08,
                **{f"P_deferrable{k}": c[i] for k, c in columns.items()},
            }
            for i in range(HORIZON)
        ]


class Kitchen:
    def __init__(self, tmp_path, now=SEVEN, **kw):
        self.now, self.path = now, tmp_path
        self.emhass = Emhass(self.clock, **kw)
        self.start()

    def clock(self):
        return self.now

    def start(self):
        """(Re)start flexd on the same data directory."""
        self.registry = Registry(self.path / "demands.json")
        self.runs = RunStore(self.path / "runs.json")
        self.solver = FakeDriver(
            result=lambda: plan_from(self.scheduler.anchor(self.now), [0] * 4, 15)
        )
        self.scheduler = make_scheduler(
            self.registry,
            self.solver,
            FakeView(),
            timestep_min=15,
            horizon_steps=HORIZON,
            clock=self.clock,
            runs=self.runs,
        )
        self.scheduler.notify_change = lambda: None
        self.advisor = StartAdvisor(
            scheduler=self.scheduler,
            driver=self.emhass,
            registry=self.registry,
            runs=self.runs,
            templates=TemplateManager(
                [DISHWASHER, DRYER, OLD],
                tz=str(TZ),
                registry=self.registry,
                default_ttl_s=3600,
            ),
            tz=str(TZ),
        )

    def ask(self, machine="dishwasher", **request):
        request = {"machine": machine, **request}
        return asyncio.run(self.advisor.ask(request, now=self.now))

    def confirm(self, **request):
        request = {"source": "home", "start": "best", **request}
        return asyncio.run(self.advisor.confirm(request, now=self.now))

    def running(self, machine="dishwasher", **request):
        request = {"machine": machine, "source": "home", **request}
        return self.advisor.running(request, now=self.now)

    def cycle(self, demands=0):
        """The sequence loads of the next live payload as (start step, powers)."""
        result = asyncio.run(self.scheduler.run_once())
        if result == "skipped":
            return []
        payload = self.solver.calls[-1]
        assert payload["number_of_deferrable_loads"] == len(
            payload["nominal_power_of_deferrable_loads"]
        )
        out = []
        for watts, start, end in zip(
            payload["nominal_power_of_deferrable_loads"],
            payload["start_timesteps_of_each_deferrable_load"],
            payload["end_timesteps_of_each_deferrable_load"],
        ):
            if isinstance(watts, list):
                assert end - start == len(watts)  # no room to move
                out.append((start, watts))
        return out


@pytest.fixture
def kitchen(tmp_path):
    return Kitchen(tmp_path)


def local(day, hour, minute=0, **kw):
    return datetime(2026, 7, day, hour, minute, tzinfo=TZ, **kw).isoformat()


def when(start):
    return datetime.fromisoformat(start["start"])


# -- the answer ----------------------------------------------------------------------------


def test_best_is_the_start_that_trying_every_start_finds(kitchen):
    """The audit's example: loaded at 07:00, due at 17:00. Nine starts from 10:45 on run
    on sun alone and cost the same; the earliest of the equals is the answer."""
    answer = kitchen.ask()
    grid, price = kitchen.emhass.day(SEVEN.astimezone(timezone.utc))
    bills = {}
    for k in range(40 - len(PROFILE) + 1):
        placed = [0] * k + PROFILE + [0] * (HORIZON - k - len(PROFILE))
        bills[k] = Emhass.bill([g + w for g, w in zip(grid, placed)], price)
    k = min(k for k in bills if bills[k] <= min(bills.values()) + 1e-9)
    base = Emhass.bill(grid, price)
    assert when(answer["best"]) == SEVEN + k * STEP
    assert answer["best"]["start"] == local(6, 10, 45)
    assert answer["best"]["extra_cost"] == pytest.approx(bills[k] - base, abs=1e-3)
    assert answer["best"]["extra_cost"] == pytest.approx(0.105, abs=1e-3)
    assert answer["now"]["extra_cost"] == pytest.approx(0.443, abs=1e-3)
    assert answer["now"]["end"] == local(6, 9)
    assert answer["latest_start"] == local(6, 15)
    assert answer["estimate"] is False and answer["reason"] is None
    assert len(kitchen.emhass.payloads) == 6  # free, reference, now, three others


def test_alternatives_are_an_hour_apart_and_never_after_the_latest_start(kitchen):
    answer = kitchen.ask()
    starts = [when(answer["best"]), *map(when, answer["alternatives"])]
    assert len(starts) == 4
    for i, a in enumerate(starts):
        assert a <= datetime.fromisoformat(answer["latest_start"])
        assert all(abs(a - b) >= timedelta(hours=1) for b in starts[:i])
    costs = [a["extra_cost"] for a in answer["alternatives"]]
    assert costs == sorted(costs) and costs[0] >= answer["best"]["extra_cost"]


def test_loaded_in_the_evening_for_breakfast(tmp_path):
    kitchen = Kitchen(tmp_path, now=datetime(2026, 7, 6, 21, 0, tzinfo=TZ))
    answer = kitchen.ask()
    assert answer["ready_by"] == local(7, 6, 30)
    assert answer["latest_start"] == local(7, 4, 30)
    assert datetime.fromisoformat(answer["best"]["end"]) <= datetime.fromisoformat(
        answer["ready_by"]
    )


@pytest.mark.parametrize(
    "now, latest, hours",
    [
        # 30 March nights are 23 h, 25 October nights 25 h: the program keeps its 2 h
        ("2026-03-28T21:00:00+01:00", "2026-03-29T04:30:00+02:00", 6.5),
        ("2026-10-24T21:00:00+02:00", "2026-10-25T04:30:00+01:00", 8.5),
        # the last start lies on the other side of the change
        ("2026-03-28T21:00:00+01:00", "2026-03-29T00:15:00+01:00", 3.25),
        ("2026-10-24T21:00:00+02:00", "2026-10-25T02:15:00+02:00", 5.25),
    ],
)
def test_nights_with_a_clock_change(tmp_path, now, latest, hours):
    kitchen = Kitchen(tmp_path, now=datetime.fromisoformat(now))
    ready = {} if hours > 6 else {"ready_by": "03:15"}
    answer = kitchen.ask(**ready)
    assert answer["latest_start"] == latest
    gap = datetime.fromisoformat(latest) - kitchen.now
    assert gap == timedelta(hours=hours)
    assert when(answer["best"]) <= datetime.fromisoformat(latest)


def test_a_time_the_clock_skips_is_refused_and_a_repeated_one_is_found():
    evening = datetime(2026, 3, 28, 21, 0, tzinfo=TZ)
    with pytest.raises(NoSuchTime, match="02:30 does not exist on 2026-03-29"):
        next_local("02:30", evening, TZ)
    after = datetime(2026, 3, 29, 4, 0, tzinfo=TZ)
    assert next_local("02:30", after, TZ).astimezone(TZ).day == 30
    first_pass = datetime(2026, 10, 25, 2, 45, tzinfo=TZ, fold=0)
    found = next_local("02:30", first_pass, TZ).astimezone(TZ)
    assert found.isoformat() == "2026-10-25T02:30:00+01:00"


def test_quiet_window_moves_the_last_start_and_splits_the_search(tmp_path):
    kitchen = Kitchen(tmp_path, now=datetime(2026, 7, 6, 18, 0, tzinfo=TZ))
    answer = kitchen.ask("dryer", ready_by="07:30")
    assert answer["latest_start"] == local(6, 20)  # done before 22:00, not after 06:00
    assert answer["estimate"] is True
    answer = kitchen.ask("dryer", ready_by="08:30")
    assert answer["latest_start"] == local(7, 6, 30)
    for start in (answer["best"], *answer["alternatives"]):
        begin, end = (datetime.fromisoformat(start[k]) for k in ("start", "end"))
        assert end <= datetime(2026, 7, 6, 22, tzinfo=TZ) or begin >= datetime(
            2026, 7, 7, 6, tzinfo=TZ
        )


def test_quiet_counts_phases_without_power(tmp_path):
    """The program idles in its second hour; EMHASS's own mask looks at power only."""
    kitchen = Kitchen(tmp_path, now=datetime(2026, 7, 6, 18, 0, tzinfo=TZ))
    program = Program(profile_w=[2000, 0], step_min=60)
    answer = kitchen.ask(None, program=program, ready_by="23:30", quiet=["21:00-22:30"])
    assert answer["latest_start"] == local(6, 19)
    assert when(answer["best"]) <= datetime(2026, 7, 6, 19, tzinfo=TZ)


def test_too_late_to_be_ready(tmp_path):
    kitchen = Kitchen(tmp_path, now=datetime(2026, 7, 6, 5, 0, tzinfo=TZ))
    answer = kitchen.ask()
    assert answer["best"] is answer["latest_start"] is answer["now"] is None
    assert answer["ready_if_started_now"] == local(6, 7)
    assert "cannot be ready by 2026-07-06T06:30" in answer["reason"]
    assert kitchen.emhass.payloads == []


def test_less_than_a_step_left_starts_at_once(tmp_path):
    kitchen = Kitchen(tmp_path, now=datetime(2026, 7, 6, 4, 24, tzinfo=TZ))
    answer = kitchen.ask(ready_by="06:29")
    assert when(answer["best"]) == kitchen.now
    assert answer["latest_start"] == local(6, 4, 29)


@pytest.mark.parametrize(
    "error, words",
    [
        (httpx.ConnectError("gone"), "planner unreachable"),
        (NoSolution("dry run is 'infeasible'"), "no plan: .*infeasible"),
        (PlanRejected("needs v0.18.7"), "needs v0.18.7"),
    ],
)
def test_without_a_planner_the_last_start_is_still_there(kitchen, error, words):
    kitchen.emhass.error = error
    answer = kitchen.ask()
    assert answer["latest_start"] == local(6, 15)
    assert answer["best"] is None
    assert answer["now"]["start"] == SEVEN.isoformat()
    assert re.search(words, answer["reason"])


def test_a_program_longer_than_the_horizon_is_never_sent(kitchen):
    program = Program(energy_wh=1000, duration_min=23 * 60)
    ready_by = (SEVEN + timedelta(days=3)).isoformat()
    kitchen.scheduler._horizon = 48
    answer = kitchen.ask(None, program=program, ready_by=ready_by)
    assert "no start fits into the 12:00:00" in answer["reason"]
    assert kitchen.emhass.payloads == []


@pytest.mark.parametrize(
    "request_, words",
    [
        ({"machine": "pump"}, "nothing about its duration"),
        ({"not_before": "18:00"}, "after ready_by"),
        ({"ready_by": "25:00"}, "no such|must look like"),
        ({"quiet": ["22-06"]}, "must look like"),
        ({"machine": None}, "name a template"),
    ],
)
def test_wrong_questions_are_refused(kitchen, request_, words):
    with pytest.raises(ValueError, match=words):
        kitchen.ask(**request_)


def test_a_step_boundary_in_between_is_asked_again(kitchen):
    kitchen.emhass.shift = [STEP]
    assert kitchen.ask()["best"]["start"] == local(6, 10, 45)
    kitchen.emhass.shift = [STEP, STEP]
    answer = kitchen.ask()
    assert answer["best"] is None and "anchored at" in answer["reason"]


def test_asking_changes_no_file(kitchen):
    kitchen.registry.upsert(
        make_demand(
            deadline=SEVEN + timedelta(hours=4), expires_at=SEVEN + timedelta(hours=5)
        ).model_copy(update={"id": "car"}),
        now=SEVEN,
    )
    kitchen.confirm(machine="dryer", ready_by="17:00", start="10:00")
    before = {p.name: p.read_bytes() for p in kitchen.path.iterdir()}
    kitchen.ask()
    kitchen.now += timedelta(hours=9)  # demand and run are over: still no clean-up
    kitchen.ask(ready_by="23:00")
    assert {p.name: p.read_bytes() for p in kitchen.path.iterdir()} == before


# -- programs ------------------------------------------------------------------------------


@pytest.mark.parametrize("step_min", [5, 15, 30, 60])
@pytest.mark.parametrize("offset_min", [0, 7, 20])
def test_profile_keeps_its_energy_on_every_grid(step_min, offset_min):
    program = Program(profile_w=PROFILE, step_min=15)
    step = timedelta(minutes=step_min)
    watts = program.on_grid(step, timedelta(minutes=offset_min) % step)
    assert sum(watts) * step_min / 60 == pytest.approx(1312.5, abs=0.01)


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"energy_wh": 1000},
        {"profile_w": [100, 200]},
        {"profile_w": [0, 0], "step_min": 15},
        {"profile_w": [100], "step_min": 15, "energy_wh": 25},
        {"energy_wh": 1000, "duration_min": 1500},
        {"profile_w": [float("inf")], "step_min": 15},
    ],
)
def test_program_needs_a_length_and_one_form(fields):
    with pytest.raises(ValidationError):
        Program(**fields)


# -- confirmed runs ---------------------------------------------------------------------------


def test_confirmed_run_stays_at_its_place_until_it_is_over(kitchen):
    answer = kitchen.ask()
    run = kitchen.confirm(answer=answer["id"])
    assert run["state"] == "planned" and run["chosen_start"] == local(6, 10, 45)
    begin = datetime.fromisoformat(run["chosen_start"])
    delivered = 0.0
    while kitchen.now < SEVEN + timedelta(hours=9):
        if kitchen.now.hour == 13 and kitchen.now.minute == 0:
            kitchen.start()  # restart in the middle of the run
        sequences = kitchen.cycle()
        if kitchen.now >= begin + timedelta(hours=2):
            assert sequences == []
        else:
            ((start, watts),) = sequences
            assert kitchen.now + start * STEP == max(begin, kitchen.now)
            delivered += watts[0] / 4 if start == 0 else 0
        kitchen.now += STEP
    assert delivered == pytest.approx(1312.5)  # Wh, exactly once


def test_cancelled_run_is_gone_from_the_next_payload(kitchen):
    kitchen.confirm(answer=kitchen.ask()["id"])
    assert len(kitchen.cycle()) == 1
    with pytest.raises(OwnershipError):
        kitchen.advisor.remove("dishwasher", "someone-else", now=kitchen.now)
    kitchen.advisor.remove("dishwasher", "home", now=kitchen.now)
    assert kitchen.cycle() == []
    with pytest.raises(NotFound):
        kitchen.advisor.remove("dishwasher", "home", now=kitchen.now)


def test_two_answers_for_one_hour_with_room_for_one(tmp_path):
    kitchen = Kitchen(tmp_path, limit=1300)
    first = kitchen.ask()
    washer = Program(profile_w=PROFILE, step_min=15)
    second = kitchen.ask("washer", program=washer, ready_by="17:00")
    assert when(first["best"]) == when(second["best"])
    kitchen.confirm(answer=first["id"])
    before = (tmp_path / "runs.json").read_bytes()
    with pytest.raises(Conflict, match="no plan with a start at") as exc:
        kitchen.confirm(answer=second["id"])
    assert (tmp_path / "runs.json").read_bytes() == before
    new = exc.value.suggestion
    assert when(new["best"]) != when(second["best"])
    kitchen.confirm(answer=new["id"])
    assert len(kitchen.cycle()) == 2


def test_confirming_twice_changes_nothing(kitchen):
    answer = kitchen.ask()["id"]
    first = kitchen.confirm(answer=answer)
    stored = (kitchen.path / "runs.json").read_bytes()
    kitchen.now += timedelta(minutes=3)
    assert kitchen.confirm(answer=answer) == first
    assert (kitchen.path / "runs.json").read_bytes() == stored


def test_a_start_that_has_passed_is_a_conflict_with_a_new_answer(kitchen):
    answer = kitchen.ask()
    kitchen.now = SEVEN + timedelta(hours=6)
    with pytest.raises(Conflict, match="has passed") as exc:
        kitchen.confirm(answer=answer["id"])
    assert when(exc.value.suggestion["best"]) >= kitchen.now


def test_twenty_minutes_late_on_a_thirty_minute_grid(tmp_path):
    kitchen = Kitchen(tmp_path, now=datetime(2026, 7, 6, 3, 0, tzinfo=TZ))
    kitchen.scheduler._timestep_min = 30
    program = Program(energy_wh=2000, duration_min=120)
    kitchen.confirm(
        machine="washer", program=program, ready_by="06:00", start=local(6, 4)
    )
    kitchen.now = datetime(2026, 7, 6, 4, 20, tzinfo=TZ)
    run = kitchen.running("washer")
    assert run["chosen_start"] == local(6, 4) and run["actual_start"] == local(6, 4, 20)
    assert run["end"] == local(6, 6, 20) and run["misses_ready_by"] is True
    kitchen.now = datetime(2026, 7, 6, 5, 0, tzinfo=TZ)
    # 05:00 to 06:20 is left: two full steps and 20 of 30 minutes
    assert kitchen.cycle() == [(0, [1000, 1000, 666.667])]
    kitchen.now += timedelta(minutes=2)
    assert kitchen.running("washer") == run  # a repeated report changes nothing


def test_a_running_machine_is_accepted_whatever_the_limits_say(tmp_path):
    kitchen = Kitchen(tmp_path, limit=500)
    run = kitchen.running()
    assert run["state"] == "running" and run["chosen_start"] == run["actual_start"]
    assert len(kitchen.cycle()) == 1


def test_without_a_planner_the_household_decides(kitchen):
    answer = kitchen.ask()
    kitchen.emhass.error = httpx.ConnectError("gone")
    assert kitchen.confirm(answer=answer["id"])["state"] == "planned"


def test_a_house_without_a_plan_is_not_blamed_on_the_run(kitchen):
    answer = kitchen.ask()
    kitchen.emhass.error = NoSolution("infeasible anyway")
    assert kitchen.confirm(answer=answer["id"])["state"] == "planned"


def test_machine_that_is_also_a_demand_is_refused(kitchen):
    kitchen.advisor._templates.start("dishwasher", source="home", now=SEVEN)
    with pytest.raises(OwnershipError, match="also registered as a demand"):
        kitchen.confirm(answer=kitchen.ask()["id"])


def test_run_beyond_the_horizon_waits_and_a_cut_one_keeps_its_place(kitchen):
    program = Program(energy_wh=2000, duration_min=120)
    kitchen.confirm(
        machine="washer", program=program, ready_by=local(7, 12), start=local(7, 8)
    )
    assert kitchen.cycle() == []
    kitchen.now += timedelta(hours=2)
    assert kitchen.cycle() == [(92, [1000] * 4)]


def test_payload_without_runs_is_unchanged(kitchen):
    demand = make_demand(
        deadline=SEVEN + timedelta(hours=4), expires_at=SEVEN + timedelta(hours=5)
    )
    kitchen.registry.upsert(demand, now=SEVEN)
    kitchen.cycle()
    kitchen.scheduler._runs = None
    kitchen.cycle()
    with_store, without = kitchen.solver.calls
    assert with_store == without


def test_run_beside_a_demand_and_a_fixed_load(kitchen):
    kitchen.confirm(answer=kitchen.ask()["id"])
    demand = make_demand(
        id="car",
        deadline=SEVEN + timedelta(hours=4),
        expires_at=SEVEN + timedelta(hours=5),
    )
    kitchen.registry.upsert(demand, now=SEVEN)
    fixed = {
        "nominal_power_of_deferrable_loads": [3000],
        "operating_hours_of_each_deferrable_load": [0],
        "treat_deferrable_load_as_semi_cont": [False],
        "start_timesteps_of_each_deferrable_load": [0],
        "end_timesteps_of_each_deferrable_load": [0],
        "def_load_config": [{"thermal_config": {}}],
    }
    kitchen.scheduler._fixed_loads = 1
    kitchen.scheduler._extra = fixed
    asyncio.run(kitchen.scheduler.run_once())
    payload = kitchen.solver.calls[-1]
    assert payload["number_of_deferrable_loads"] == 3
    assert payload["nominal_power_of_deferrable_loads"] == [3000, 2000, PROFILE]
    assert payload["def_load_config"] == [{"thermal_config": {}}, {}, {}]


# -- dry-run call ----------------------------------------------------------------------------

URL = "http://emhass:5000/api/v1/dry-run/naive-mpc-optim"
OK = {"status": "ok", "schema_version": "1.2", "plan": [{}], "errors": []}


@respx.mock
async def test_dry_run_sends_the_token_and_waits_once_when_busy(monkeypatch):
    waits = []

    async def sleep(s):
        waits.append(s)

    monkeypatch.setattr(emhass_driver.asyncio, "sleep", sleep)
    busy = httpx.Response(429, headers={"Retry-After": "2"}, json={"errors": []})
    route = respx.post(URL).mock(side_effect=[busy, httpx.Response(200, json=OK)])
    driver = EmhassDriver("http://emhass:5000", token="secret-token")
    assert await driver.dry_run({"a": 1}, timeout_s=5) == [{}]
    assert waits == [2.0]
    assert route.calls.last.request.headers["Authorization"] == "Bearer secret-token"
    route.mock(side_effect=[busy, busy])
    with pytest.raises(PlanRejected, match="busy"):
        await driver.dry_run({}, timeout_s=5)


@respx.mock
@pytest.mark.parametrize(
    "status, body, words",
    [
        (404, {"detail": "nope"}, "v0.18.7"),
        (401, {}, "API token"),
        (200, {**OK, "status": "infeasible"}, "infeasible"),
        (400, {"status": "not-run", "errors": ["bad list"]}, "bad list"),
        (200, {**OK, "schema_version": "2.0"}, "schema"),
    ],
)
async def test_dry_run_refusals(status, body, words):
    respx.post(URL).respond(status, json=body)
    with pytest.raises(PlanRejected, match=words):
        await EmhassDriver("http://emhass:5000").dry_run({}, timeout_s=5)


# -- transports ---------------------------------------------------------------------------------


@pytest.fixture
def client(kitchen, monkeypatch):
    for module in (programs,):
        monkeypatch.setattr(module, "utcnow", kitchen.clock)
    monkeypatch.setattr("flexd.start_times.utcnow", kitchen.clock)
    app = FastAPI()
    app.include_router(create_programs_router(kitchen.advisor))
    return TestClient(app)


def test_rest_from_question_to_finish(client):
    answer = client.post("/api/v1/suggestions", json={"machine": "dishwasher"}).json()
    body = {"answer": answer["id"], "source": "agent"}
    run = client.post("/api/v1/runs", json=body)
    assert run.status_code == 201 and run.json()["chosen_start"] == local(6, 10, 45)
    assert [r["machine"] for r in client.get("/api/v1/runs").json()] == ["dishwasher"]
    report = {"machine": "dishwasher", "source": "agent"}
    assert client.post("/api/v1/runs/running", json=report).json()["state"] == "running"
    url = "/api/v1/runs/dishwasher?source=agent"
    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 404


@pytest.mark.parametrize(
    "body, status",
    [
        ({"machine": "nobody"}, 404),
        ({"machine": "pump"}, 422),
        ({"program": {"energy_wh": 1000}, "ready_by": "06:30"}, 422),
        ({"machine": "dishwasher", "redy_by": "06:30"}, 422),
        ({"program": {"energy_wh": 1000, "duration_min": 60}}, 422),
    ],
)
def test_rest_refusals(client, body, status):
    assert client.post("/api/v1/suggestions", json=body).status_code == status


def test_rest_conflict_brings_the_new_suggestion(client, kitchen):
    answer = client.post("/api/v1/suggestions", json={"machine": "dishwasher"}).json()
    kitchen.now = SEVEN + timedelta(hours=6)
    resp = client.post("/api/v1/runs", json={"answer": answer["id"], "source": "agent"})
    assert resp.status_code == 409
    assert resp.json()["suggestion"]["best"]["start"] >= local(6, 13)


def test_plain_text_for_loxone(client, kitchen):
    base = "/simple/programs/dishwasher"
    get = lambda what: client.get(f"{base}/{what}").text  # noqa: E731
    assert (get("best"), get("best_in_min"), get("state")) == ("-", "-1", "none")
    assert client.post(f"{base}/confirm?source=loxone").status_code == 409
    assert client.post(f"{base}/ask").text == "1"
    assert get("best") == local(6, 10, 45)
    assert get("latest_start") == local(6, 15)
    assert (get("best_in_min"), get("latest_start_in_min")) == ("225", "480")
    assert (get("extra_cost"), get("reason")) == ("0.10", "")
    assert client.post(f"{base}/confirm?source=loxone").text == "1"
    assert get("state") == "planned"
    kitchen.now += timedelta(hours=9)
    assert get("latest_start_in_min") == "-1"
    assert client.post(f"{base}/cancel?source=loxone").status_code == 404


async def test_mqtt_answers_on_its_own_topic(kitchen, monkeypatch):
    monkeypatch.setattr("flexd.start_times.utcnow", kitchen.clock)
    pub = FakePublisher()
    bridge = MqttBridge(
        client=pub,
        base_topic="flexd",
        registry=kitchen.registry,
        view=FakeView(),
        scheduler=kitchen.scheduler,
        advisor=kitchen.advisor,
    )

    async def say(action, payload=""):
        await bridge.handle_message(f"flexd/programs/ha/dishwasher/{action}", payload)
        await asyncio.gather(*bridge._tasks)
        topic, reply, retained = pub.published[-1]
        assert topic == "flexd/programs/ha/dishwasher/answer" and not retained
        return json.loads(reply)

    answer = await say("ask")
    assert answer["action"] == "ask" and answer["best"]["start"] == local(6, 10, 45)
    run = await say("confirm", json.dumps({"answer": answer["id"]}))
    assert (run["source"], run["state"]) == ("ha", "planned")
    assert (await say("running"))["state"] == "running"
    assert (await say("finished"))["state"] == "finished"
    assert "no run" in (await say("cancel"))["error"]
    assert "must be a JSON object" in (await say("ask", "[]"))["error"]


# -- config ---------------------------------------------------------------------------------------


def test_off_by_default_and_profiles_from_yaml(tmp_path):
    path = tmp_path / "flexd.yaml"
    path.write_text("{}", encoding="utf-8")
    assert load_config(path).start_suggestions.enabled is False
    path.write_text(
        "templates:\n  - id: washer\n    profile_w: [2000, 100]\n"
        "    profile_step_min: 30\n    quiet: ['22:00-06:00']\n",
        encoding="utf-8",
    )
    (washer,) = load_config(path).templates
    assert (washer.nominal_power_w, washer.energy_wh) == (2000, 1050)
    assert washer.program.duration == timedelta(hours=1)
    path.write_text(
        "templates:\n  - id: washer\n    profile_w: [2000, 100]\n", encoding="utf-8"
    )
    with pytest.raises(ValidationError):
        load_config(path)


def test_quiet_blocks_cover_both_readings_of_a_changed_hour():
    since = datetime(2026, 10, 24, 20, 0, tzinfo=TZ).astimezone(timezone.utc)
    (block,) = quiet_blocks(["22:00-02:30"], TZ, since, since + timedelta(hours=10))
    assert (block[1] - block[0]) == timedelta(hours=5, minutes=30)
    start = latest_start(since + timedelta(hours=10), timedelta(hours=9), [block])
    assert start == block[0] - timedelta(hours=9)
