"""The whole house in one answer: cars with goal, charge and plan, sun, battery, grid and
fixed loads, the same for the page and for agents."""

import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client

from flexd.config import load_config
from flexd.errors import Conflict, Invalid
from flexd.plan_view import missing_wh
from flexd.transports.evcc_optimizer import Battery, EvccState, charge_points, whose
from flexd.transports.mcp_server import create_mcp
from tests.conftest import make_demand
from tests.house import (
    ECO,
    SELL,
    SEVEN,
    STEP,
    House,
    charge_point,
    device,
    evcc_house,
    evcc_says,
    fixed_load,
)

HOUR = timedelta(hours=1)


def web(house):
    return TestClient(house.flexd.web_app())


def the_car(client, name=None):
    cars = client.get("/api/v1/status").json()["cars"]
    return next(c for c in cars if name in (None, c["name"]))


def by_hand(house, **more):
    wanted = {"energy_wh": 12000, "max_w": 4000, "min_w": 1400, "ready_by": "16:00"}
    return house.actions.plan_car("blue-car", name="Blue car", **wanted | more)


# -- a car nobody manages --------------------------------------------------------------------


def test_the_numbers_are_those_of_the_plan(tmp_path):
    house = House(tmp_path, [])
    house.solver.battery = True
    assert by_hand(house)["state"] == "planning"
    house.cycle()
    house.now += timedelta(minutes=5)
    car = the_car(web(house))
    steps = house.view.raw_plan["plan"][:12]  # the stand-in takes the first three hours
    shares = [2 / 3] + [1] * 11  # five minutes of the first step are over
    energy = sum(r["P_deferrable0"] * s / 4 for r, s in zip(steps, shares))
    cost = 0
    for r, s in zip(steps, shares):
        left_over = max(0, r["P_deferrable0"] - r["P_grid"])
        sun = min(r["P_deferrable0"], left_over)
        bought = r["P_deferrable0"] - sun
        cost += (sun * SELL + bought * r["unit_load_cost"]) * s / 4000
    plan = car["plan"]
    assert plan["energy_wh"] == pytest.approx(energy, abs=1)
    assert plan["costs"]["planned"]["cost"] == pytest.approx(cost, abs=0.001)
    assert (car["state"], plan["now_w"], plan["missing_wh"]) == ("due", 4000, 0)
    assert plan["blocks"][-1]["end"] == "2026-07-06T10:00:00+02:00"
    picture = web(house).get("/api/v1/timeline").json()
    last = house.view.raw_plan["plan"][-1]["SOC_opt"]
    assert picture["flows"]["charge"][0][-1]["pct"] == round(100 * last) == 50
    # one row in the picture, the same blocks
    (row,) = [r for r in picture["rows"] if r["id"] == "blue-car"]
    assert (row["name"], row["blocks"]) == ("Blue car", plan["blocks"])


def test_a_later_time_can_cost_less_than_now(tmp_path):
    house = House(tmp_path, [])
    by_hand(house, not_before="12:00")
    house.cycle()
    costs = the_car(web(house))["plan"]["costs"]
    assert (
        "at_once" in costs and costs["at_once"] == costs["planned"]
    )  # not before twelve
    # the same without that wish would begin with the dear morning
    house.actions.withdraw("blue-car", "household")
    by_hand(house)
    house.cycle()
    assert (
        the_car(web(house))["plan"]["costs"]["at_once"]["cost"]
        > costs["planned"]["cost"]
    )


def test_a_goal_that_is_missed(tmp_path):
    house = House(tmp_path, [])
    by_hand(house, ready_by="09:00")  # 8 of 12 kWh
    house.cycle()
    car = the_car(web(house))
    assert car["plan"]["missing_wh"] == 4000


