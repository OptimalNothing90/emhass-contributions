"""F3: what-if questions and other starts. Nothing they do may leave a trace."""

import asyncio
import hashlib
from datetime import datetime

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from flexd.emhass_driver import EmhassDriver, NoSolution, PlanRejected
from flexd.errors import Conflict, Invalid, NoAnswer, Refused, Unknown
from flexd.joint import Schedule
from tests.conftest import make_demand
from tests.house import HORIZON, SEVEN, STEP, House, device
from tests.test_joint import HOUR, local, pump
from tests.test_mcp import household

WASHER = device("washer", [2000] * 4)


def ask(house, coroutine):
    return asyncio.run(coroutine)


def car(**kw):
    times = {"deadline": SEVEN + 8 * HOUR, "expires_at": SEVEN + 9 * HOUR}
    return make_demand(id="car", **(times | {"energy_target_wh": 6000} | kw))


def files(house):
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in house.path.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def house(tmp_path):
    daily = {"id": "boiler", "nominal_power_w": 3000, "daily_hours": 1}
    house = House(
        tmp_path,
        [WASHER, device("dryer", [2500] * 4)],
        standing_demands=[daily | {"window": "06:00-22:00"}],
    )
    pump(house)
    house.announce("washer", ready_by="17:00")
    assert house.cycle() == "ok"
    return house


def test_a_question_leaves_no_trace(house):
    before = files(house), house.view.raw_plan, house.scheduler.planner.schedule
    house.at(9, 5)
    house.registry.snapshot(house.now)
    generation = house.registry.snapshot(house.now).generation
    live = len(house.driver.live)
    answer = ask(house, house.actions.what_if(car()))
    ask(house, house.actions.choices("washer"))
    assert answer["fits"] and answer["slots"]
    assert files(house) == before[0]
    assert (house.view.raw_plan, house.scheduler.planner.schedule) == before[1:]
    assert house.registry.snapshot(house.now).generation == generation
    assert house.registry.get("car") is None and len(house.driver.live) == live
    assert house.scheduler.last_result == "ok"


def test_slots_and_cost_are_those_of_a_registration(house):
    answer = ask(house, house.actions.what_if(car()))
    house.registry.upsert(car(), now=house.now)
    house.cycle()
    planned = [(a, b, w) for a, b, w, _ in house.view.intervals("car") if w]
    assert len(answer["slots"]) == 1
    assert answer["slots"][0]["start"] == house.devices.iso(planned[0][0])
    assert answer["slots"][0]["end"] == house.devices.iso(planned[-1][1])
    assert answer["extra_cost"] > 0


def test_what_moves_is_named_with_both_times(tmp_path):
    """The group leaves the washer no place beside the car."""
    group = {"id": "cellar", "max_power_w": 3000, "members": ["washer", "car"]}
    house = House(tmp_path, [WASHER], power_groups=[group])
    house.announce("washer", ready_by="12:00")
    house.cycle()
    start = house.start("washer")
    hour = {"window_start": start, "deadline": start + HOUR, "expires_at": start + HOUR}
    answer = ask(house, house.actions.what_if(car(**hour, energy_target_wh=2000)))
    (washer,) = answer["moved"]
    assert washer["device"] == "washer" and washer["before"] == start.isoformat()
    assert washer["after"] not in (None, washer["before"])
    assert house.start("washer") == start


def test_a_machine_that_would_lose_its_place_is_named(tmp_path):
    group = {"id": "cellar", "max_power_w": 3000, "members": ["washer", "car"]}
    house = House(tmp_path, [WASHER], power_groups=[group])
    house.announce("washer", ready_by="09:00")
    house.cycle()
    answer = ask(house, house.actions.what_if(car(energy_target_wh=16000)))
    (washer,) = answer["moved"]
    assert washer["after"] is None and "does not fit" in washer["reason"]


def test_the_same_id_asks_about_a_change(house):
    house.registry.upsert(car(), now=house.now)
    more = ask(house, house.actions.what_if(car(energy_target_wh=9000)))
    same = ask(house, house.actions.what_if(car()))
    assert more["extra_cost"] > 0 == same["extra_cost"]


def test_too_much_does_not_fit(house):
    hour = {"deadline": SEVEN + HOUR, "expires_at": SEVEN + HOUR}
    answer = ask(house, house.actions.what_if(car(**hour)))
    assert not answer["fits"] and "2000 of 6000 Wh" in answer["reason"]


