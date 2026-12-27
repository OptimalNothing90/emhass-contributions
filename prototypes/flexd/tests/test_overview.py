"""What people and agents see of the whole house: is it working, and the next hours."""

import asyncio
from datetime import datetime, timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from flexd.emhass_driver import EmhassDriver, PlanRejected, TokenProblem
from flexd.overview import PROBLEMS, blocks
from flexd.runtime_params import StaleInputs
from tests.conftest import make_demand
from tests.house import ECO, SEVEN, House, device, fixed_load


def status(house):
    return asyncio.run(house.actions.overview())


def rows(house):
    return {r["id"]: r for r in house.actions.timeline()["rows"]}


@respx.mock
async def test_bad_token_is_visible_before_anyone_asks_for_a_plan(tmp_path):
    house = House(tmp_path, [])
    base = "http://emhass:5000"
    driver = EmhassDriver(base)
    house.actions._driver = driver
    respx.get(f"{base}/healthz").respond(200, json={"status": "ok"})
    config = respx.get(f"{base}/get-config").respond(401, text="private response")
    assert await driver.config() is None
    status = await house.actions.overview()
    assert status["emhass"] == "ok" and status["plan"] is None
    assert status["problem"]["code"] == "token"
    assert "HTTP 401" in status["problem"]["details"]
    assert "private response" not in str(status)
    config.respond(200, json={"optimization_time_step": 15})
    assert await driver.config()
    assert (await house.actions.overview())["problem"] is None


def test_a_house_that_works(tmp_path):
    house = House(tmp_path, [device("dishwasher", ECO)])
    fresh = status(house)
    assert (fresh["state"], fresh["problem"], fresh["plan"]) == ("no-run", None, None)
    assert fresh["cycle"] == {"at": None, "result": "no-run", "reason": None}
    house.announce("dishwasher")
    house.cycle()
    now = status(house)
    assert (now["state"], now["emhass"], now["problem"]) == ("ok", "ok", None)
    assert now["now"] == now["plan"]["made_at"] == "2026-07-06T07:00:00+02:00"
    assert now["plan"]["usable_until"] == "2026-07-06T07:30:00+02:00"


@pytest.mark.parametrize(
    "error, code",
    [
        (httpx.ConnectError("no route"), "down"),
        (TokenProblem("EMHASS API token problem (HTTP 401): refused"), "token"),
        (PlanRejected("EMHASS found no plan (Infeasible)"), "rejected"),
        (StaleInputs("the document is 3 h old"), "stale_inputs"),
    ],
)
def test_what_is_wrong_and_what_to_do(tmp_path, error, code):
    house = House(tmp_path, [device("dishwasher", ECO)])
    house.announce("dishwasher")
    house.driver.live_errors = [error, error]
    house.solver.errors = [error] * 9
    house.cycle()
    found = status(house)["problem"]
    assert found["code"] == code
    assert (found["text"], found["fix"]) == PROBLEMS[code]
    assert found["details"] == (None if code == "down" else str(error))


def test_a_change_during_a_solve_is_no_problem(tmp_path):
    house = House(tmp_path, [device("dishwasher", ECO), device("dryer", ECO)])
    house.announce("dishwasher")
    house.solver.meanwhile = lambda: house.announce("dryer")
    assert house.cycle() == "rejected"
    assert status(house)["problem"] is None


def test_an_emhass_that_went_away_after_a_good_cycle(tmp_path):
    house = House(tmp_path, [])
    assert house.cycle() == "skipped"
    house.driver.answers = "no-run"  # it is there and was never asked
    assert status(house)["problem"] is None
    house.driver.answers = "down"
    assert status(house)["problem"]["code"] == "down"


