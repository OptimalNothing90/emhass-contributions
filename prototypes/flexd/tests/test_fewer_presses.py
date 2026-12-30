"""flexd asks for less and says only what matters (docs/roadmap/W2-fewer-presses.md)."""

import contextlib
import json
import threading
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client

from flexd import journal
from flexd.errors import Conflict, Invalid, Refused
from flexd.transports.mcp_server import create_mcp
from tests.conftest import make_demand
from tests.house import TZ, House
from tests.test_joint import HOUR, local
from tests.test_mcp import Agent
from tests.test_queue import DISHWASHER, DRYER, WASHER, another

MINUTE = timedelta(minutes=1)


def home(path, *devices, **config):
    return House(path, [*devices] or [WASHER, DRYER], **config)


def web(house):
    return TestClient(house.flexd.web_app(), base_url="http://flexd.lan")


def loaded(house, device, **wishes):
    """One press on the page: loaded, and I do what flexd says."""
    need, _ = house.actions.announce(device, source="page", take=True, **wishes)
    house.cycle()
    return need["id"]


def messages(house, to="household"):
    return [m for m in house.actions.messages() if m["to"] == to]


def kinds(house):
    return [m["kind"] for m in messages(house)]


# -- one press for a load -------------------------------------------------------------------------


def test_one_press_and_the_time_is_taken(tmp_path):
    house = home(tmp_path, DISHWASHER)
    loaded(house, "dishwasher")
    need = house.view_of("dishwasher")
    assert need["state"] == "set" and need["chosen_start"] > local(7).isoformat()
    house.report("cancel", "dishwasher")
    # without `take` the household still decides
    house.announce("dishwasher")
    house.cycle()
    assert house.view_of("dishwasher")["state"] == "open"


def test_nobody_invents_that_it_runs(tmp_path):
    house = home(tmp_path, WASHER, worth_waiting=10)
    loaded(house, "washer", program="quick")
    house.now += 10 * MINUTE
    need = house.view_of("washer")
    assert (need["state"], need["phase"]) == ("set", "unconfirmed")


def test_a_load_that_waits_is_not_taken_when_nobody_is_there(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="quick")
    house.report("running", "washer", source="page")
    second = another(house, "washer", program="quick", take=True)
    house.now += HOUR
    house.cycle()
    assert house.actions.need(second)["state"] == "open"


def test_wash_then_dry_is_one_press(tmp_path):
    house = home(tmp_path)
    need, _ = house.actions.announce(
        "washer", source="page", then="dryer", load="towels", take=True
    )
    dryer = house.view_of("dryer")
    assert (dryer["after"], dryer["load"]) == (need["id"], "towels")
    assert need["then"] == dryer["id"]
    # and the second load, too
    need, _ = house.actions.announce(
        "washer", source="page", then="dryer", another=True
    )
    (waiting,) = [d for d in house.actions.list_devices() if d["id"] == "dryer"][0][
        "queue"
    ]
    assert waiting["after"] == need["id"]
    # pressed twice
    again, new = house.actions.announce(
        "washer", source="page", then="dryer", another=True
    )
    assert not new and again["then"] == waiting["id"]


def test_a_wash_that_cannot_be_dried_is_not_announced(tmp_path):
    house = home(tmp_path)
    for wrong in ("dreyer", "washer"):
        with pytest.raises(Refused):
            house.actions.announce("washer", source="page", then=wrong)
        assert house.view_of("washer") is None


# -- until the drum is empty -----------------------------------------------------------------------


def washed(house, **wishes):
    """A washing that ran and is over by the clock."""
    house.actions.announce("washer", source="page", program="quick", **wishes)
    house.report("running", "washer", source="page")
    first = house.view_of("washer")["id"]
    house.now += 46 * MINUTE
    return first


def full(house):
    (washer,) = [d for d in house.actions.list_devices() if d["id"] == "washer"]
    return washer["to_empty"]


def test_the_drum_is_full_until_somebody_empties_it(tmp_path):
    house = home(tmp_path)
    first = washed(house, load="towels")
    drum = full(house)
    assert (drum["need"], drum["load"]) == (first, "towels")
    assert drum["since"] == local(7, 45).isoformat()
    house.report("taken_out", "washer")
    assert full(house) is None
    need = house.actions.need(first)
    assert (need["state"], need["ended_at"]) == ("done", local(7, 45).isoformat())
    house.report("taken_out", "washer")  # by somebody else, a little later


def test_one_more_load_does_not_empty_the_drum(tmp_path):
    house = home(tmp_path)
    first = washed(house)
    another(house, "washer")
    assert full(house)["need"] == first
    house.report("taken_out", first)
    house.announce("dryer")  # and nothing holds up the others
    assert house.view_of("washer")["state"] == "open"


def test_moved_over_is_one_press_for_both(tmp_path):
    house = home(tmp_path)
    first = washed(house, then="dryer")
    house.report("running", "dryer", source="page")
    assert full(house) is None
    assert house.actions.need(first)["state"] == "done"


def test_the_next_load_says_that_the_drum_was_emptied(tmp_path):
    house = home(tmp_path)
    house.actions.announce("washer", source="page", program="quick", then="dryer")
    house.report("running", "washer", source="page")
    second = another(house, "washer")
    house.now += 50 * MINUTE
    assert full(house)
    house.actions.loaded(second, source="page", moved_over=True)
    house.cycle()
    assert full(house) is None
    assert house.view_of("dryer")["state"] == "running"
    assert house.view_of("washer")["state"] == "set"


def test_an_old_answer_does_not_touch_the_next_load(tmp_path):
    house = home(tmp_path)
    first = washed(house)
    second = another(house, "washer", program="quick")
    house.report("running", second, source="page")
    house.now += 50 * MINUTE
    house.report("taken_out", first)
    assert full(house)["need"] == second


def test_dishes_may_stay_in(tmp_path):
    house = home(tmp_path, DISHWASHER)
    house.report("running", "dishwasher", source="page")
    house.now += 5 * HOUR
    assert house.actions.list_devices()[0]["to_empty"] is None
    assert messages(house) == []


def test_an_empty_machine_does_not_run(tmp_path):
    """Whatever its clock or its meter says."""
    house = home(tmp_path)
    house.report("running", "washer", source="page")
    house.report("taken_out", "washer")
    assert house.view_of("washer")["state"] == "done" and full(house) is None
    house.announce("washer")
    with pytest.raises(Conflict):
        house.report("taken_out", house.view_of("washer")["id"])


# -- messages ----------------------------------------------------------------------------------------


def test_a_message_only_when_nobody_came(tmp_path):
    house = home(tmp_path)
    first = washed(house)
    assert messages(house) == []
    house.now += 45 * MINUTE
    (said,) = messages(house)
    assert (said["kind"], said["need"], said["again"]) == ("empty", first, False)
    assert "Washing" in said["text"] or "washer" in said["text"]
    assert {a["do"] for a in said["answers"]} == {"taken-out", "remind"}
    house.now += HOUR
    (again,) = messages(house)
    assert again["again"] and again["id"] != said["id"]
    house.now += 5 * HOUR
    assert [m["id"] for m in messages(house)] == [again["id"]]  # and no third one
    house.report("taken_out", first)
    assert messages(house) == []


def test_remind_me_later(tmp_path):
    house = home(tmp_path)
    first = washed(house)
    house.now += 45 * MINUTE
    assert messages(house)
    house.report("remind", first, in_min=20)
    assert messages(house) == []
    house.now += 20 * MINUTE
    (said,) = messages(house)
    house.now += 5 * HOUR
    assert [m["id"] for m in messages(house)] == [said["id"]]


