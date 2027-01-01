"""What the plan says for the house now, value by value (C5): status, the plain address and
MQTT say the same, and a file for Loxone Config reads it."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from flexd.access import may
from flexd.overview import house_values
from flexd.plan_view import PlanView
from flexd.registry import Registry
from flexd.transports import mqtt_bridge
from tests.house import SEVEN, House, Solver, fixed_load
from tests.test_discovery import Broker, connected
from tests.test_loxone import file as loxone_file
from tests.test_loxone import shown
from tests.test_months import Broker as PoorBroker
from tests.test_months import is_online, linked, quick, until  # noqa: F401 - a fixture
from tests.test_one_address import STEPS, ask, request, the_house
from tests.test_plan_trust import bridge_for

HOUR = timedelta(hours=1)
TOPIC = "flexd/plan/house/"
EVENING = SEVEN + timedelta(hours=9, minutes=45)  # at 17:00 the house uses more


def without_sun(records):
    return [r | {"P_PV": 0.0} for r in records]


def two_batteries(records):
    return [
        {k: v for k, v in r.items() if k != "SOC_opt"}
        | {"SOC_opt_0": r["SOC_opt"], "SOC_opt_1": 0.25}
        for r in records
    ]


def a_house(path, *, battery=False, spoil=None, **config):
    solver = Solver()
    solver.battery = battery
    solver.spoil = spoil or solver.spoil
    config = {"solve_without_demands": True} | config
    house = House(path, [], EVENING, solver, **config)
    assert house.cycle() == "ok"
    return house, TestClient(house.flexd.web_app())


def asked_through(path):
    """The house of an automation with two loads, a battery and the sun."""
    house, emhass, web = the_house(path, fixed_load_names=["Heat pump", "Hot water"])
    house.solver.battery = True
    assert ask(web, request(house)).status_code == 200
    return house, web


HOUSES = {
    "one battery": lambda path: a_house(path, battery=True),
    "two batteries": lambda path: a_house(path, battery=True, spoil=two_batteries),
    "neither sun nor battery": lambda path: a_house(path, spoil=without_sun),
    "a load of its own": lambda path: a_house(path, **fixed_load()),
    "an automation that asks": asked_through,
}


HAS = {
    "one battery": "house_w grid_w sun_w battery_w charge_pct",
    "two batteries": "house_w grid_w sun_w battery_w charge_0_pct charge_1_pct",
    "neither sun nor battery": "house_w grid_w",
    "a load of its own": "house_w grid_w sun_w load_0_w",
    "an automation that asks": "house_w grid_w sun_w battery_w charge_pct load_0_w load_1_w",
}


def over_http(web) -> dict[str, int]:
    lines = web.get("/simple/house/values").text.splitlines()
    return {k: int(v) for k, v in (line.split("=") for line in lines)}


def kept(broker) -> dict[str, str]:
    return {
        k.removeprefix(TOPIC): v
        for k, v in broker.kept.items()
        if k.startswith(TOPIC) and v
    }


def in_status(web) -> dict[str, int]:
    said = web.get("/api/v1/status").json()["house"]
    flat = {k: v for k, v in said.items() if k.endswith("_w")}
    flat |= {f"load_{n}_w": w for n, w in enumerate(said.get("loads", []))}
    charge = [p["pct"] for p in said["charge"]]
    if len(charge) == 1:
        return flat | {"charge_pct": charge[0]}
    return flat | {f"charge_{k}_pct": pct for k, pct in enumerate(charge)}


def sent(house, broker=None, bridge=None):
    if bridge is None:
        broker, bridge = connected(house, broker)
    asyncio.run(bridge.publish_plan(now=house.now))
    return broker, bridge


@pytest.mark.parametrize("which", HOUSES)
def test_every_way_says_the_same_and_follows_the_step(tmp_path, which):
    house, web = HOUSES[which](tmp_path)
    broker, bridge = sent(house)
    seen = []
    # a second before the step ends, and then the next one, with nothing planned anew
    for passes in (
        timedelta(0),
        timedelta(minutes=14, seconds=59),
        timedelta(seconds=1),
    ):
        house.now += passes
        sent(house, broker, bridge)
        status, http, mqtt = in_status(web), over_http(web), kept(broker)
        assert http.pop("valid") == 1 and mqtt.pop("valid") == "1"
        until = datetime.fromisoformat(mqtt.pop("valid_until"))
        assert http.pop("valid_for_s") == (until - house.now).total_seconds() > 0
        assert http == status == {k: int(v) for k, v in mqtt.items()}
        seen.append(http)
    assert seen[0] == seen[1] != seen[2]
    assert set(http) == set(HAS[which].split())


@pytest.mark.parametrize("which", HOUSES)
def test_the_file_for_loxone_reads_what_this_house_has(tmp_path, which):
    _, web = HOUSES[which](tmp_path)
    root = loxone_file(web, "read", whose="house")
    assert root.get("Address") == "http://192.168.1.5:8321/simple/house/values"
    assert shown(web, root) == over_http(web)


def test_the_names_in_the_file(tmp_path):
    _, web = asked_through(tmp_path)
    commands = loxone_file(web, "read", whose="house").iter("VirtualInHttpCmd")
    titles = {c.get("Check"): (c.get("Title"), c.get("Comment")) for c in commands}
    assert titles["load_0_w=\\v"][0] == "House: Load 0: Heat pump"
    assert "gives" in titles["battery_w=\\v"][1]
    rows = web.get("/api/v1/timeline").json()["rows"]
    assert [r["name"] for r in rows if r["kind"] == "fixed"] == [
        "Heat pump",
        "Hot water",
    ]


def test_a_plan_that_grows_old(tmp_path):
    house, web = a_house(tmp_path, **fixed_load())
    assert over_http(web)["load_0_w"] == 0  # planned to rest, and that is a value
    broker, bridge = sent(house)
    assert kept(broker)["load_0_w"] == "0" and kept(broker)["valid"] == "1"
    names = set(over_http(web))
    house.now += timedelta(hours=1)
    before = len(broker.published)
    sent(house, broker, bridge)
    house_topics = [
        (t.removeprefix(TOPIC), value)
        for t, value, _ in broker.published[before:]
        if t.startswith(TOPIC)
    ]
    assert house_topics[0] == ("valid", "0") and len(house_topics) == len(names)
    assert {value for _, value in house_topics[1:]} == {""}
    assert kept(broker) == {"valid": "0"}
    assert over_http(web) == dict.fromkeys(names, 0)


@pytest.mark.usefixtures("quick")
def test_the_connection_ends_for_a_while(tmp_path, monkeypatch):
    """Meanwhile a step has passed and flexd was started again. What the broker has kept
    from a plan with more loads goes, too."""
    house, _ = a_house(tmp_path, battery=True, **fixed_load())
    monkeypatch.setattr(mqtt_bridge, "utcnow", lambda: house.now)
    broker, old = PoorBroker(), TOPIC + "load_7_w"
    broker.commands = [SimpleNamespace(topic=old, payload=b"900", retain=True)]

    async def through_it_all():
        broker.kept[old] = "900"
        async with linked(house.actions, broker):
            await until(lambda: old not in broker.kept or not broker.kept[old])
            await until(is_online(broker))
            before = kept(broker)
            broker.up.clear()
            await asyncio.sleep(0.05)
            house.now += timedelta(minutes=15)
            broker.up.set()
            await until(lambda: kept(broker) != before)
        house.restart()
        async with linked(house.actions, broker):
            await until(lambda: broker.connections == 3)
            await until(is_online(broker))
        return before

    before = asyncio.run(through_it_all())
    values, until_then, _ = house.actions.house_values()
    said = {k: str(v) for k, v in values.items()}
    assert kept(broker) == said | {"valid": "1", "valid_until": until_then.isoformat()}
    assert before["valid"] == "1" and before["battery_w"] == said["battery_w"]
    assert before["charge_pct"] != said["charge_pct"] and "load_0_w" in said


def test_what_a_plan_does_not_have_any_more_is_nothing(tmp_path):
    """No sun in the hours the next one covers, and the automation has a load less."""
    house, web = asked_through(tmp_path)
    broker, bridge = sent(house)
    names = set(over_http(web))
    house.solver.spoil = without_sun
    asks = {"number_of_deferrable_loads": 1, STEPS: [4]}
    asks |= {"nominal_power_of_deferrable_loads": [2500]}
    assert ask(web, request(house, **asks)).status_code == 200
    sent(house, broker, bridge)
    http = over_http(web)
    assert set(http) == names and http["sun_w"] == http["load_1_w"] == 0
    assert kept(broker)["sun_w"] == kept(broker)["load_1_w"] == "0"
    assert "loads" in web.get("/api/v1/status").json()["house"]


def test_a_load_more_while_the_step_of_the_plan_before_still_runs(tmp_path):
    """Its second column was a machine of flexd's, and is none of the automation's loads."""
    now = datetime.now(UTC)
    view = PlanView(tmp_path / "p.json", timedelta(hours=2), timedelta(hours=1))
    row = {"P_Load": 300, "P_grid": 0, "P_deferrable0": 50, "P_deferrable1": 2000}
    old = [row | {"timestamp": (now + k * HOUR).isoformat()} for k in (0, 1)]
    new = [row | {"timestamp": (now + k * HOUR).isoformat()} for k in (1, 2)]
    view.adopt({"plan": old}, {}, now=now, loads=1)
    view.adopt({"plan": new}, {}, now=now + HOUR / 2, loads=2)
    before, after = (house_values(view, now + k * HOUR) for k in (0.6, 1.1))
    assert (before["load_0_w"], before["load_1_w"]) == (50, 0)
    assert after["load_1_w"] == 2000


@pytest.mark.parametrize("fails", ["flexd/plan/state", TOPIC + "house_w"])
async def test_the_timer_follows_the_steps_and_a_failure(tmp_path, monkeypatch, fails):
    """Nobody sends anything but the bridge itself, and the broker refuses it once."""
    monkeypatch.setattr(mqtt_bridge, "RETRY_S", 0.1)
    now, step = datetime.now(UTC), timedelta(seconds=0.5)
    view = PlanView(tmp_path / "p.json", timedelta(seconds=1.3), step)
    rows = [
        {"timestamp": (now + k * step).isoformat(), "P_Load": 100 * k} for k in range(9)
    ]
    view.adopt({"plan": rows}, {}, now=now)

    broker = Broker()
    refuse = [True]
    publish = broker.publish

    async def once(topic, *args, **kw):
        if topic == fails and refuse:
            raise OSError(refuse.pop())
        await publish(topic, *args, **kw)

    broker.publish = once
    bridge = bridge_for(Registry(tmp_path / "d.json"), view, broker)
    with pytest.raises(OSError):
        await bridge.publish_plan()
    assert "valid" not in kept(broker)
    await asyncio.sleep(1.8)
    bridge.close()
    said = [v for t, v, _ in broker.published if t == TOPIC + "house_w"]
    assert said == ["0", "100", "200", ""]
    assert kept(broker) == {"valid": "0"}


def test_before_the_first_plan(tmp_path):
    house = House(tmp_path, [])
    web = TestClient(house.flexd.web_app())
    assert over_http(web) == {"valid": 0, "valid_for_s": 0}
    answer = web.get("/api/v1/house/loxone/read.xml")
    assert answer.status_code == 409 and "no plan yet" in answer.text


def test_it_tells_when_the_house_is_empty():
    """So it is for whoever may read the plan."""
    for view in ("wall", "family"):
        assert not may(view, "GET", "/simple/house/values")
        assert not may(view, "GET", "/api/v1/house/loxone/read.xml")