def test_no_plan_for_it_is_an_answer_too(house):
    real = house.solver.solve

    def limited(p):
        if p["number_of_deferrable_loads"] > 3:
            raise NoSolution("EMHASS found no plan (Infeasible)")
        return real(p)

    house.solver.solve = limited
    answer = ask(house, house.actions.what_if(car()))
    assert answer["fits"] is False and "Infeasible" in answer["reason"]


@pytest.mark.parametrize(
    "error", [PlanRejected("busy"), httpx.ConnectError("gone"), TimeoutError()]
)
def test_without_emhass_the_question_waits(house, error):
    """One missing answer is enough: nobody gets half a comparison."""
    house.solver.errors = [error]
    with pytest.raises(NoAnswer):
        ask(house, house.actions.what_if(car()))
    assert house.scheduler.last_result == "ok"


async def test_questions_and_cycles_take_turns(house):
    running = 0
    solve = house.solver.dry_run

    async def one_at_a_time(payload, *, timeout_s):
        nonlocal running
        running += 1
        assert running == 1
        await asyncio.sleep(0.01)
        running -= 1
        return await solve(payload, timeout_s=timeout_s)

    house.solver.dry_run = one_at_a_time
    answers = await asyncio.gather(
        house.actions.what_if(car()),
        house.scheduler.run_once(),
        house.actions.what_if(car(energy_target_wh=1000)),
    )
    assert answers[1] == "ok" and answers[0]["fits"] and answers[2]["fits"]


def test_no_dry_run_is_made_twice(house):
    house.solver.payloads.clear()
    ask(house, house.actions.what_if(car()))
    # one for each house, and one that tells whether the start shown before still holds
    assert len(house.solver.payloads) <= 4
    house.report("cancel", "washer")
    house.solver.payloads.clear()
    ask(house, house.actions.what_if(car()))
    assert len(house.solver.payloads) == 2


async def test_a_cycle_gets_in_between_two_houses_of_a_question(house):
    order, solve, live = [], house.solver.dry_run, house.driver.run_cycle

    async def dry(payload, *, timeout_s):
        order.append("question")
        await asyncio.sleep(0.1)
        return await solve(payload, timeout_s=timeout_s)

    async def cycle(payload, last_generated_at=None):
        order.append("cycle")
        house.solver.dry_run = solve
        plan = await live(payload, last_generated_at)
        house.solver.dry_run = dry
        return plan

    house.report("cancel", "washer")
    house.solver.dry_run, house.driver.run_cycle = dry, cycle
    question = asyncio.create_task(house.actions.what_if(car()))
    await asyncio.sleep(0.02)
    await asyncio.gather(question, house.scheduler.run_once())
    assert order == ["question", "cycle", "question"]


def test_an_agent_can_ask_about_a_demand_that_is_there(house):
    house.registry.upsert(car(), now=house.now)
    ask_for = {"energy_wh": 6000, "power_w": 2000, "ready_by": "15:00"}
    more = ask(house, house.actions.what_if_energy(**ask_for))
    same = ask(house, house.actions.what_if_energy(**ask_for, instead_of="car"))
    assert more["extra_cost"] > 0.1 and same["extra_cost"] == pytest.approx(0, abs=0.05)
    with pytest.raises(Unknown):
        ask(house, house.actions.what_if_energy(**ask_for, instead_of="bus"))


# -- other starts ----------------------------------------------------------------------------


def test_other_starts_cost_more_and_now_is_among_them(house):
    found = ask(house, house.actions.choices("washer"))
    assert found["suggested"] == house.view_of("washer")["start_at"]
    starts = [o["start"] for o in found["others"]]
    assert house.now.isoformat() in starts and 2 <= len(starts) <= 4
    assert found["suggested"] not in starts
    for other in found["others"]:
        assert other["fits"] and other["extra_cost"] >= -0.021


def test_the_extra_cost_is_what_the_household_would_pay(tmp_path):
    house = House(tmp_path, [WASHER])
    house.announce("washer", ready_by="17:00")
    house.cycle()
    now = next(
        o
        for o in ask(house, house.actions.choices("washer"))["others"]
        if o["start"] == house.now.isoformat()
    )
    costs = house.actions.explain("washer")["costs"]
    difference = costs["now"]["cost"] - costs["planned"]["cost"]
    assert now["extra_cost"] == pytest.approx(difference, abs=0.002)


def test_too_late_to_choose(house):
    house.report("running", "washer", source="home")
    with pytest.raises(Conflict, match="running"):
        ask(house, house.actions.choices("washer"))