@pytest.mark.parametrize("at_home", [[], ["06:30-22:00"]])
def test_the_card_says_when_the_next_reminder_comes(tmp_path, at_home):
    """Ready at 22:13, and the reminder waits until somebody is awake."""
    house = home(tmp_path, at_home=at_home)
    house.at(21, 0)
    first = washed(house)
    seen = []
    while full(house)["reminds_at"]:
        due = datetime.fromisoformat(full(house)["reminds_at"])
        assert due > house.now
        house.now = due - MINUTE
        before = [m["id"] for m in messages(house)]
        house.now = due
        assert [m["id"] for m in messages(house)] != before
        seen.append(f"{due.astimezone(TZ):%d %H:%M}")
    awake = ["07 06:30", "07 07:30"] if at_home else ["07 06:00", "07 07:00"]
    assert seen == awake
    house.report("remind", first, in_min=20)
    assert datetime.fromisoformat(full(house)["reminds_at"]) == due + 20 * MINUTE


def test_the_card_names_no_reminder_that_does_not_come(tmp_path):
    house = home(tmp_path)
    house.at(7)
    washed(house)
    house.actions.set_exception("away", until="21:00")
    until = datetime.fromisoformat(full(house)["reminds_at"])
    assert until == local(21)
    house.now = until - MINUTE
    assert messages(house) == []
    house.now = until
    assert kinds(house) == ["empty"]
    # by Monday nobody is told about a washing of Friday
    house = home(tmp_path / "b", at_home=["mon-fri 08:00-20:00"])
    house.at(19, day=10)
    washed(house)
    assert full(house)["reminds_at"] is None


def test_nobody_is_woken(tmp_path):
    house = home(tmp_path, at_home=["06:30-22:00"])
    house.at(21, 0)
    washed(house)
    house.at(23)
    assert messages(house) == []
    house.at(6, 30, day=7)
    assert kinds(house) == ["empty"]


def test_with_a_dryer_the_message_says_so(tmp_path):
    house = home(tmp_path)
    washed(house, then="dryer")
    house.now += 45 * MINUTE
    (said,) = messages(house)
    assert "moved-over" in {a["do"] for a in said["answers"]}


def test_no_message_while_the_dryer_is_busy(tmp_path):
    house = home(tmp_path)
    house.report("running", "dryer", source="page")
    washed(house, then="dryer")
    house.now += HOUR
    assert messages(house) == []
    house.report("done", "dryer")
    assert kinds(house) == ["empty"]


def test_a_machine_without_a_timer_needs_a_hand(tmp_path):
    house = home(tmp_path, DISHWASHER | {"delay": "none"})
    need = loaded(house, "dishwasher")
    start = datetime.fromisoformat(house.view_of("dishwasher")["chosen_start"])
    assert start > house.now and messages(house) == []
    house.now = start
    (said,) = messages(house)
    assert (said["kind"], said["need"]) == ("start", need)
    house.now += 30 * MINUTE
    assert messages(house)[0]["again"]
    house.report("running", need, source="page")
    assert messages(house) == []


def test_two_answers_at_once_are_one(tmp_path):
    house = home(tmp_path)
    first = washed(house)
    house.now += 45 * MINUTE
    (said,) = messages(house)
    client = web(house)
    path = f"/api/v1/messages/{said['id']}/answer"
    done = [client.post(path, json={"do": "taken-out"}).status_code for _ in range(2)]
    assert done == [200, 409]
    assert house.actions.need(first)["state"] == "done"


def test_a_fault_goes_to_whoever_looks_after_flexd(tmp_path):
    house = home(tmp_path, DISHWASHER)
    house.announce("dishwasher")
    house.cycle()
    house.solver.errors = [RuntimeError] * 0
    house.driver.live_errors = []
    house.driver.answers = "down"
    house.scheduler.last_result = "down"
    house.now += 30 * MINUTE
    assert messages(house, "keeper") == []  # it may come back
    house.now += 2 * HOUR
    (said,) = messages(house, "keeper")
    assert said["kind"] == "problem"
    assert messages(house) == []


# -- what the machine can do -------------------------------------------------------------------------


@pytest.mark.parametrize("delay, minutes", [("start-in", 240), ("ready-in", 480)])
def test_what_to_set_at_the_machine(tmp_path, delay, minutes):
    house = home(tmp_path, DISHWASHER | {"delay": delay, "delay_step_min": 60})
    house.at(7, 10)
    house.extra = {
        "load_cost_forecast": [0.40] * 16 + [0.10] * 80,
        "pv_power_forecast": [0.0] * 96,
    }
    house.announce("dishwasher", ready_by="20:00")  # four hours
    house.cycle()
    tell = house.view_of("dishwasher")["to_set"]
    assert tell["how"] == delay
    assert tell["minutes"] % 60 == 0 and abs(tell["minutes"] - minutes) <= 60
    start = datetime.fromisoformat(tell["start_at"])
    over = start + 4 * HOUR
    first = start if delay == "start-in" else over
    assert first == house.now + tell["minutes"] * MINUTE
    assert (
        start >= local(11)
        and tell["ready_at"] == over.astimezone(start.tzinfo).isoformat()
    )


def test_taken_at_the_step_of_the_machine(tmp_path):
    house = home(tmp_path, DISHWASHER | {"delay": "ready-in", "delay_step_min": 60})
    house.at(7, 10)
    loaded(house, "dishwasher")
    need = house.view_of("dishwasher")
    ready = datetime.fromisoformat(need["ready_at"])
    assert (ready - house.now) % HOUR == timedelta(0)


def test_a_clock_and_no_timer_at_all(tmp_path):
    house = home(tmp_path, DISHWASHER | {"delay": "clock"}, WASHER | {"delay": "none"})
    house.announce("dishwasher", "washer")
    house.cycle()
    dishes, washing = (house.view_of(n)["to_set"] for n in ("dishwasher", "washer"))
    assert (dishes["how"], dishes["minutes"]) == ("clock", None)
    assert (washing["how"], washing["minutes"]) == ("none", None)
    assert home(tmp_path / "x", DISHWASHER).view_of("dishwasher") is None


# -- exceptions that end by themselves ----------------------------------------------------------------


def test_quiet_for_longer_today(tmp_path):
    house = home(tmp_path, DISHWASHER)
    house.announce("dishwasher", ready_by="20:00")
    house.actions.set_exception("quiet", until="10:00")
    house.cycle()
    assert house.start("dishwasher") >= local(10)
    house.restart()
    assert house.actions.exceptions()["quiet"]["until"] == local(10).isoformat()
    house.at(10, 1)
    assert house.actions.exceptions() == {}
    house.at(7, day=7)  # the next day is as always
    house.report("cancel", "dishwasher")
    house.announce("dishwasher")
    house.cycle()
    assert house.start("dishwasher")


def test_away_until_friday(tmp_path):
    house = home(tmp_path)
    first = washed(house)
    waiting = another(house, "washer", program="quick")
    friday = "2026-07-10T16:00:00+02:00"
    house.actions.set_exception("away", until=friday)
    house.now += 2 * HOUR
    assert messages(house) == []
    house.cycle()
    need = house.actions.need(waiting)
    assert need["start_at"] is None or need["start_at"] >= friday
    assert need["ready_by"] > friday
    house.actions.set_exception("away")
    house.cycle()
    assert datetime.fromisoformat(house.actions.need(waiting)["start_at"]) < local(20)
    assert house.actions.need(first)


def test_until_a_day_is_over(tmp_path):
    house = home(tmp_path)
    said = house.actions.set_exception("holidays", until="2026-07-31")
    assert said["holidays"]["until"] == "2026-08-01T00:00:00+02:00"
    with pytest.raises(Invalid):
        house.actions.set_exception("away", until="2026-02-31")


def test_what_is_set_stays_when_everybody_leaves(tmp_path):
    house = home(tmp_path, DISHWASHER)
    house.announce("dishwasher")
    house.report("set", "dishwasher", start="11:00")
    house.actions.set_exception("away", until="2026-07-10T16:00:00+02:00")
    assert house.view_of("dishwasher")["chosen_start"] == local(11).isoformat()


