"""The scenarios of docs/family-scenarios.md that no other test plays from beginning to end,
and that the list there names tests that exist."""

import re
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from tests.house import SEVEN, House, charge_point, evcc_house, evcc_says
from tests.test_page import browser, card, visit  # noqa: F401
from tests.test_views import key_of, planned

HERE = Path(__file__).parent
LIST = HERE.parent / "docs/family-scenarios.md"
DISHES = {"type": "dishwasher", "delay": "ready-in"}


def test_the_list_names_tests_that_exist():
    text = LIST.read_text("utf-8")
    rows = re.findall(r"^\| (\d+) \|.*\|(.*)\|$", text, re.M)
    assert [int(n) for n, _ in rows] == list(range(1, 16))
    for number, how in rows:
        named = re.findall(r"`(test_\w+)::(test_\w+)`", how)
        assert named, number
        for file, test in named:
            source = (HERE / f"{file}.py").read_text("utf-8")
            assert re.search(rf"^(async )?def {test}\(", source, re.M), (file, test)


def test_the_dishes_for_breakfast(browser, tmp_path):  # noqa: F811
    """One press on the family's page, and it says what to set at the machine."""
    evening = SEVEN - timedelta(hours=10, minutes=30)
    house = House(tmp_path, [DISHES], now=evening)
    key = key_of(house, "family")["key"]
    with visit(browser, house, width=390, at=f"#key={key}") as page:
        dishes = card(page, "Dishwasher")
        dishes.get_by_role("button", name="Loaded, use flexd's time").click()
        said = dishes.get_by_text(re.compile(r"Set its timer now: ready in \d+ h"))
        said.wait_for()
    need = house.view_of("dishwasher")
    assert need["state"] == "set" and need["ready_at"] <= "2026-07-06T07:00"
    hours = int(re.search(r"\d+", str(need["to_set"]["minutes"] / 60))[0])
    ready = evening + timedelta(hours=hours)
    assert ready <= SEVEN
    while house.now < SEVEN:
        assert [m for m in house.actions.messages() if m["to"] == "household"] == []
        house.now += timedelta(minutes=30)


def test_a_sick_child_at_two(tmp_path):
    """The night is quiet, somebody needs the machine, and the next night is quiet again."""
    washer = {"type": "washing-machine", "id": "washer", "quiet": ["22:00-06:00"]}
    house = House(tmp_path, [washer], now=SEVEN - timedelta(hours=4, minutes=45))
    house.actions.running("washer", source="page", program="quick")
    assert house.view_of("washer")["state"] == "running"
    house.now += timedelta(minutes=50)
    house.actions.taken_out("washer")
    assert house.actions.messages() == []
    house.now = SEVEN + timedelta(hours=14)
    tomorrow = (SEVEN + timedelta(days=1, hours=5)).isoformat()
    house.actions.announce("washer", source="page", ready_by=tomorrow)
    planned(house)
    start = house.start("washer")
    assert start is not None and not (start.hour >= 22 or start.hour < 6)


def test_holidays_and_then_guests(tmp_path):
    """What is different this week ends by itself, and an early wish is about one load."""
    house = House(tmp_path, [{"type": "dishwasher"}])
    was = house.actions.list_devices()[0]["definition"]
    house.actions.set_exception("quiet", until="10:00")
    house.now += timedelta(hours=4)
    assert house.actions.exceptions() == {}
    usual, _ = house.actions.announce("dishwasher", source="page")
    house.actions.cancel("dishwasher")
    guests, _ = house.actions.announce("dishwasher", source="page", ready_by="16:00")
    after, _ = house.actions.announce("dishwasher", source="page", another=True)
    assert guests["ready_by"].startswith("2026-07-06T16:00")
    house.actions.running("dishwasher", source="page")
    house.now += timedelta(hours=4)
    house.actions.done("dishwasher")
    later = house.actions.need(after["id"])
    assert later["ready_by"] not in (None, guests["ready_by"])
    assert house.actions.list_devices()[0]["definition"] == was
    assert usual["ready_by"] != guests["ready_by"]