def test_changed_and_withdrawn(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    client = web(house)
    body = {"energy_wh": 9000, "max_w": 11000, "ready_by": "07:30", "name": "Blue car"}
    new = {"If-None-Match": "*"}
    assert (
        client.put("/api/v1/cars/blue-car", json=body, headers=new).status_code == 200
    )
    assert (
        client.put("/api/v1/cars/blue-car", json=body, headers=new).status_code == 409
    )
    more = body | {"energy_wh": 5000}
    changed = client.put("/api/v1/cars/blue-car", json=more).json()
    assert changed["goal"]["energy_wh"] == 5000 and changed["editable"]
    assert changed["goal"]["ready_by"] == "2026-07-06T07:30:00+02:00"
    assert client.put("/api/v1/cars/washer", json=body).status_code == 409
    wrong = client.put("/api/v1/cars/blue-car", json=body | {"min_w": 20000})
    assert wrong.status_code == 422 and "p_min_w" in wrong.text
    there = {"If-Match": "*"}
    assert client.put("/api/v1/cars/red", json=body, headers=there).status_code == 409
    assert client.put("/api/v1/cars/blue-car", json=body, headers=there).is_success
    gone = client.delete("/api/v1/demands/blue-car?source=household")
    assert gone.status_code == 204
    assert client.get("/api/v1/status").json()["cars"] == []


def test_a_name_survives_a_restart_and_moves_nothing(tmp_path):
    house = House(tmp_path, [])
    by_hand(house)
    house.cycle()
    asked = house.asked
    house.actions.plan_car(
        "blue-car", energy_wh=12000, max_w=4000, min_w=1400, ready_by="16:00", name="B"
    )
    assert house.asked == asked  # nothing to plan anew
    house.registry.flush()
    house.restart()
    assert the_car(web(house))["name"] == "B"


def test_the_car_of_another_client_is_its_own(tmp_path):
    house = House(tmp_path, [])
    until = SEVEN + 5 * HOUR
    for name, kind in (("car", "ev"), ("pump", "generic")):
        demand = make_demand(
            id=name, source="ha", type=kind, deadline=until, expires_at=until
        )
        house.registry.upsert(demand, now=house.now)
    (car,) = web(house).get("/api/v1/status").json()["cars"]
    assert (car["id"], car["source"], car["editable"]) == ("car", "ha", False)


def test_a_first_step_that_is_half_over_gives_half(tmp_path):
    house = House(tmp_path, [])
    house.now += timedelta(minutes=5)
    by_hand(
        house, energy_wh=1000, min_w=0, ready_by="07:15"
    )  # one step, 5 of 15 min gone
    house.cycle()
    car = the_car(web(house))
    assert car["plan"]["energy_wh"] == 667
    assert (car["reaches_goal"], car["plan"]["missing_wh"]) == (False, 334)
    # a quarter that the deadline cuts is no time to make up for it
    by_hand(house, energy_wh=1000, min_w=0, ready_by="07:20")
    house.cycle()
    assert the_car(web(house))["reaches_goal"] is False
    # with time behind it the next plan makes up for it
    by_hand(house, energy_wh=1000, min_w=0, ready_by="08:00")
    house.cycle()
    assert the_car(web(house))["reaches_goal"] is True


def test_nothing_is_said_about_a_goal_the_plan_does_not_know(tmp_path):
    house = House(tmp_path, [])
    by_hand(house, energy_wh=4000)
    house.cycle()
    assert the_car(web(house))["reaches_goal"] is True
    by_hand(house, energy_wh=20000)
    assert the_car(web(house))["reaches_goal"] is None
    by_hand(house, energy_wh=4000)
    assert the_car(web(house))["reaches_goal"] is True
    by_hand(house, energy_wh=4000, not_before="12:00")
    assert the_car(web(house))["reaches_goal"] is None


def test_a_time_that_has_passed_is_refused_and_changes_nothing(tmp_path):
    house = House(tmp_path, [])
    by_hand(house)
    with pytest.raises(Invalid, match="has passed"):
        by_hand(house, ready_by="2026-07-06T06:00:00+02:00")
    assert the_car(web(house))["goal"]["energy_wh"] == 12000


def test_evccs_names_stay_free(tmp_path):
    with pytest.raises(Conflict, match="evcc's"):
        House(tmp_path, []).actions.plan_car(
            "evcc-0", energy_wh=1, max_w=1, ready_by="16:00"
        )


@pytest.mark.parametrize(
    "wanted, planned, power, missing",
    [(100, 0, 11000, 100), (5000, 4950, 11000, 0), (20000, 19790, 3000, 210)],
)
def test_what_is_missing(wanted, planned, power, missing):
    assert missing_wh(wanted, planned, power) == missing


def test_before_the_plan_begins_nothing_is_now(tmp_path):
    house = House(tmp_path, [], solve_without_demands=True)
    house.now += timedelta(minutes=10)  # the plan begins at a quarter past
    house.solver.battery = True
    house.cycle()
    now = web(house).get("/api/v1/status").json()["house"]
    assert now is None or not {"grid_w", "battery_w"} & now.keys()


# -- evcc's cars -----------------------------------------------------------------------------


def test_a_car_of_evcc(tmp_path, monkeypatch):
    network = {"externalUrl": "https://evcc.example"}
    evcc_says(monkeypatch, charge_point(), network=network)
    house, request = evcc_house(tmp_path)
    client = web(house)
    assert client.post("/optimize/charge-schedule", json=request).status_code == 200
    status = client.get("/api/v1/status").json()
    (car,) = status["cars"]
    assert (car["id"], car["name"], car["connected"]) == ("evcc-0", "Blue car", True)
    assert (car["reading"]["charge_pct"], car["goal"]["charge_pct"]) == (40, 80)
    assert car["goal"]["ready_by"].endswith("T07:00:00+01:00")
    assert car["plan"]["missing_wh"] == 0 and not car["editable"]
    assert car["plan"]["energy_wh"] == pytest.approx(car["goal"]["energy_wh"], rel=0.06)
    assert status["evcc"]["page"] == "https://evcc.example"
    assert status["evcc"]["problem"] is None
    # evcc asks nothing any more when the car has gone and there is no battery
    house.now += timedelta(minutes=25)
    (car,) = client.get("/api/v1/status").json()["cars"]
    assert (car["state"], car["goal"], car["connected"]) == ("silent", None, None)


def test_charging_away_and_heating(tmp_path, monkeypatch):
    evcc_says(
        monkeypatch,
        charge_point(title="Heat pump", chargerFeatureHeating=True),
        charge_point(vehicleTitle="", title="Carport", connected=False, vehicleSoc=0),
        charge_point(charging=True, chargePower=10980.4),
    )
    house, request = evcc_house(tmp_path)
    client = web(house)
    client.post("/optimize/charge-schedule", json=request)
    blue, away = client.get("/api/v1/status").json()["cars"]
    assert (blue["name"], blue["state"]) == ("Blue car", "charging")
    assert blue["reading"]["power_w"] == 10980
    assert (away["name"], away["state"], away["plan"]) == ("Carport", "away", None)


@pytest.mark.parametrize(
    "points",
    [
        [charge_point(vehicleSoc=70)],  # another car than the one in the request
        [charge_point(), charge_point(vehicleTitle="Red car")],  # one too many
        ["nonsense"],
        [],
    ],
)
def test_nobody_is_named_when_it_is_not_sure(tmp_path, monkeypatch, points):
    evcc_says(monkeypatch, *points)
    house, request = evcc_house(tmp_path)
    client = web(house)
    assert client.post("/optimize/charge-schedule", json=request).status_code == 200
    (car,) = client.get("/api/v1/status").json()["cars"]
    assert car["name"] == "evcc 1" and car["reading"]["charge_pct"] is None
    assert car["goal"]["energy_wh"] > 20000 and car["plan"]["blocks"]


def test_when_evcc_gets_no_answer_the_house_hears_why(tmp_path, monkeypatch):
    control = {"devices": [{"name": "home", "controllable": True}]}
    evcc_says(monkeypatch, charge_point(), battery=control)
    house, request = evcc_house(tmp_path)
    client = web(house)
    assert client.post("/optimize/charge-schedule", json=request).status_code == 500
    status = client.get("/api/v1/status").json()
    assert "home" in status["evcc"]["problem"]
    assert (status["cars"][0]["state"], status["cars"][0]["plan"]) == ("no_plan", None)


def test_a_refused_request_does_not_take_over_a_plan(tmp_path, monkeypatch):
    evcc_says(monkeypatch, charge_point())
    house, request = evcc_house(tmp_path)
    client = web(house)
    client.post("/optimize/charge-schedule", json=request)
    assert the_car(client)["reaches_goal"] is True
    control = {"devices": [{"name": "home", "controllable": True}]}
    evcc_says(monkeypatch, charge_point(vehicleTitle="Red car"), battery=control)
    client.post("/optimize/charge-schedule", json=request)
    red = the_car(client, "Red car")
    assert (red["plan"], red["reaches_goal"], red["state"]) == (None, None, "no_plan")


@pytest.mark.parametrize("network", ["offline", {"externalUrl": 5}, ["x"], None])
def test_the_guard_of_the_battery_does_not_hang_on_the_link(
    tmp_path, monkeypatch, network
):
    control = {"devices": [{"name": "home", "controllable": True}]}
    evcc_says(monkeypatch, charge_point(), battery=control, network=network)
    house, request = evcc_house(tmp_path)
    request["batteries"] = request["batteries"][:1]  # evcc does not name its battery
    answer = web(house).post("/optimize/charge-schedule", json=request)
    assert answer.status_code == 500 and "home" in answer.json()["message"]


def test_a_goal_that_is_charged_anyway(tmp_path, monkeypatch):
    evcc_says(monkeypatch, charge_point())
    house, request = evcc_house(tmp_path)
    car = request["batteries"][0]
    slots = len(car["s_goal"])
    car["p_demand"] = [0] + [2760] * 10 + [0] * (slots - 11)  # 27.6 kWh for 26.7
    client = web(house)
    assert client.post("/optimize/charge-schedule", json=request).status_code == 200
    blue = the_car(client)
    assert (blue["goal"]["energy_wh"], blue["reaches_goal"]) == (26667, True)
    assert blue["goal"]["ready_by"].endswith("T07:00:00+01:00")


def test_a_goal_in_the_middle_of_charging_anyway(tmp_path, monkeypatch):
    evcc_says(monkeypatch, charge_point())
    house, request = evcc_house(tmp_path)
    car = request["batteries"][0]
    car["p_demand"] = [2760] * len(car["s_goal"])  # far beyond seven o'clock
    client = web(house)
    client.post("/optimize/charge-schedule", json=request)
    blue = the_car(client)
    assert blue["reached_at"] == blue["goal"]["ready_by"]


def test_a_car_that_does_not_draw_what_was_planned(tmp_path, monkeypatch):
    """evcc says the same energy again, and the time gets short."""
    evcc_says(monkeypatch, charge_point())
    house, request = evcc_house(tmp_path)
    client = web(house)
    client.post("/optimize/charge-schedule", json=request)
    demand = house.registry.get("evcc-0")
    assert house.view.shortfall_wh(demand) == 0
    begins = datetime.fromisoformat(house.view.raw_plan["plan"][0]["timestamp"])
    # it needs ten steps, and one of them is over without a change
    late = {"updated_at": begins + STEP, "deadline": begins + 10 * STEP}
    behind = house.view.shortfall_wh(demand.model_copy(update=late))
    assert behind == pytest.approx(26667 - 9 * 2760, abs=1)
    more = late | {"deadline": begins + 11 * STEP}
    assert house.view.shortfall_wh(demand.model_copy(update=more)) == 0


def test_numbers_beyond_all_measure_do_not_cost_the_answer(tmp_path, monkeypatch):
    evcc_says(monkeypatch)
    house, _ = evcc_house(tmp_path)
    car = {"s_min": 0, "s_max": 60000, "s_initial": 0, "c_min": 0, "c_max": 0}
    car |= {"d_max": 0, "s_goal": [100]}
    series = {"dt": [900], "gt": [0], "ft": [0], "p_N": [0], "p_E": [0]}
    request = {"batteries": [car], "time_series": series, "eta_c": 1e-308}
    client = web(house)
    assert client.post("/optimize/charge-schedule", json=request).status_code == 200


def test_two_cars_of_the_same_kind_without_a_charge_stay_nameless():
    evcc = EvccState("http://evcc.lan")
    evcc.last = {
        "vehicles": {"db:1": {"capacity": 60}},
        "loadpoints": [charge_point(vehicleSoc=0), charge_point(vehicleSoc=0)],
    }
    points = charge_points(evcc)
    cars = [
        Battery(s_min=0, s_max=60000, s_initial=wh, c_min=0, c_max=11000, d_max=0)
        for wh in (12000, 42000)
    ]
    assert whose(points, cars) == [None, None]
    assert whose(points[:1], cars[:1]) == points[:1]


def test_an_address_that_is_no_page_is_no_link(tmp_path, monkeypatch):
    evcc_says(monkeypatch, network={"externalUrl": "javascript:alert(1)"})
    house, request = evcc_house(tmp_path)
    client = web(house)
    client.post("/optimize/charge-schedule", json=request)
    page = client.get("/api/v1/status").json()["evcc"]["page"]
    assert page.startswith("http://")


# -- the house -------------------------------------------------------------------------------


def test_sun_battery_grid_and_what_comes_next(tmp_path):
    names = {"fixed_load_names": ["Heat pump"]}
    house = House(tmp_path, [device("dishwasher", ECO)], **fixed_load(), **names)
    house.solver.battery = True
    house.announce("dishwasher")
    house.cycle()
    client = web(house)
    now = client.get("/api/v1/status").json()["house"]
    first = house.view.raw_plan["plan"][0]
    assert now["battery_w"] == -2000 and now["house_w"] == 300 and now["sun_w"] == 0
    assert now["grid_w"] == round(first["P_grid"])
    assert now["charge"] == [{"at": "2026-07-06T07:15:00+02:00", "pct": 55}]
    assert now["price"] == first["unit_load_cost"]
    picture = client.get("/api/v1/timeline").json()
    begins = min(b["start"] for r in picture["rows"] for b in r["blocks"])
    assert now["next"]["at"] == begins
    (fixed,) = [r for r in picture["rows"] if r["kind"] == "fixed"]
    assert fixed["name"] == "Heat pump" and "number" not in fixed
    for course in ("sun", "house", "battery", "grid"):
        parts = picture["flows"][course]
        assert all(a["end"] == b["start"] for a, b in zip(parts, parts[1:]))


def test_a_house_without_any_of_it(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.extra = {"pv_power_forecast": [0] * 96}
    assert web(house).get("/api/v1/status").json()["house"] is None  # no plan yet
    house.announce("washer")
    house.cycle()
    flows = web(house).get("/api/v1/timeline").json()["flows"]
    assert set(flows) == {"house", "grid"}
    assert web(house).get("/api/v1/status").json()["cars"] == []


def test_a_name_for_every_battery_and_no_more_names_than_loads(tmp_path):
    house = House(tmp_path, [], solve_without_demands=True)

    def two(records):
        for r in records:
            r |= {"P_batt": 100.0, "SOC_opt_0": 0.4, "SOC_opt_1": 0.7}
        return records

    house.solver.spoil = two
    house.cycle()
    charge = web(house).get("/api/v1/timeline").json()["flows"]["charge"]
    assert [c[0]["pct"] for c in charge] == [40, 70]
    file = tmp_path / "names.yaml"
    file.write_text("fixed_load_names: [Heat pump]\n", "utf-8")
    load_config(file)  # the loads of an automation that asks through flexd
    file.write_text("fixed_loads: 1\nfixed_load_names: [A, B]\n", "utf-8")
    with pytest.raises(ValueError, match="fixed_load_names has 2 names"):
        load_config(file)


# -- for agents ------------------------------------------------------------------------------


async def told(client, tool, **arguments):
    answer = await client.call_tool(tool, arguments)
    assert not answer.is_error, answer.content[0].text
    return json.loads(answer.content[0].text)


async def test_is_the_car_full_by_seven(tmp_path, monkeypatch):
    evcc_says(monkeypatch, charge_point())
    house, request = evcc_house(tmp_path)
    house.solver.battery = True
    http = web(house)
    http.post("/optimize/charge-schedule", json=request)
    async with Client(create_mcp(house.actions)) as client:
        seen = await told(client, "overview")
        (car,) = seen["cars"]
        assert car["reaches_goal"] is True and car["charge_pct"] == 40
        assert "T07:00:00+01:00" in car["goal"]["ready_by"]
        reached = datetime.fromisoformat(car["goal_reached_at"].split(" ")[0])
        assert reached <= datetime.fromisoformat(car["goal"]["ready_by"].split(" ")[0])
        assert car["read_only"] and "energy_needs" not in seen
        assert seen["planned_now"]["battery"].startswith("charges with 2000 W, 55 % at")
        assert "Blue car" not in seen["planned_now"].get("next", "")


async def test_an_agent_plans_a_car_and_takes_it_back(tmp_path):
    house = House(tmp_path, [])
    async with Client(create_mcp(house.actions)) as client:
        wanted = {"car": "blue", "energy_wh": 12000, "max_w": 4000}
        car = await told(client, "plan_car", ready_by="09:00", **wanted)
        assert car["state"].startswith("flexd is planning")
        await house.scheduler.run_once()
        (car,) = (await told(client, "overview"))["cars"]
        assert (car["reaches_goal"], car["short_by_wh"]) == (False, 4000)
        assert (await told(client, "plan_car", car="blue", energy_wh=0)) == {
            "withdrawn": "blue"
        }
        assert "cars" not in await told(client, "overview")
        refused = await client.call_tool("plan_car", wanted)
        assert refused.is_error and "until when" in refused.content[0].text