def test_holidays_are_sundays(tmp_path):
    there = ["mon-fri 06:00-07:30", "sat,sun 08:00-22:00"]
    house = home(tmp_path, WASHER, at_home=there, worth_waiting=1)
    house.at(9)
    house.announce("washer", program="quick", ready_by="2026-07-07T07:30:00+02:00")
    house.cycle()
    assert house.start("washer") == local(4, 30, day=7)
    house.actions.set_exception("holidays", until="2026-07-31T00:00:00+02:00")
    house.cycle()
    assert house.start("washer") == house.now


@pytest.mark.parametrize(
    "kind, more",
    [
        ("party", {}),
        ("quiet", {"until": "25:00"}),
        ("away", {"until": "2026-07-07", "since": "2026-07-08T10:00:00+02:00"}),
    ],
)
def test_nonsense_about_exceptions(tmp_path, kind, more):
    house = home(tmp_path)
    with pytest.raises(Invalid):
        house.actions.set_exception(kind, **({"until": "10:00"} | more))


def test_urgent_once(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="cotton")
    house.cycle()
    assert house.start("washer") > house.now
    house.actions.go_first("washer")
    house.cycle()
    assert house.start("washer") == house.now


# -- a reserve in the car -------------------------------------------------------------------------------


def test_a_minimum_in_the_car_is_charged_at_once(tmp_path):
    house = home(tmp_path, solve_without_demands=True)
    car = {"energy_wh": 20000, "max_w": 10000, "ready_by": "2026-07-07T07:00:00+02:00"}
    house.actions.plan_car("car", **car, reserve_wh=5000)
    house.cycle()
    (shown,) = house.actions.list_cars()
    assert shown["goal"]["energy_wh"] == 20000 and shown["goal"]["reserve_wh"] == 5000
    now, _ = house.actions.setpoint("car", house.now)
    assert now.setpoint_w == pytest.approx(10000, abs=100)
    # changed, and taken out again
    house.actions.plan_car("car", **car)
    (shown,) = house.actions.list_cars()
    assert shown["goal"]["reserve_wh"] is None
    house.actions.plan_car("car", **car, reserve_wh=5000)
    house.actions.withdraw("car", "household")
    assert house.actions.list_cars() == []


# -- the doors --------------------------------------------------------------------------------------------


def test_over_rest(tmp_path):
    house = home(tmp_path)
    client = web(house)
    body = {"source": "tablet", "take": True, "then": "dryer", "program": "quick"}
    need = client.post("/api/v1/devices/washer/announce", json=body).json()
    client.post(f"/api/v1/needs/{need['id']}/running", json={"source": "tablet"})
    house.now += 95 * MINUTE
    (said,) = client.get("/api/v1/messages").json()
    path = f"/api/v1/messages/{said['id']}/answer"
    assert client.post(path, json={"do": "moved-over"}).status_code == 200
    assert client.get("/api/v1/messages").json() == []
    until = {"until": "2026-07-08T10:00:00+02:00"}
    assert client.put("/api/v1/exceptions/away", json=until).status_code == 200
    assert client.get("/api/v1/exceptions").json()["away"]
    assert client.delete("/api/v1/exceptions/away").status_code == 204
    assert client.get("/api/v1/exceptions").json() == {}
    assert client.post("/simple/devices/washer/taken-out").text == "1"


async def test_for_agents(tmp_path):
    house = home(tmp_path)
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        await ask("announce", device="washer", program="quick", then="dryer")
        await ask("report", device="washer", state="running")
        house.now += 95 * MINUTE
        seen = await ask("overview")
        assert "taken out" in json.dumps(seen["devices"][0])
        await ask("report", device="washer", state="taken_out")
        await ask("exception", kind="away", until="2026-07-08T10:00:00+02:00")
        assert "away" in (await ask("overview"))["exceptions"]
        await ask("exception", kind="away")
        assert "exceptions" not in await ask("overview")


def test_a_normal_day_takes_five_presses(tmp_path):
    """The reviewer's day: the dishes, and one washing with the dryer."""
    house, pressed = home(tmp_path, WASHER, DRYER, DISHWASHER), []

    def press(what, *args, **more):
        pressed.append(what)
        return getattr(house.actions, what)(*args, **more)

    house.at(7, 5)
    press("announce", "washer", source="page", then="dryer", take=True)
    house.cycle()
    house.now = (
        datetime.fromisoformat(house.view_of("washer")["ready_at"]) + 20 * MINUTE
    )
    press("running", "dryer", source="page")
    house.at(20, 30)
    press("announce", "dishwasher", source="page", take=True)
    house.cycle()
    assert messages(house) == [] and len(pressed) == 3
    states = {d["id"]: d["need"]["state"] for d in house.actions.list_devices()}
    assert states["dishwasher"] == "set" and full(house) is None


# -- found while simplifying ------------------------------------------------------------------------------


CAR = {"energy_wh": 20000, "max_w": 10000, "ready_by": "2026-07-07T07:00:00+02:00"}


def test_the_reserve_counts_once(tmp_path):
    house = home(tmp_path, solve_without_demands=True)
    house.actions.plan_car("car", **CAR, reserve_wh=5000)
    house.cycle()
    (car,) = house.actions.list_cars()
    assert car["plan"]["now_w"] == pytest.approx(10000, abs=100)
    # another name does not charge it once more
    house.now += 15 * MINUTE
    house.actions.plan_car("car", **CAR, reserve_wh=5000, name="Blue")
    house.now += 16 * MINUTE
    (car,) = house.actions.list_cars()
    assert car["goal"]["reserve_wh"] is None and car["name"] == "Blue"


def test_what_was_said_counts_again_after_the_exception(tmp_path):
    house = home(tmp_path, DISHWASHER)
    house.announce("dishwasher", ready_by="17:00")
    house.actions.set_exception("quiet", until="18:00")
    assert house.view_of("dishwasher")["ready_by"] > local(18).isoformat()
    house.actions.set_exception("quiet")
    assert house.view_of("dishwasher")["ready_by"] == local(17).isoformat()


def test_a_load_that_waits_hears_of_exceptions(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="quick")
    second = another(house, "washer", program="quick")
    house.actions.set_exception("quiet", until="12:00")
    assert house.actions.need(second)["expected_start"] >= local(12, 45).isoformat()
    house.actions.set_exception("quiet")
    assert house.actions.need(second)["expected_start"] < local(9).isoformat()


def test_a_dryer_that_was_called_off_takes_nothing_over(tmp_path):
    house = home(tmp_path)
    washed(house, then="dryer")
    assert full(house)["then"] == house.view_of("dryer")["id"]
    house.report("cancel", "dryer")
    assert full(house)["then"] is None


def test_urgent_after_the_time_was_taken(tmp_path):
    house = home(tmp_path, WASHER)
    loaded(house, "washer", program="cotton")
    assert house.start("washer") > house.now
    house.actions.go_first("washer")
    house.cycle()
    need = house.view_of("washer")
    assert (need["state"], house.start("washer")) == ("set", house.now)
    # what somebody has set by hand stays
    house.report("set", "washer", start="11:00")
    with pytest.raises(Conflict):
        house.actions.go_first("washer")


def test_who_follows_flexd_hears_when_it_has_no_time(tmp_path):
    house = home(tmp_path, DISHWASHER)
    house.announce("dishwasher", take=True, ready_by="20:00")
    house.now += 10 * MINUTE
    assert messages(house) == []
    house.now += 10 * MINUTE
    (said,) = messages(house)
    assert said["kind"] == "no-time" and "16:00" in said["text"]
    house.announce("dishwasher", take=True)  # there again
    house.cycle()
    assert house.view_of("dishwasher")["state"] == "set" and messages(house) == []


# -- found in the review -------------------------------------------------------------------------------------


def quarter(name, **more):
    program = {"profile_w": [1000], "step_min": 15}
    return {"id": name, "programs": [program], "delay": "start-in"} | more