def test_no_choice_breaks_a_rule(tmp_path):
    """now is on the list, with the reason why it is none."""
    machines = [WASHER, device("dryer", [2500] * 4), device("iron", [1000] * 4)]
    tap = {"id": "tap", "one_at_a_time": True, "members": ["washer", "iron"]}
    house = House(tmp_path, machines, power_groups=[tap])
    house.report("running", "washer", source="home")
    house.announce("dryer", ready_by="17:00", after="washer")
    house.announce("iron", ready_by="17:00")
    house.cycle()
    for name in ("dryer", "iron"):
        (now, *rest) = ask(house, house.actions.choices(name))["others"]
        assert now["start"] == house.now.isoformat() and not now["fits"]
        assert now["reason"] and rest and all(o["fits"] for o in rest)
        after = local(8, 15) if name == "dryer" else local(8)
        assert all(datetime.fromisoformat(o["start"]) >= after for o in rest)


def test_choices_for_the_washer_leave_the_dryer_its_time(tmp_path):
    house = House(tmp_path, [WASHER, device("dryer", [2500] * 4)])
    house.announce("washer", ready_by="17:00")
    house.announce("dryer", ready_by="17:00", after="washer")
    house.cycle()
    for other in ask(house, house.actions.choices("washer"))["others"]:
        late = datetime.fromisoformat(other["ready"]) > local(15, 45)
        lost = [m["device"] for m in other["moved"] if m["after"] is None]
        assert other["fits"] and lost == (["dryer"] if late else [])


def test_a_suggestion_for_now_is_not_repeated(tmp_path):
    house = House(tmp_path, [WASHER])
    house.announce("washer", ready_by="08:00")
    house.cycle()
    assert ask(house, house.actions.choices("washer"))["others"] == []


# -- the doors -------------------------------------------------------------------------------


def test_over_rest(house):
    client = TestClient(house.flexd.web_app(), base_url="http://localhost")
    body = car().model_dump(mode="json", exclude_none=True)
    answer = client.post("/api/v1/what-if", json=body)
    assert answer.status_code == 200 and answer.json()["slots"]
    assert client.get("/api/v1/devices/washer/choices").json()["others"]
    assert client.get("/api/v1/devices/nothing/choices").status_code == 404
    house.solver.errors = [PlanRejected("busy")]
    refused = client.post("/api/v1/what-if", json=body)
    assert refused.status_code == 503 and refused.json() == {"detail": "busy"}


@respx.mock
async def test_a_busy_emhass_is_asked_once_more_by_the_live_cycle(monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr("flexd.emhass_driver.asyncio.sleep", sleep)
    base = "http://emhass:5000"
    stamp = "2026-07-06T07:00:00+02:00"
    plan = {"status": "ok", "generated_at": stamp, "emhass_schema_version": "1.2"}
    ran = {"status": "ok", "action": "naive-mpc-optim", "timestamp": stamp}
    respx.get(f"{base}/api/v1/last-run").side_effect = [
        httpx.Response(200, json=body) for body in ({}, ran)
    ]
    respx.get(f"{base}/api/v1/plan").side_effect = [
        httpx.Response(200, json=body) for body in ({}, plan)
    ]
    post = respx.post(f"{base}/action/naive-mpc-optim")
    post.side_effect = [
        httpx.Response(429, headers={"Retry-After": "2"}),
        httpx.Response(201),
    ]
    assert await EmhassDriver(base).run_cycle({}) == plan
    assert post.call_count == 2 and slept == [2.0]


def test_a_mask_by_position_is_flexds_business():
    from flexd.aggregator import build_runtimeparams

    masks = {"def_availability": [[0] * 48], "first_time_step_effective_time": "x"}
    payload, _ = build_runtimeparams(
        [car()], now=SEVEN, extra=masks, timestep_min=15, horizon_steps=48
    )
    assert not masks.keys() & payload.keys()


async def test_over_mcp(tmp_path):
    async with household(tmp_path) as (house, ask):
        await ask("announce", device="washer", ready_by="17:00")
        car = await ask("what_if", energy_wh=5500, power_w=11000, ready_by="16:00")
        assert car["fits"] and "(" in car["slots"][0]["start"]
        assert house.registry.list_active(now=house.now) == []
        others = (await ask("choices", device="washer"))["others"]
        assert any("(now)" in o["start"] for o in others)
        refused = await ask.refused(
            "what_if", energy_wh=-1, power_w=1, ready_by="16:00"
        )
        assert "energy_target_wh" in refused


# -- found in review -------------------------------------------------------------------------


def test_a_course_longer_than_the_plan_does_not_fit(house):
    hours = {"deadline": SEVEN + 30 * HOUR, "expires_at": SEVEN + 30 * HOUR}
    demand = car(window_start=SEVEN, course_w=[200] * 30, **hours)
    answer = ask(house, house.actions.what_if(demand))
    assert answer["slots"] and answer["fits"] is False
    assert "4800 of 6000 Wh" in answer["reason"]


def test_a_steady_pump_is_as_calm_as_in_the_live_plan(tmp_path):
    house = House(tmp_path, [])
    pump(house, steady=True, modulating=True, window_start=SEVEN + HOUR)
    house.cycle()
    house.at(7, 15)
    pump(house, steady=True, modulating=True)
    ask(house, house.actions.what_if(car()))
    for payload in house.solver.payloads[-2:]:
        assert payload["start_timesteps_of_each_deferrable_load"][-1] == 1


def test_a_short_answer_is_none(house):
    house.solver.spoil = lambda records: records[:8]
    with pytest.raises(NoAnswer, match="8 of 96 steps"):
        ask(house, house.actions.what_if(car()))


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"expires_at": SEVEN - HOUR}, Invalid),
        ({"id": "washer"}, Conflict),
        ({"id": "boiler"}, Conflict),
        ({"id": "pump", "source": "somebody"}, Refused),
    ],
)
def test_what_would_be_refused_is_refused(house, change, error):
    demand = car().model_copy(update=change)
    with pytest.raises(error):
        ask(house, house.actions.what_if(demand))