@respx.mock
@pytest.mark.parametrize(
    "answer, word",
    [
        (httpx.Response(200, json={"status": "ok"}), "ok"),
        (httpx.Response(503, json={"status": "degraded", "boot_ts": "x"}), "no-run"),
        (httpx.Response(503, text="bad gateway"), "down"),
        (httpx.ConnectError("no route"), "down"),
    ],
)
async def test_an_emhass_without_a_run_is_not_down(answer, word):
    respx.get("http://emhass:5000/healthz").mock(side_effect=[answer, answer])
    driver = EmhassDriver("http://emhass:5000")
    assert await driver.reach() == word
    assert await driver.healthy() == (word == "ok")


def test_a_plan_that_is_too_old_is_a_problem_and_shows_nothing(tmp_path):
    house = House(tmp_path, [], solve_without_demands=True, **fixed_load())
    house.cycle()
    assert rows(house)["fixed-0"]["blocks"] and house.actions.timeline()["price"]
    house.now += timedelta(hours=1)
    assert status(house)["problem"]["code"] == "stale"
    later = house.actions.timeline()
    assert later["rows"] == later["price"] == []


def test_the_next_day(tmp_path):
    house = House(
        tmp_path, [device("dishwasher", ECO), device("dryer", ECO)], **fixed_load()
    )
    car = make_demand(
        id="car",
        source="evcc",
        energy_target_wh=4000,
        nominal_power_w=4000,
        deadline=SEVEN + timedelta(hours=9),
        expires_at=SEVEN + timedelta(hours=10),
    )
    house.registry.upsert(car, now=house.now)
    house.announce("dishwasher")
    house.cycle()
    house.now += timedelta(minutes=5)
    picture, found = house.actions.timeline(), rows(house)
    assert set(found) == {"dishwasher", "car", "fixed-0"}  # nobody loaded the dryer
    need = house.view_of("dishwasher")
    assert found["dishwasher"]["blocks"] == [
        {"start": need["start_at"], "end": need["ready_at"], "mean_w": 656}
    ]
    # the stand-in gives a demand its first steps; what is over is not shown
    assert found["car"]["blocks"] == [
        {
            "start": "2026-07-06T07:05:00+02:00",
            "end": "2026-07-06T08:00:00+02:00",
            "mean_w": 4000,
        }
    ]
    assert found["fixed-0"]["blocks"][0]["start"] == "2026-07-06T12:00:00+02:00"
    assert found["fixed-0"]["number"] == 1
    # the price without a gap, equal hours joined, and never beyond the picture
    price = picture["price"]
    assert price[0]["start"] == picture["from"]
    assert all(a["end"] == b["start"] for a, b in zip(price, price[1:]))
    assert all(a["value"] != b["value"] for a, b in zip(price, price[1:]))
    assert datetime.fromisoformat(price[-1]["end"]) <= datetime.fromisoformat(
        picture["to"]
    )
    assert [n["on"] for n in house.actions.list_needs() if n["id"] == "car"] == [True]


def test_a_demand_the_plan_does_not_know_is_not_shown_as_planned(tmp_path):
    house = House(tmp_path, [], solve_without_demands=True)
    house.cycle()
    late = make_demand(
        id="late",
        source="ha",
        energy_target_wh=500,
        nominal_power_w=1000,
        deadline=SEVEN + timedelta(hours=9),
        expires_at=SEVEN + timedelta(hours=9),
    )
    house.registry.upsert(late, now=house.now)
    assert rows(house)["late"]["blocks"] == []


def test_blocks_join_what_touches():
    def at(minute):
        return SEVEN + timedelta(minutes=minute)

    steps = [(at(0), at(15), 100), (at(15), at(45), 400), (at(45), at(60), 0)]
    steps += [(at(60), at(75), 200)]
    assert blocks(steps, at(0), at(70)) == [
        (at(0), at(45), 300),
        (at(60), at(70), 200),
    ]


def test_over_rest(tmp_path):
    client = TestClient(House(tmp_path, []).flexd.web_app())
    assert client.get("/api/v1/status").json()["state"] == "no-run"
    assert client.get("/api/v1/timeline").json()["rows"] == []
    assert client.post("/api/v1/check-token").status_code == 204