def cheap_at(house, *steps):
    prices = [0.40] * 96
    for k in steps:
        prices[k] = 0.05
    house.extra = {"load_cost_forecast": prices, "pv_power_forecast": [0.0] * 96}


def test_two_timers_keep_the_power_limit(tmp_path):
    group = {"id": "cellar", "max_power_w": 1500, "members": ["a", "b"]}
    house = home(tmp_path, quarter("a"), quarter("b"), power_groups=[group])
    cheap_at(house, 3, 5)  # 07:45 and 08:15; the timers know full hours
    for name in "ab":
        house.actions.announce(name, source="page", take=True, ready_by="20:00")
    house.cycle()
    starts = [house.view_of(n)["chosen_start"] for n in "ab"]
    assert len({s for s in starts if s}) == len([s for s in starts if s]) >= 1


def test_a_timer_keeps_clear_of_other_loads(tmp_path):
    group = {"id": "cellar", "max_power_w": 1500, "members": ["a", "pump"]}
    house = home(tmp_path, quarter("a"), power_groups=[group])
    cheap_at(house, 3)
    house.registry.upsert(
        make_demand(
            id="pump",
            nominal_power_w=1000,
            energy_target_wh=250,
            window_start=local(8),
            deadline=local(8, 15),
            expires_at=local(9),
        ),
        now=house.now,
    )
    house.actions.announce("a", source="page", take=True, ready_by="20:00")
    house.cycle()
    assert house.view_of("a")["chosen_start"] != local(8).isoformat()
    assert house.cycle() == "ok"


def test_no_step_of_the_timer_fits(tmp_path):
    house = home(tmp_path, DISHWASHER | {"delay": "start-in"})
    house.actions.announce(
        "dishwasher", source="page", take=True, not_before="07:15", ready_by="11:30"
    )
    house.cycle()
    need = house.view_of("dishwasher")
    assert need["state"] == "open" and need["to_set"]["minutes"] is None
    house.report("set", "dishwasher", start="07:30")
    assert house.view_of("dishwasher")["to_set"]["minutes"] is None


def test_what_a_person_decides_meanwhile_counts(tmp_path, monkeypatch):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="quick")
    house.cycle()
    house.actions.announce("washer", source="page", take=True)
    house.report("set", "washer", start="16:00")
    with pytest.raises(Conflict):
        house.devices.set("washer", start="now", now=house.now, by_flexd=True)
    assert house.view_of("washer")["chosen_start"] == local(16).isoformat()


def test_i_follow_flexd_after_all(tmp_path):
    house = home(tmp_path, DISHWASHER)
    house.announce("dishwasher")
    house.cycle()
    house.actions.announce("dishwasher", source="page", take=True)
    assert house.view_of("dishwasher")["state"] == "set"
    # somebody else announces another load, and does not say so
    house.report("cancel", "dishwasher")
    house.actions.announce("dishwasher", source="a", take=True)
    house.actions.announce("dishwasher", source="b", program="quick")
    house.cycle()
    assert house.view_of("dishwasher")["state"] == "open"


def test_a_late_start_is_planned_anew(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="quick")
    house.cycle()
    shown = house.start("washer")
    house.now = shown + 10 * MINUTE
    house.asked = 0
    house.actions.loaded("washer", source="page")
    assert house.view_of("washer")["chosen_start"] == house.devices.rules.iso(house.now)
    assert house.asked


# answers


def answer(house, said, do):
    return web(house).post(f"/api/v1/messages/{said['id']}/answer", json={"do": do})


def test_the_first_answer_counts(tmp_path):
    house = home(tmp_path)
    washed(house, then="dryer")
    house.now += 45 * MINUTE
    (said,) = messages(house)
    assert answer(house, said, "taken-out").status_code == 200
    assert answer(house, said, "moved-over").status_code == 409
    assert house.view_of("dryer")["state"] == "open"


def test_an_answer_to_an_old_message_changes_nothing(tmp_path):
    house = home(tmp_path)
    washed(house, then="dryer")
    house.now += 45 * MINUTE
    (said,) = messages(house)
    house.report("cancel", "dryer")
    assert answer(house, said, "moved-over").status_code in (409, 422)
    assert house.view_of("dryer")["state"] == "cancelled"
    assert answer(house, said, "nonsense").status_code == 422
    # the first "later" counts
    assert answer(house, said, "remind").status_code == 200
    assert answer(house, said, "remind").status_code == 409


def test_an_old_answer_leaves_the_meter_alone(tmp_path):
    house = home(tmp_path)
    first = washed(house)
    house.actions.taken_out(first)
    house.at(10)
    for minute, watts in ((0, 1), (1, 1800), (5, 1800), (10, 1800), (11, 1), (17, 1)):
        house.at(10, minute)
        house.actions.reading("washer", watts)
    second = house.view_of("washer")
    assert (second["state"], second["id"] != first) == ("running", True)
    house.actions.taken_out(first)
    assert house.view_of("washer")["state"] == "running"


def test_moved_over_before_its_time_was_up(tmp_path):
    house = home(tmp_path, worth_waiting=1)
    loaded(house, "washer", program="quick", then="dryer")
    house.now += 43 * MINUTE
    house.report("running", "dryer", source="page")
    house.now += HOUR
    assert full(house) is None


def test_the_drum_does_not_fill_again(tmp_path):
    house = home(tmp_path)
    washed(house)
    second = another(house, "washer")
    house.actions.loaded(second, source="page")
    house.report("cancel", second)
    assert full(house) is None


# all of it or nothing


def test_refused_as_a_whole(tmp_path):
    house = home(tmp_path)
    first = washed(house, then="dryer")
    with pytest.raises(Conflict):
        house.actions.loaded(first, source="page", moved_over=True)
    assert full(house) and house.view_of("dryer")["state"] == "open"
    # ten loads wait for the dryer already
    house = home(tmp_path / "b")
    house.announce("washer", program="cotton")
    for k in range(11):
        another(house, "dryer", load=f"{k}")
    before = house.registry.program_needs(house.now)
    with pytest.raises(Conflict):
        house.actions.announce("washer", source="page", program="quick", then="dryer")
    assert house.registry.program_needs(house.now) == before


def test_one_load_goes_into_one_machine(tmp_path):
    house = home(tmp_path, WASHER, DRYER, DISHWASHER)
    house.actions.announce("washer", source="page", then="dryer", load="one")
    with pytest.raises(Refused):
        house.actions.announce("washer", source="page", then="dishwasher")
    house.actions.announce("washer", source="page", then="dryer", load="two")
    assert house.view_of("dryer")["load"] == "two"


# messages


def handed(house, client="phone"):
    return [m["id"] for m in house.actions.news(client)["new"]]


def test_two_messages_and_no_third_one_the_next_day(tmp_path):
    house, sent = home(tmp_path), []
    house.at(19)
    washed(house)
    while house.now < local(12, day=7):
        sent += handed(house)
        house.now += 5 * MINUTE
    assert len(sent) == len(set(sent)) == 2


def test_a_message_that_changes_is_handed_on_quietly(tmp_path):
    house = home(tmp_path)
    washed(house, then="dryer")
    house.now += 45 * MINUTE
    handed(house)
    house.report("cancel", "dryer")
    news = house.actions.news("phone")
    assert news["new"] == [] and len(news["changed"]) == 1
    assert "moved-over" not in {a["do"] for a in news["changed"][0]["answers"]}


def test_a_long_holiday_without_sundays(tmp_path):
    house = home(tmp_path, at_home=["mon-fri 06:00-22:00"])
    house.actions.set_exception("holidays", until="2026-08-20")
    house.at(21, day=26)
    washed(house)
    house.at(23, day=26)
    assert messages(house) == []