def test_a_full_house_is_full_for_questions_too(house):
    house.registry._max_demands = 1
    with pytest.raises(Refused, match="max_demands"):
        ask(house, house.actions.what_if(car()))


def test_a_demand_called_like_the_question_is_not_replaced(house):
    ask_for = {"energy_wh": 1000, "power_w": 2000, "ready_by": "15:00"}
    house.registry.upsert(car().model_copy(update={"id": "what-if-1"}), now=house.now)
    assert ask(house, house.actions.what_if_energy(**ask_for))["extra_cost"] > 0.1


async def test_waiting_counts(house, monkeypatch):
    monkeypatch.setattr("flexd.scheduler.QUESTION_BUDGET_S", 0.05)
    async with house.scheduler._cycle_lock:
        with pytest.raises(NoAnswer, match="ask again"):
            await house.actions.what_if(car())
    monkeypatch.undo()
    assert (await house.actions.what_if(car()))["fits"]


async def test_the_house_is_read_when_it_is_the_questions_turn(house):
    async with house.scheduler._cycle_lock:
        question = asyncio.create_task(house.actions.choices("washer"))
        await asyncio.sleep(0.02)
        house.at(9)
    assert local(9).isoformat() in [o["start"] for o in (await question)["others"]]


def test_a_shift_inside_a_block_is_a_move(tmp_path):
    from flexd.what_if import moved

    class Plan:
        mapping = {"pump": {}}
        schedule = Schedule()

        def __init__(self, *watts):
            self.watts = watts

        def steps(self, demand_id):
            return [
                (SEVEN + k * STEP, SEVEN + (k + 1) * STEP, w)
                for k, w in enumerate(self.watts)
            ]

    (pump,) = moved(Plan(1000, 3000), Plan(3000, 1000), [], str)
    assert [b["mean_w"] for b in pump["before"]] == [1000, 3000]


# -- found by an agent that saw flexd for the first time ---------------------------------------


def test_now_costs_the_whole_run_when_the_plan_begins_later(tmp_path):
    """At 07:10 the plan begins at 07:15. A run started now is not cheaper by what it draws
    in between."""
    house = House(tmp_path, [WASHER])
    house.extra = {
        "pv_power_forecast": [0.0] * HORIZON,
        "load_cost_forecast": [0.30] * 20 + [0.29] * (HORIZON - 20),
    }
    house.at(7, 10)
    house.announce("washer", ready_by="20:00")
    house.cycle()
    now = ask(house, house.actions.choices("washer"))["others"][0]
    assert now["start"] == house.now.isoformat()
    assert now["extra_cost"] == pytest.approx(0.02, abs=0.001)


def test_starts_that_cost_the_same_are_said_to(tmp_path):
    house = House(tmp_path, [WASHER])
    cheap = [0.30] * 12 + [0.10] * 16 + [0.30] * (HORIZON - 28)  # 10:00 to 14:00
    house.extra = {"pv_power_forecast": [0.0] * HORIZON, "load_cost_forecast": cheap}
    house.announce("washer", ready_by="20:00")
    house.cycle()
    answer = house.actions.explain("washer")
    same = answer["costs"]["same_cost"]
    assert same == {"from": local(10).isoformat(), "until": local(13).isoformat()}
    assert any("costs the same" in line for line in answer["because"])