@pytest.mark.parametrize("used", [False, True])
def test_a_day_without_flexd(tmp_path, used):
    """Nothing is made up about the day, nothing happens late by itself, and the house can go
    on."""
    house = House(tmp_path, [{"type": "washing-machine", "id": "washer"}])
    house.actions.announce("washer", source="page")
    house.actions.set_start("washer", "09:00")
    house.now += timedelta(days=1)
    house.restart()
    assert house.view_of("washer")["state"] == "unconfirmed"
    assert house.runs() == {}
    if used:  # somebody has washed with the buttons of the machine
        house.actions.taken_out("washer")
        assert house.view_of("washer")["state"] == "done"
    house.actions.announce("washer", source="page")
    planned(house)
    assert house.start("washer") >= house.now - timedelta(minutes=1)


def test_nobody_moves_it_over(tmp_path):
    """The dryer is not taken for loaded, the task stays, and there is one reminder."""
    machines = [
        {"type": "washing-machine", "id": "washer"},
        {"type": "dryer", "id": "dryer"},
    ]
    house = House(tmp_path, machines, now=SEVEN + timedelta(hours=3, minutes=30))
    house.actions.announce("washer", source="page", then="dryer")
    house.actions.running("washer", source="page")
    house.now += timedelta(hours=3, minutes=30)
    house.actions.done("washer")
    rung = []
    for _ in range(48):  # four hours
        if house.now.minute % 15 == 0:
            planned(house)
        rung += [m["id"] for m in house.actions.news("phone")["new"]]
        assert house.view_of("dryer")["state"] == "open"
        (task,) = house.actions.at_a_glance()["tasks"]
        assert task["then"]["id"] == "dryer"
        house.now += timedelta(minutes=5)
    assert len(rung) == 2
    house.actions.running("dryer", source="page")
    assert house.actions.at_a_glance()["tasks"] == []


def test_ten_days_away(tmp_path):
    """No machine, no message, nothing on the wall; the car is charged all the same."""
    house = House(tmp_path, [{"type": "dishwasher"}])
    house.actions.announce("dishwasher", source="page")
    house.actions.set_exception("away", until="2026-07-15")
    house.actions.plan_car("car", energy_wh=8000, max_w=4000, ready_by="20:00")
    planned(house)
    (car,) = house.actions.list_cars()
    assert car["reaches_goal"] and house.view_of("dishwasher")["start_at"] is None
    for _ in range(10):
        planned(house)
        assert house.actions.messages() == []
        glance = house.actions.at_a_glance()
        assert (glance["tasks"], glance["running"]) == ([], [])
        house.now += timedelta(days=1)
    assert house.actions.exceptions() == {}


def test_two_cars_and_too_little_power(browser, tmp_path, monkeypatch):  # noqa: F811
    """11 kW each behind 12: the house keeps its plan, and the page says that a car has
    none."""
    evcc_says(
        monkeypatch,
        charge_point(vehicleTitle="Blue car"),
        charge_point(title="Carport", vehicleTitle="Red car", vehicleName="db:2"),
        network={"externalUrl": "https://evcc.example"},
    )
    house, request = evcc_house(tmp_path, [{"type": "dishwasher"}], now=SEVEN)
    house.solver.limit = 12000
    house.announce("dishwasher")
    first = request["batteries"][0]
    series = {k: v for k, v in request["time_series"].items()}
    both = request | {"batteries": [first, first], "time_series": series}
    with visit(browser, house, at="#house") as page:
        root = page.url.split("#")[0]
        answer = httpx.post(f"{root}optimize/charge-schedule", json=both, timeout=60)
        assert answer.status_code == 500, answer.text
        page.reload()
        alarm = page.get_by_role("alert")
        alarm.get_by_text("evcc gets no plan for its cars").wait_for()
        page.get_by_role("link", name="Open evcc").first.wait_for()
        assert house.actions.state() == "ok"