def test_holidays_from_noon_on(tmp_path):
    there = ["mon-fri 06:00-22:00", "sun 09:00-22:00"]
    house = home(tmp_path, at_home=there)
    house.at(6, 30)
    washed(house)
    house.at(8, 31)
    assert messages(house)
    house.actions.set_exception("holidays", since="12:00", until="2026-07-20")
    assert messages(house)


def test_a_fault_is_as_old_as_the_fault(tmp_path):
    house = home(tmp_path, DISHWASHER)
    house.announce("dishwasher")
    house.cycle()
    house.now += 2 * HOUR
    house.driver.answers = house.scheduler.last_result = "down"
    house.actions.tick()
    assert messages(house, "keeper") == []
    house.now += 61 * MINUTE
    assert len(messages(house, "keeper")) == 1


# exceptions


def test_a_need_of_the_version_before_keeps_its_wish(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="quick", ready_by="12:00")
    saved = json.loads((tmp_path / "demands.json").read_text("utf-8"))
    assert not {"wished", "take", "urgent"} & saved["program_needs"][0].keys()
    house.actions.set_exception("quiet", until="14:00")
    assert house.view_of("washer")["ready_by"] > local(14).isoformat()
    house.actions.set_exception("quiet")
    assert house.view_of("washer")["ready_by"] == local(12).isoformat()


def test_announced_while_everybody_is_away(tmp_path):
    house = home(tmp_path)
    house.actions.set_exception("away", until="2026-07-09")
    house.actions.announce("washer", source="page", take=True, ready_by="18:00")
    need = house.view_of("washer")
    assert need["state"] == "open" and need["ready_by"] > "2026-07-10"


def test_what_runs_is_not_urgent(tmp_path):
    house = home(tmp_path, WASHER)
    loaded(house, "washer", program="quick")
    house.now = house.start("washer") + 10 * MINUTE
    with pytest.raises(Conflict):
        house.actions.go_first("washer")


# the reserve


@pytest.mark.parametrize("minute", [0, 8])
def test_a_small_reserve_in_the_middle_of_a_step(tmp_path, minute):
    house = home(tmp_path, solve_without_demands=True)
    house.at(7, minute)
    car = CAR | {"energy_wh": 16000, "min_w": 4100}
    house.actions.plan_car("car", **car, reserve_wh=1000)
    house.cycle()
    charged = 0.0
    until = house.registry.get("car-forced").deadline
    assert until <= local(7, 30)
    while house.now < until:
        shown, _ = house.actions.setpoint("car", house.now)
        assert shown.setpoint_w == 0 or shown.setpoint_w >= 4099
        charged += shown.setpoint_w / 60
        house.now += MINUTE
    # not less than its charger can give in a step
    assert charged == pytest.approx(1025, abs=1)


def test_the_reserve_counts_in_the_group_of_the_car(tmp_path):
    group = {"id": "house", "max_power_w": 10000, "members": ["a", "car"]}
    machine = quarter("a") | {"programs": [{"profile_w": [1000] * 8, "step_min": 15}]}
    house = home(tmp_path, machine, power_groups=[group], solve_without_demands=True)
    house.actions.plan_car("car", **CAR, reserve_wh=5000)
    house.cycle()
    names = house.driver.live[-1]["deferrable_load_groups"][0]["names"]
    assert len(names) == 2  # the car, and what it gets at once


def test_a_reserve_takes_nothing_from_others(tmp_path):
    house = home(tmp_path, solve_without_demands=True)

    def other(source, **more):
        demand = make_demand(id="car-forced", source=source, **more)
        return house.registry.upsert(demand, now=house.now)

    other("household", nominal_power_w=2000)
    house.actions.plan_car("car", **CAR)
    assert house.registry.get("car-forced")
    assert house.actions.setpoint("nobody", house.now)[1] == "unknown"
    with pytest.raises(Conflict):
        house.actions.plan_car("car", **CAR, reserve_wh=5000)
    assert house.registry.get("car").energy_target_wh == 20000
    house.actions.withdraw("car", "household")
    assert house.registry.get("car-forced")
    with pytest.raises(Invalid):
        house.actions.plan_car("car", **(CAR | {"max_w": 0}), reserve_wh=1000)


# the doors


def test_every_door_knows_loaded(tmp_path):
    house = home(tmp_path)
    client = web(house)
    for n, call in enumerate(
        (
            lambda i: client.post(
                f"/api/v1/needs/{i}/loaded", json={"moved_over": True}
            ),
            lambda i: client.post(f"/simple/needs/{i}/loaded?moved_over=true"),
        )
    ):
        first = washed(house, then="dryer", load=f"{n}")
        second = another(house, "washer", program="quick")
        assert call(second).status_code == 200, n
        assert house.view_of("dryer")["state"] == "running"
        assert house.actions.need(first)["state"] == "done"
        house.now += 4 * HOUR
        for name in ("washer", "dryer"):
            house.report("done", name)
        house.actions.taken_out("washer")
        house.at(7, day=7 + n)
    body = {"source": "a", "then": "dryer", "wait_s": 0.01}
    said = client.post("/api/v1/devices/washer/announce", json=body).json()
    assert said["then"]


async def test_an_agent_follows_flexd_and_hears_what_to_set(tmp_path):
    house = home(tmp_path, DISHWASHER | {"delay": "start-in"})
    async with Client(create_mcp(house.actions, wait_s=0.05)) as mcp:
        ask = Agent(mcp)
        await ask("announce", device="dishwasher", take=True)
        await house.scheduler.run_once()
        need = house.view_of("dishwasher")
        assert need["state"] == "set"
        (device,) = (await ask("overview"))["devices"]
        shown = device["need"]["at_the_machine"]
        assert shown["minutes"] == need["to_set"]["minutes"]


# -- found in the second look --------------------------------------------------------------


@pytest.mark.parametrize("reserve_wh", [1000, 5000])
def test_the_reserve_leaves_room_for_what_runs(tmp_path, reserve_wh):
    group = {"id": "house", "max_power_w": 10000, "members": ["a", "car"]}
    machine = quarter("a") | {"programs": [{"profile_w": [1000] * 8, "step_min": 15}]}
    house = home(tmp_path, machine, power_groups=[group], solve_without_demands=True)
    house.report("running", "a", source="page")
    # the goal later: the stand-in puts it at the first steps of its window
    later = {"not_before": "12:00", "reserve_wh": reserve_wh}
    house.actions.plan_car("car", **CAR, **later)
    assert house.actions.setpoint("car", house.now)[0] is None  # not planned yet
    assert house.cycle() == "ok"
    shown, _ = house.actions.setpoint("car", house.now)
    assert 3900 <= shown.setpoint_w <= 9010


def test_the_reserve_is_part_of_what_is_planned(tmp_path):
    house = home(tmp_path, solve_without_demands=True)
    house.at(7, 8)
    car = CAR | {"energy_wh": 16000, "min_w": 4100}
    house.actions.plan_car("car", **car, reserve_wh=1000)
    house.cycle()
    house.at(7, 15)
    house.cycle()
    (shown,) = house.actions.list_cars()
    assert shown["plan"]["energy_wh"] == pytest.approx(16000, abs=30)
    assert shown["plan"]["now_w"] >= 4100 and shown["reaches_goal"]


def test_a_profile_of_somebody_else_is_no_reserve(tmp_path):
    house = home(tmp_path, solve_without_demands=True)
    for name in ("ev", "car-forced"):
        house.actions.register_in(
            id=name,
            source="household",
            type="ev",
            energy_target_wh=2000,
            nominal_power_w=10000,
            deadline_in_h=3,
            window_start_in_h=1,
            course_w=[1000],
        )
    assert house.actions.setpoint("ev", house.now)[0] is None
    house.actions.plan_car("car", **CAR)
    assert house.registry.get("car-forced")


def test_a_car_and_its_reserve_or_neither(tmp_path):
    house = home(tmp_path, max_demands=1)
    with pytest.raises(Conflict):
        house.actions.plan_car("car", **CAR, reserve_wh=5000)
    assert house.actions.list_cars() == []
    house.actions.plan_car("car", **CAR)
    with pytest.raises(Conflict):
        house.actions.plan_car("car", **CAR, reserve_wh=5000)
    assert house.registry.get("car").energy_target_wh == 20000
    for wrong in ({"car": "c" * 60}, {"max_w": 1e9}, {"energy_wh": 5000}):
        asked = {"car": "blue"} | CAR | {"reserve_wh": 5000} | wrong
        with pytest.raises(Invalid):
            house.actions.plan_car(**asked)


@pytest.mark.parametrize(
    ("kind", "until"), [("quiet", "12:00"), ("away", "2026-07-08")]
)
def test_urgent_keeps_clear_of_an_exception(tmp_path, kind, until):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="quick")
    house.cycle()
    house.actions.announce("washer", source="page", take=True)
    house.actions.set_exception(kind, until=until)
    house.actions.go_first("washer")
    house.cycle()
    start = house.view_of("washer")["start_at"]
    assert start is None or start >= local(12).isoformat()


def test_an_answer_is_about_the_machine_it_named(tmp_path):
    other = DRYER | {"id": "other"}
    house = home(tmp_path, WASHER, DRYER, other)
    first = washed(house, then="dryer")
    house.now += 45 * MINUTE
    (said,) = messages(house)
    house.report("cancel", "dryer")
    house.actions.announce("other", source="page", after=first)
    assert answer(house, said, "moved-over").status_code == 409
    assert house.view_of("other")["state"] == "open"
    # and the washing is out all the same
    assert answer(house, said, "taken-out").status_code == 200


def test_nothing_changes_while_somebody_answers(tmp_path, monkeypatch):
    house = home(tmp_path, WASHER, DRYER, DRYER | {"id": "other"})
    first = washed(house, then="dryer")
    dryer = house.view_of("dryer")["id"]
    house.now += 45 * MINUTE
    (said,) = messages(house)
    real, blocked = house.device_view.messages, []

    def somebody_else():
        house.report("cancel", dryer)
        house.actions.announce("other", source="page", after=first)

    def read(now, **how):
        found = real(now, **how)
        other = threading.Thread(target=somebody_else, daemon=True)
        other.start()
        other.join(0.3)
        blocked.append(other)
        assert other.is_alive()
        return found

    monkeypatch.setattr(house.device_view, "messages", read)
    assert answer(house, said, "moved-over").status_code == 200
    monkeypatch.undo()
    blocked[0].join(5)
    runs = [n for n in house.registry.program_needs(house.now) if n.actual_start]
    assert {n.id for n in runs} == {first, dryer}


def test_wishes_that_change_while_a_time_is_taken(tmp_path, monkeypatch):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="quick")
    house.cycle()
    real = house.devices.set

    def too_late(need, **how):
        house.actions.announce("washer", source="b", load="B", not_before="13:00")
        return real(need, **how)

    monkeypatch.setattr(house.devices, "set", too_late)
    house.actions.announce("washer", source="page", take=True)
    need = house.view_of("washer")
    assert need["state"] == "open" or need["chosen_start"] >= local(13).isoformat()


def test_a_refused_chain_leaves_the_order_alone(tmp_path):
    house = home(tmp_path, WASHER, DRYER, DISHWASHER)
    for name in ("dishwasher", "washer"):
        house.announce(name)
    for k in range(11):
        another(house, "dryer", load=f"{k}")
    before = house.registry.program_needs(house.now)
    chain = {"after": "dishwasher", "transfer_min": 50, "then": "dryer"}
    with pytest.raises(Conflict):
        house.actions.announce("washer", source="page", **chain)
    assert house.registry.program_needs(house.now) == before


def test_a_timer_after_a_run_that_is_over(tmp_path):
    house = home(tmp_path, WASHER, quarter("b") | {"delay_step_min": 60})
    house.report("running", "washer", source="page")
    house.at(7, 45)
    house.report("done", "washer")
    house.at(8, 30)
    cheap_at(house, 4)
    wishes = {"after": "washer", "not_before": "09:00", "ready_by": "12:00"}
    house.actions.announce("b", source="page", take=True, **wishes)
    house.cycle()
    assert house.view_of("b")["to_set"]["minutes"] == 60


def test_nobody_stands_at_the_timer_for_long(tmp_path):
    house = home(tmp_path, DISHWASHER | {"delay": "start-in"})
    times = {"not_before": "07:15", "ready_by": "11:30"}
    house.actions.announce("dishwasher", source="page", take=True, **times)
    house.cycle()
    house.now += 15 * MINUTE
    house.cycle()
    assert house.view_of("dishwasher")["state"] == "open"
    assert [m["kind"] for m in messages(house)] == ["no-time"]
    # whoever stands there now can say so
    house.actions.announce("dishwasher", source="page", take=True)
    house.cycle()
    assert house.view_of("dishwasher")["state"] == "set"


def test_nobody_is_sent_to_a_machine_at_night(tmp_path):
    plain = quarter("a") | {"delay": "none"}
    house = home(tmp_path, plain, at_home=["06:00-22:00"])
    house.at(21)
    cheap_at(house, 6)
    house.actions.announce("a", source="page", take=True, ready_by="23:30")
    house.cycle()
    house.at(22, 30)
    assert "start" not in [m["kind"] for m in messages(house)]
    # a phone that asks for the first time at night
    house = home(tmp_path / "b")
    house.at(19)
    washed(house)
    house.at(22, 5)
    assert handed(house) == []
    house.at(6, day=7)
    assert len(handed(house)) == 1


def test_away_for_a_moment_does_not_ring_again(tmp_path):
    house, sent = home(tmp_path), []
    washed(house)
    while len(sent) < 2:
        house.now += 5 * MINUTE
        sent += handed(house)
    house.actions.set_exception("away", until="21:00")
    assert house.actions.news("phone")["gone"]
    house.actions.set_exception("away")
    news = house.actions.news("phone")
    assert news["new"] == [] and len(news["changed"]) == 1


def test_a_dryer_does_not_end_a_washing_to_come(tmp_path):
    house = home(tmp_path)
    house.actions.announce("washer", source="page", then="dryer")
    house.report("set", "washer", start="12:00")
    house.report("running", "dryer", source="page")
    assert house.view_of("washer")["state"] == "set"


def test_the_next_load_empties_the_drum_for_good(tmp_path):
    house = home(tmp_path)
    washed(house)
    house.announce("washer")
    house.report("cancel", "washer")
    assert full(house) is None


def test_an_exception_tonight_does_not_move_a_time_now(tmp_path):
    house = home(tmp_path, WASHER)
    house.at(12)
    house.actions.set_exception("away", since="20:00", until="22:00")
    house.announce("washer", program="quick", ready_by="12:10")
    assert house.view_of("washer")["state"] == "missed"


def test_after_days_away_it_does_not_end_at_night(tmp_path):
    house = home(tmp_path, WASHER)
    house.actions.set_exception("away", until="2026-07-12")
    house.announce("washer", program="quick", ready_by="18:00")
    house.now = local(6, day=13)
    need = house.view_of("washer")
    assert need["state"] == "open"
    assert need["ready_by"] > local(7, day=13).isoformat()


def test_the_answer_says_that_the_time_is_taken(tmp_path):
    house = home(tmp_path, DISHWASHER)
    house.announce("dishwasher")
    house.cycle()
    body = {"source": "a", "take": True}
    said = web(house).post("/api/v1/devices/dishwasher/announce", json=body).json()
    assert said["state"] == "set"


def test_a_reminder_after_a_day_comes(tmp_path):
    house = home(tmp_path)
    first = washed(house)
    house.now += 23 * HOUR + 30 * MINUTE
    house.actions.remind(first, in_min=60)
    house.now += 61 * MINUTE
    assert full(house) and len(messages(house)) == 1


# -- found in the third look ---------------------------------------------------------------


def profile(house, name, **more):
    demand = {"id": name, "energy_target_wh": 500, "nominal_power_w": 2000}
    times = {"window_start": local(7), "deadline": local(7, 15), "expires_at": local(9)}
    demand |= times | {"course_w": [2000]} | more
    house.registry.upsert(make_demand(**demand), now=house.now)


def test_a_profile_is_sent_as_it_was_given(tmp_path):
    group = {"id": "cellar", "max_power_w": 2500, "members": ["a", "pump"]}
    house = home(tmp_path, quarter("a"), power_groups=[group])
    house.report("running", "a", source="page")
    profile(house, "pump", modulating=False)
    house.cycle()
    sent = house.driver.live[-1]["nominal_power_of_deferrable_loads"]
    assert [2000] in sent


@pytest.mark.parametrize("steps", [1, 2])
def test_what_the_reserve_does_not_get_comes_later(tmp_path, steps):
    group = {"id": "house", "max_power_w": 10000, "members": ["a", "car"]}
    machine = {"programs": [{"profile_w": [8000] * steps, "step_min": 15}]}
    house = home(
        tmp_path,
        quarter("a") | machine,
        power_groups=[group],
        solve_without_demands=True,
    )
    house.report("running", "a", source="page")
    wishes = {"min_w": 4100, "reserve_wh": 5000, "not_before": "12:00"}
    house.actions.plan_car("car", **CAR, **wishes)
    for minute in (0, 0, 15, 30):  # it is planned anew at once
        house.at(7, minute)
        assert house.cycle() == "ok"
        (car,) = house.actions.list_cars()
        assert car["goal"]["energy_wh"] in (20000, 17500)
        assert car["reaches_goal"] in ((None, True) if minute == 0 else (True,))
    given = 5000 - 2500 * steps  # in the reserve, before this moment
    assert car["plan"]["energy_wh"] == pytest.approx(20000 - given, abs=30)


def test_withdrawn_while_it_is_entered(tmp_path, monkeypatch):
    house = home(tmp_path, solve_without_demands=True)
    real, others = house.registry.upsert, []

    def upsert(demand, **how):
        saved = real(demand, **how)
        if demand.id == "car" and not others:
            withdraw = lambda: house.actions.withdraw("car", "household")  # noqa: E731
            others.append(threading.Thread(target=withdraw, daemon=True))
            others[0].start()
            others[0].join(0.3)
        return saved

    monkeypatch.setattr(house.registry, "upsert", upsert)
    with contextlib.suppress(Conflict):
        house.actions.plan_car("car", **CAR, reserve_wh=5000)
    others[0].join(5)
    assert house.registry.list_active(now=house.now) == []


def test_refused_where_another_demand_has_expired(tmp_path):
    house = home(tmp_path, max_demands=2)
    for name, hours in (("car", 0.25), ("pump", 4)):
        until = house.now + hours * HOUR
        times = {"deadline": until, "expires_at": until}
        demand = make_demand(id=name, source="other", **times)
        house.registry.upsert(demand, now=house.now)
    house.at(8, 16)
    with pytest.raises(Conflict):
        house.actions.plan_car("car", **CAR, reserve_wh=5000)
    active = house.registry.list_active(now=house.now)
    assert [d.id for d in active] == ["pump"]


def test_only_what_flexd_marked_is_a_reserve(tmp_path):
    house = home(tmp_path)
    own = {"source": "household", "type": "ev", "energy_target_wh": 2000}
    times = {"deadline_in_h": 2, "window_start_in_h": 1}
    power = {"nominal_power_w": 2000, "course_w": [2000]}
    house.actions.register_in(id="car-forced", **own, **times, **power)
    assert [c["id"] for c in house.actions.list_cars()] == ["car-forced"]
    house.actions.plan_car("car", **CAR)
    assert house.registry.get("car-forced")
    with pytest.raises(Invalid):
        house.actions.register_in(id="x", reserve_of="car", **own, **times, **power)


def test_a_refused_chain_leaves_the_drum_full(tmp_path):
    house = home(tmp_path)
    first = washed(house)
    for k in range(11):
        another(house, "dryer", load=f"{k}")
    house.at(9)
    with pytest.raises(Conflict):
        house.actions.announce("washer", source="page", then="dryer")
    assert full(house)["need"] == first and messages(house)


def test_an_answer_is_about_the_time_it_named(tmp_path):
    house = home(tmp_path, DISHWASHER | {"delay": "none"})
    house.announce("dishwasher")
    house.report("set", "dishwasher", start="07:15")
    house.at(7, 16)
    (said,) = messages(house)
    assert handed(house) == [said["id"]]
    house.report("set", "dishwasher", start="08:00")
    house.at(8, 1)
    assert len(handed(house)) == 1
    assert answer(house, said, "cancel").status_code == 409
    # and about the load
    house = home(tmp_path / "b", WASHER)
    house.actions.announce("washer", source="page", program="quick", take=True)
    house.at(7, 16)
    (said,) = messages(house)
    wishes = {"program": "cotton", "load": "B", "take": True}
    house.actions.announce("washer", source="page", **wishes)
    house.at(7, 32)
    assert messages(house) and answer(house, said, "cancel").status_code == 409


def test_a_refused_change_leaves_the_car_charging(tmp_path):
    house = home(tmp_path, solve_without_demands=True)
    house.actions.plan_car("car", **CAR, reserve_wh=5000)
    house.cycle()
    before = house.actions.setpoint("car", house.now)
    with pytest.raises(Refused):
        house.actions.plan_car("car", **CAR, reserve_wh=7000, known=False)
    assert house.actions.setpoint("car", house.now) == before
    assert before[0].setpoint_w > 9000


def test_two_reserves_share_a_limit(tmp_path):
    group = {"id": "house", "max_power_w": 10000, "members": ["one", "two"]}
    house = home(tmp_path, power_groups=[group], solve_without_demands=True)
    for name, opens in (("one", "12:00"), ("two", "16:00")):
        house.actions.plan_car(name, **CAR, reserve_wh=5000, not_before=opens)
    for _ in range(2):
        assert house.cycle() == "ok"
    assert [c["reaches_goal"] for c in house.actions.list_cars()] == [True, True]


def test_a_start_from_the_evening_does_not_ring_at_night(tmp_path):
    plain = quarter("a") | {"delay": "none"}
    house = home(tmp_path, plain, at_home=["06:00-22:00"])
    house.at(21)
    cheap_at(house, 3)
    house.actions.announce("a", source="page", take=True, ready_by="23:30")
    house.cycle()
    assert house.view_of("a")["state"] == "set"
    house.at(22, 5)
    assert handed(house) == []


def test_a_time_that_comes_late_is_not_taken(tmp_path):
    house = home(tmp_path, WASHER)
    house.actions.announce("washer", source="page", program="quick", take=True)
    house.at(7, 16)
    assert [m["kind"] for m in messages(house)] == ["no-time"]
    house.cycle()
    assert house.view_of("washer")["state"] == "open" and messages(house)


def test_urgent_is_somebody_at_the_machine(tmp_path):
    house = home(tmp_path, WASHER | {"delay": "start-in"})
    loaded(house, "washer", program="quick")
    house.at(8)
    house.actions.go_first("washer")
    house.cycle()
    assert house.view_of("washer")["state"] == "set" and messages(house) == []


# -- whose run was it: found in the week "like people" -------------------------------------


def somebody_washes(house, at, minutes=45):
    """Without a word, and the meter sees it: until ten minutes after the end."""
    for minute in range(-25, minutes + 11):
        house.now = at + minute * MINUTE
        watts = 1800.0 if 0 <= minute < 10 else 200.0 if 10 <= minute < minutes else 1.0
        house.actions.reading("washer", watts)
        house.actions.tick()


@pytest.mark.parametrize("waits", [0, 30])
def test_it_is_in_after_a_run_that_was_somebody_elses(tmp_path, waits):
    house = home(tmp_path)
    loaded(house, "washer", program="quick")
    mine, _ = house.actions.announce(
        "washer",
        source="page",
        another=True,
        load="mine",
        program="cotton",
        then="dryer",
    )
    house.report("running", "washer", source="page")
    house.at(8)
    house.report("done", "washer")
    house.actions.taken_out("washer")
    somebody_washes(house, local(9))
    house.now += waits * MINUTE  # the meter knows the end after 20 minutes
    house.actions.tick()
    assert house.actions.need(mine["id"])["state"] == ("done" if waits else "running")

    need = house.actions.loaded(mine["id"], source="page")
    assert (need["state"], need["load"]) == ("open", "mine")
    assert need["requirement"]["program"] == "cotton" and need["take"]
    house.cycle()
    need, dryer = house.actions.need(mine["id"]), house.view_of("dryer")
    assert need["state"] == "set" and need["ready_at"] > house.devices.rules.iso(
        house.now
    )
    assert dryer["after"] == mine["id"]
    assert dryer["start_at"] is None or dryer["start_at"] >= need["ready_at"]
    # the other run is kept, and it is out of the machine
    runs = [n for n in house.registry.program_needs(house.now) if n.actual_start]
    assert [n.state for n in runs] == ["done", "done"] and full(house) is None


def test_it_is_in_said_twice_is_one_load(tmp_path):
    house = home(tmp_path)
    loaded(house, "washer", program="quick")
    house.now += MINUTE
    mine = another(house, "washer", program="quick")
    house.report("running", "washer", source="page")
    house.at(8)
    house.report("done", "washer")
    house.actions.loaded(mine, source="page")
    house.report("running", mine, source="page")
    for minutes in (1, 60):
        house.now += minutes * MINUTE
        with pytest.raises(Conflict):
            house.actions.loaded(mine, source="page")


@pytest.mark.parametrize("said", [{}, {"ready_by": "22:00"}])
def test_the_dryer_is_not_too_late_before_there_is_washing(tmp_path, said):
    house = home(tmp_path)
    house.at(15)
    house.actions.announce("washer", source="page", program="eco", then="dryer")
    if said:  # unless somebody has said by when
        house.actions.announce("dryer", source="page", **said)
    house.at(20)  # nobody has started it, and the dryer could not be ready by 22:00
    dryer = house.view_of("dryer")
    assert dryer["state"] == ("missed" if said else "open")
    house.report("running", "washer", source="page")
    house.now = house.start("washer") + 211 * MINUTE  # 23:31
    house.report("done", "washer")
    house.cycle()
    dryer = house.view_of("dryer")
    assert dryer["state"] == ("missed" if said else "open")
    assert said or local(6, day=7).isoformat() <= dryer["start_at"]


def taken_for_mine(house, **wishes):
    """A load that waits for the washer, and its meter took somebody else's run for it."""
    loaded(house, "washer", program="quick")
    more = {"another": True, "load": "mine", "program": "cotton"} | wishes
    mine, _ = house.actions.announce("washer", source="page", **more)
    house.report("running", "washer", source="page")
    house.at(8)
    house.report("done", "washer")
    house.actions.taken_out("washer")
    somebody_washes(house, local(9))
    house.now += 30 * MINUTE
    house.actions.tick()
    assert house.actions.need(mine["id"])["state"] == "done"
    return mine["id"]


def stored(house):
    return house.registry.program_needs(house.now)


def test_not_while_the_machine_draws_power(tmp_path):
    house = home(tmp_path)
    mine = taken_for_mine(house)
    for minute in range(12):  # the next one, and it runs
        house.now += MINUTE
        house.actions.reading("washer", 1800.0)
        house.actions.tick()
    before = stored(house)
    with pytest.raises(Conflict, match="runs"):
        house.actions.loaded(mine, source="page")
    assert stored(house) == before


def test_all_of_it_or_nothing(tmp_path, monkeypatch):
    house = home(tmp_path, WASHER, DRYER, DISHWASHER, max_demands=2)
    mine = taken_for_mine(house)
    monkeypatch.setattr("flexd.registry.MAX_ENDED", 2)  # and it is the oldest of them
    before = stored(house)
    for name in ("dryer", "dishwasher"):
        house.announce(name)
    with pytest.raises(Conflict):
        house.actions.loaded(mine, source="page")
    assert len(stored(house)) == len(before) + 2
    house.report("cancel", "dryer")
    house.actions.loaded(mine, source="page")
    assert house.actions.need(mine)["state"] == "open"


def test_a_program_that_is_gone_since(tmp_path):
    house = home(tmp_path, WASHER, DRYER)
    mine = taken_for_mine(house)
    need = house.registry.program_needs(house.now)
    (need,) = [n for n in need if n.id == mine]
    house.registry.update_program_need(mine, house.now, announced_as="gone")
    before = stored(house)
    house.actions.loaded(mine, source="page")
    assert len(stored(house)) == len(before) + 1
    assert house.actions.need(mine)["state"] == "open"


def test_taking_that_press_back(tmp_path):
    house = home(tmp_path)
    loaded(house, "washer", program="quick")
    more = {"another": True, "load": "mine", "program": "cotton"}
    mine, _ = house.actions.announce("washer", source="page", **more)
    house.report("running", "washer", source="page")
    house.at(8)
    house.report("done", "washer")
    somebody_washes(house, local(9))
    with journal.pressing("mine"):
        house.actions.loaded(mine["id"], source="page")
    house.actions.undo("mine")
    # the machine rests, and its meter has said so
    assert house.actions.need(mine["id"])["state"] == "done"


def test_the_washing_of_somebody_else_goes_into_the_dryer(tmp_path):
    house = home(tmp_path)
    mine = taken_for_mine(house, then="dryer")
    house.actions.loaded(mine, source="page", moved_over=True)
    dryer = house.view_of("dryer")
    assert (dryer["state"], dryer["after"]) == ("open", mine)


def test_nobody_looked_for_a_long_time(tmp_path):
    house = home(tmp_path)
    loaded(house, "washer", program="quick")
    mine = house.actions.announce(
        "washer", source="page", another=True, program="cotton"
    )[0]["id"]
    house.report("running", "washer", source="page")
    house.at(8)
    house.report("done", "washer")
    house.actions.announce("dryer", source="page", after=mine)
    house.now = local(23, day=8)
    states = {n.id: n.state for n in stored(house)}
    assert states[mine] == "open" and house.view_of("dryer")["state"] == "open"


def test_a_meter_that_is_silent_for_some_minutes(tmp_path):
    house = home(tmp_path)
    mine = taken_for_mine(house)
    for _ in range(12):
        house.now += MINUTE
        house.actions.reading("washer", 1800.0)
        house.actions.tick()
    house.now += 6 * MINUTE  # nothing comes, and it is not over for that
    with pytest.raises(Conflict, match="runs"):
        house.actions.loaded(mine, source="page")


def test_taking_back_makes_no_circle(tmp_path):
    house = home(tmp_path, *(quarter(n) for n in "abc"))
    for name in "bc":
        house.announce(name, ready_by="10:00")
    house.actions.announce("a", source="page", after="b", ready_by="11:00")
    with journal.pressing("mine"):
        house.actions.announce("a", source="page", after="c")
    house.actions.announce("b", source="page", after="a")
    with pytest.raises(Conflict):
        house.actions.undo("mine")
    house.at(20)
    assert stored(house)


def test_a_file_with_a_circle_is_read(tmp_path):
    house = home(tmp_path, *(quarter(n) for n in "ab"))
    for name in "ab":
        house.announce(name)
    a, b = (house.view_of(n)["id"] for n in "ab")
    house.registry.update_program_need(a, house.now, after=b, said=[])
    house.registry.update_program_need(b, house.now, after=a, said=[])
    house.now += 48 * HOUR
    assert stored(house) is not None
