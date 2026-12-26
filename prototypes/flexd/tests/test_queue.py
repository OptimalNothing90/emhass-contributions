"""Washing gets done: several loads per machine, somebody who takes it out, and waiting
only where it is worth it (docs/roadmap/W1-washing-gets-done.md)."""

import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client

from flexd.errors import Conflict, Invalid, Refused
from flexd.localtime import absences, earliest_start, latest_start
from flexd.transports.mcp_server import create_mcp
from tests.house import STEP, TZ, House
from tests.test_joint import HOUR, local
from tests.test_mcp import Agent
from tests.test_metering import play

WASHER, DRYER, DISHWASHER = (
    {"type": kind, "id": name}
    for kind, name in (
        ("washing-machine", "washer"),
        ("dryer", "dryer"),
        ("dishwasher", "dishwasher"),
    )
)
MINUTE = timedelta(minutes=1)


def home(path, *devices, **config):
    config = {"worth_waiting": 0.10} | config
    return House(path, [*devices] or [WASHER, DRYER], **config)


def another(house, device, **wishes):
    need, new = house.actions.announce(device, source="page", another=True, **wishes)
    assert new
    return need["id"]


def queue(house, device):
    (found,) = [d for d in house.actions.list_devices() if d["id"] == device]
    return [n["id"] for n in found["queue"]]


# -- one more load -----------------------------------------------------------------------------


def test_one_more_load_waits_for_the_machine(tmp_path):
    house = home(tmp_path)
    first = another(house, "washer", program="cotton")
    house.cycle()
    second = another(house, "washer", program="quick", load="sports kit")
    assert house.view_of("washer")["id"] == first
    (waiting,) = house.actions.list_devices()[0]["queue"]
    assert (waiting["id"], waiting["state"], waiting["phase"]) == (
        second,
        "queued",
        "queued",
    )
    assert waiting["load"] == "sports kit"
    # an estimate: after the one in the machine, and a quarter of an hour to change them
    house.cycle()
    assert house.start("washer") == house.now
    waiting = house.actions.need(second)
    assert waiting["expected_start"] == local(9, 45).isoformat()
    # no client may take it for a start
    assert waiting["start_at"] is None and waiting["reason"]
    house.report("running", "washer", source="page")
    house.now += 2 * HOUR
    house.report("done", "washer")
    need = house.view_of("washer")
    assert (need["id"], need["state"]) == (second, "open")
    assert queue(house, "washer") == []


def test_a_double_press_is_one_load(tmp_path):
    house = home(tmp_path)
    another(house, "washer")
    house.now += MINUTE
    second = another(house, "washer")
    house.now += MINUTE / 20
    need, new = house.actions.announce("washer", source="page", another=True)
    assert (need["id"], new, need["announced"]) == (second, False, "unchanged")
    house.now += 5 * MINUTE
    another(house, "washer")
    assert len(queue(house, "washer")) == 2


def test_the_machine_does_not_wait_when_somebody_waits_for_it(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="cotton")
    house.cycle()
    assert house.start("washer") > house.now + HOUR  # when the sun shines
    second = another(house, "washer")
    house.cycle()
    assert house.start("washer") == house.now
    house.report("cancel", second)
    house.cycle()
    assert not house.registry.program_needs(house.now)[0].is_awaited


def test_a_timer_that_keeps_the_next_load_waiting(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="cotton")
    house.report("set", "washer", start="11:00")
    assert not house.view_of("washer")["better_now"]
    another(house, "washer")
    assert house.view_of("washer")["better_now"]
    house.report("running", "washer", source="page")
    assert not house.view_of("washer")["better_now"]


def test_an_urgent_load_goes_first(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer")
    house.report("running", "washer", source="page")
    a, b, c = (another(house, "washer", load=name) for name in "abc")
    assert queue(house, "washer") == [a, b, c]
    house.actions.go_first(c)
    assert queue(house, "washer") == [c, a, b]
    assert house.view_of("washer")["state"] == "running"


def test_an_urgent_load_goes_before_one_that_only_waits(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="eco")
    first = house.view_of("washer")["id"]
    second = another(house, "washer", program="quick")
    house.actions.go_first(second)
    assert house.view_of("washer")["id"] == second
    assert queue(house, "washer") == [first]
    house.report("set", "washer", start="now")
    with pytest.raises(Conflict):
        house.actions.go_first("washer")


def test_somebody_starts_another_load_than_planned(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer")
    first = house.view_of("washer")["id"]
    second = another(house, "washer", program="quick")
    house.report("running", second, source="page")
    need = house.view_of("washer")
    assert (need["id"], need["state"], need["program"]) == (second, "running", "quick")
    assert queue(house, "washer") == [first]
    house.now += 20 * MINUTE  # and the next one, without a word that the first is done
    house.report("running", first, source="page")
    assert house.view_of("washer")["id"] == first
    assert house.actions.need(second)["state"] == "done"


def test_the_queue_goes_on_when_nobody_says_done(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="quick")
    house.report("running", "washer", source="page")
    second = another(house, "washer", program="quick")
    house.now += HOUR
    house.cycle()
    need = house.view_of("washer")
    assert (need["id"], need["state"]) == (second, "open")
    assert datetime.fromisoformat(need["start_at"]) == house.now
    house.restart()
    assert house.view_of("washer")["id"] == second


def test_a_load_that_nobody_started_is_still_in_the_machine(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="quick", ready_by="09:00")
    another(house, "washer")
    house.now += 3 * HOUR
    assert house.view_of("washer")["state"] == "missed"
    assert len(queue(house, "washer")) == 1
    house.report("cancel", "washer")  # it was taken out again
    assert house.view_of("washer")["state"] == "open"


def test_a_load_whose_turn_comes_late_is_washed_all_the_same(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="eco")
    house.report("running", "washer", source="page")
    second = another(house, "washer", program="cotton", ready_by="11:00")
    house.now += 4 * HOUR
    house.cycle()
    need = house.view_of("washer")
    assert (need["id"], need["state"]) == (second, "open")
    assert datetime.fromisoformat(need["start_at"]) == house.now


def test_times_come_from_the_hour_of_its_turn(tmp_path):
    house = home(tmp_path, WASHER)
    house.at(13)
    house.announce("washer", program="cotton")
    house.report("running", "washer", source="page")
    another(house, "washer", program="quick")
    house.at(15, 45)
    # announced at 13:00 that would be 18:00
    assert house.view_of("washer")["ready_by"] == local(6, 30, day=7).isoformat()


def test_the_dryer_for_a_load_that_is_not_washed_yet(tmp_path):
    house = home(tmp_path)
    house.announce("washer", program="quick")
    house.report("running", "washer", source="page")
    second = another(house, "washer", program="quick")
    dryer = another(house, "dryer", after="washer")  # the last one is meant
    need = house.actions.need(dryer)
    assert (need["state"], need["after"]) == ("queued", second)
    assert need["expected_start"] == local(9).isoformat()
    # announced once more
    again, new = house.actions.announce("dryer", source="page", after="washer")
    assert (again["id"], again["after"], new) == (dryer, second, False)
    house.now += 50 * MINUTE
    house.cycle()
    assert house.view_of("dryer")["state"] == "open"
    washed = house.start("washer") + 45 * MINUTE
    assert house.start("dryer") - washed <= HOUR


def test_the_queue_has_an_end(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer")
    for _ in range(10):
        another(house, "washer")
        house.now += 2 * MINUTE
    with pytest.raises(Conflict, match="10"):
        another(house, "washer")


def test_a_machine_with_a_queue_cannot_be_removed(tmp_path):
    house = home(tmp_path, WASHER)
    house.actions.save_device("tumbler", {"type": "dryer"})
    another(house, "washer")
    another(house, "washer", load="towels")
    another(house, "tumbler", after="washer")
    with pytest.raises(Conflict):
        house.actions.remove_device("tumbler")


# -- somebody has to take it out ------------------------------------------------------------------


def test_who_is_away_when():
    day = datetime(2026, 7, 6, tzinfo=TZ)  # a Monday
    found = absences(
        ["mon-fri 06:30-08:00", "16:00-22:00", "sat,sun 08:00-16:00"],
        TZ,
        day + 5 * HOUR,
        day + 30 * HOUR,
    )
    assert found == [
        # from its real begin to its real end, whoever asks when
        (local(22, day=5), local(6, 30)),
        (local(8), local(16)),
        (local(22), local(6, 30, day=7)),
    ]


@pytest.mark.parametrize("value", ["mon 25:00-26:00", "someday 06:00-08:00", "06:00"])
def test_nonsense_about_who_is_there(tmp_path, value):
    with pytest.raises(ValueError, match="at_home"):
        home(tmp_path, at_home=[value])


def test_an_end_that_somebody_sees():
    away = [(local(8), local(15))]
    hours = 3 * HOUR
    assert latest_start(local(14), hours, [], away) == local(5)
    assert latest_start(local(15), hours, [], away) == local(12)
    assert earliest_start(local(6), hours, [], away) == local(12)
    # and a quiet window in the way
    quiet = [(local(12), local(13))]
    assert earliest_start(local(6), hours, quiet, away) == local(13)
    assert latest_start(local(15), hours, quiet, away) == local(5)


def test_washing_ends_when_somebody_can_take_it_out(tmp_path):
    house = home(tmp_path, WASHER, worth_waiting=0)
    house.at(20)
    house.announce("washer", program="cotton")  # until 22:30, and ready by 06:30
    house.cycle()
    ends = house.start("washer") + timedelta(minutes=150)
    assert local(5, 15, day=7) <= ends <= local(6, 30, day=7)


def test_the_dishwasher_may_use_the_night(tmp_path):
    house = home(tmp_path, DISHWASHER, worth_waiting=0)
    house.at(20)
    house.announce("dishwasher")
    house.cycle()
    assert house.view_of("dishwasher")["state"] == "open"
    assert house.registry.program_needs(house.now)[0].unattended == []


def test_who_wants_it_late_gets_it_late(tmp_path):
    house = home(tmp_path, WASHER)
    house.at(20)
    house.announce("washer", program="cotton", ready_by="23:00")
    house.cycle()
    assert local(20) <= house.start("washer") <= local(20, 30)


AT_WORK = ["mon-fri 06:00-08:00", "mon-fri 16:00-22:00", "sat,sun 08:00-22:00"]


def test_nobody_is_at_home_at_noon(tmp_path):
    house = home(tmp_path, at_home=AT_WORK, worth_waiting=0)
    house.announce("washer", program="cotton")
    house.cycle()
    ends = house.start("washer") + timedelta(minutes=150)
    assert local(15) <= ends <= local(18)
    house.announce("dryer")
    house.cycle()
    assert house.start("dryer") >= local(16)


def test_short_absences_leave_holes_that_emhass_does_not_know(tmp_path):
    """Its mask knows where a machine may run, and not where it may end."""
    gone = ["06:00-10:00", "12:00-13:00", "15:00-22:00"]
    house = home(tmp_path, WASHER, at_home=gone, worth_waiting=0)
    prices = [0.40] * 96
    prices[10:20] = [0.05] * 10  # 09:30 to 12:00: it would end in the middle of nowhere
    house.extra = {"load_cost_forecast": prices, "pv_power_forecast": [0.0] * 96}
    house.announce("washer", program="cotton")
    house.cycle()
    ends = house.start("washer") + timedelta(minutes=150)
    hours = ends.hour + ends.minute / 60
    assert any(a <= hours <= b for a, b in ((9, 10), (11, 13), (14, 22))), ends


def test_a_machine_nobody_has_to_empty(tmp_path):
    house = home(tmp_path, WASHER | {"attended": "no"}, worth_waiting=0)
    house.at(20)
    house.announce("washer", program="cotton")
    assert house.registry.program_needs(house.now)[0].unattended == []


# -- waiting has to be worth it --------------------------------------------------------------------


def flat_but(cheap, by, house):
    """0.30, and `by` less from four hours on, without sun."""
    prices = [0.30] * 16 + [0.30 - by] * 80
    house.extra = {"load_cost_forecast": prices, "pv_power_forecast": [0.0] * 96}


@pytest.mark.parametrize("cheaper, waits", [(0.05, False), (0.20, True)])
def test_waiting_has_to_save_something(tmp_path, cheaper, waits):
    house = home(tmp_path, DISHWASHER, worth_waiting=0.10)
    flat_but(None, cheaper, house)
    house.announce("dishwasher", program="eco")  # 0.95 kWh: 0.05 or 0.19
    house.cycle()
    need = house.view_of("dishwasher")
    if waits:
        assert house.start("dishwasher") > house.now
        assert need["waiting_saves"] == pytest.approx(0.19, abs=0.01)
    else:
        assert house.start("dishwasher") == house.now
        assert need["waiting_saves"] is None


def test_a_time_that_was_shown_stays(tmp_path):
    """Also when waiting has become a little less worth it."""
    house = home(tmp_path, DISHWASHER, worth_waiting=0.10)
    flat_but(None, 0.12, house)
    house.announce("dishwasher", program="eco")
    house.cycle()
    shown = house.start("dishwasher")
    assert shown > house.now
    house.now += STEP
    prices = [0.30] * 15 + [0.21] * 81
    house.extra |= {"load_cost_forecast": prices}
    house.cycle()
    assert house.start("dishwasher") == shown


def test_what_is_washed_is_dried_at_once(tmp_path):
    house = home(tmp_path)
    house.announce("washer", program="quick")
    house.announce("dryer", program="quick", after="washer")
    house.cycle()
    washed = house.start("washer") + 45 * MINUTE
    assert timedelta(0) <= house.start("dryer") - washed <= HOUR


def test_two_that_cannot_run_together(tmp_path):
    groups = [{"id": "cellar", "one_at_a_time": True, "members": ["washer", "dryer"]}]
    house = home(tmp_path, power_groups=groups)
    for name in ("washer", "dryer"):
        house.announce(name, program="quick")
        another(house, name)
    house.cycle()
    starts = sorted((house.start("washer"), house.start("dryer")))
    assert starts[0] == house.now and starts[1] <= house.now + 75 * MINUTE


# -- the doors --------------------------------------------------------------------------------------


def test_over_rest_and_the_simple_api(tmp_path):
    house = home(tmp_path, WASHER)
    client = TestClient(house.flexd.web_app(), base_url="http://flexd.lan")
    announce = "/api/v1/devices/washer/announce"
    client.post(announce, json={"source": "tablet"})
    body = {"source": "tablet", "another": True, "load": "towels"}
    second = client.post(announce, json=body)
    assert second.status_code == 201 and second.json()["state"] == "queued"
    simple = "/simple/devices/washer/announce?source=wall&another=true&load=kit"
    assert client.post(simple).status_code in (200, 201)
    (washer,) = client.get("/api/v1/devices").json()
    kit = washer["queue"][1]
    assert kit["load"] == "kit"
    assert client.post(f"/api/v1/needs/{kit['id']}/first").json()["state"] == "open"
    listed = [n["state"] for n in client.get("/api/v1/needs").json()]
    assert sorted(listed) == ["open", "queued", "queued"]


async def test_an_agent_plans_a_washing_day(tmp_path):
    """Three loads today, the sports kit first."""
    house = home(tmp_path)
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        await ask("announce", device="washer", another=True, load="towels")
        await ask("announce", device="washer", another=True, load="sheets")
        kit = await ask("announce", device="washer", another=True, load="sports kit")
        await ask("go_first", need=kit["need"])
        (washer, _) = (await ask("overview"))["devices"]
    assert washer["need"]["load"] == "sports kit"
    assert [n["load"] for n in washer["queue"]] == ["towels", "sheets"]


def test_a_load_has_a_short_name(tmp_path):
    house = home(tmp_path, WASHER)
    with pytest.raises(Invalid):
        house.actions.announce("washer", source="page", load="x" * 61)


def test_washing_that_can_be_done_today_is_not_left_for_the_night(tmp_path):
    house = home(tmp_path, WASHER)
    house.at(17)
    prices = [0.40] * 28 + [0.05] * 68  # cheap from midnight on
    house.extra = {"load_cost_forecast": prices, "pv_power_forecast": [0.0] * 96}
    house.announce("washer", program="cotton")
    house.cycle()
    assert house.start("washer") <= local(19, 30)


def test_a_load_whose_turn_came_at_night_is_not_missed_in_the_morning(tmp_path):
    house = home(tmp_path, WASHER)
    house.at(20)
    house.announce("washer", program="quick")
    house.report("running", "washer", source="page")
    second = another(house, "washer", program="cotton")
    for hour in (21, 23):
        house.at(hour)
        house.cycle()
    house.at(8, day=7)  # nobody was there to load it
    house.cycle()
    need = house.view_of("washer")
    assert (need["id"], need["state"]) == (second, "open")
    assert datetime.fromisoformat(need["start_at"]) < local(15, 30, day=7)


def test_a_time_for_a_load_that_waits_means_that_it_is_in_the_machine(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer")
    first = house.view_of("washer")["id"]
    second = another(house, "washer", program="quick")
    house.report("set", second, start="11:00")
    need = house.view_of("washer")
    assert (need["id"], need["state"]) == (second, "set")
    assert queue(house, "washer") == [first]


def test_a_load_added_beside_a_machine_that_rests_does_not_jump_the_queue(tmp_path):
    """Its meter has seen the end, and nobody has said so."""
    house = home(tmp_path, WASHER)
    ran = [(20, 2000), (30, 130), (10, 400)]
    house.announce("washer", program="cotton")
    begin = house.now
    play(house, "washer", ran, begin, until=begin + 30 * MINUTE)
    house.now = begin + 30 * MINUTE
    second = another(house, "washer", load="towels")
    play(house, "washer", [*ran, (8, 1)], begin + 31 * MINUTE)
    third = another(house, "washer", load="sheets")
    waiting = queue(house, "washer")
    assert waiting.index(third) == len(waiting) - 1
    assert house.view_of("washer")["id"] != third
    assert second in (house.view_of("washer")["id"], waiting[0])


def test_reading_changes_nothing(tmp_path):
    """Neither the turn of a load nor its times depend on who looks when."""
    house = home(tmp_path, WASHER, at_home=["sat,sun 08:00-22:00"])
    house.announce("washer", program="quick")
    house.report("running", "washer", source="page")
    another(house, "washer", program="cotton")
    house.now += HOUR
    before = house.registry.snapshot(house.now)
    house.now += 7 * MINUTE
    after = house.registry.snapshot(house.now)
    assert after.generation == before.generation
    assert after.live == before.live


def test_a_machine_that_is_awaited_does_not_keep_its_late_time(tmp_path):
    """Also when others keep theirs."""
    house = home(tmp_path, WASHER, DISHWASHER, DRYER, worth_waiting=0)
    house.announce("washer", "dishwasher", "dryer")
    house.cycle()
    shown = {n: house.start(n) for n in ("washer", "dishwasher", "dryer")}
    assert shown["washer"] > house.now
    another(house, "washer")
    house.cycle()
    assert house.start("washer") == house.now
    assert house.start("dishwasher") == shown["dishwasher"]


def test_a_dryer_in_the_queue_says_what_it_waits_for(tmp_path):
    house = home(tmp_path)
    house.announce("washer")
    second = another(house, "washer")
    dryer = another(house, "dryer", after=second)
    assert house.actions.need(dryer)["waits_for"] == "washer"


# -- found in the review --------------------------------------------------------------------------


def live(house, device):
    needs = house.registry.program_needs(house.now)
    return [n.id for n in needs if n.device == device and n.is_live]


def test_a_late_done_is_about_the_load_that_ran(tmp_path):
    house = home(tmp_path, WASHER)
    house.announce("washer", program="quick")
    first = house.view_of("washer")["id"]
    house.report("running", "washer", source="page")
    second = another(house, "washer")
    house.now += 46 * MINUTE  # its time is up, and the next one has its turn
    assert house.view_of("washer")["id"] == second
    house.report("done", "washer")
    assert house.actions.need(first)["state"] == "done"
    assert house.actions.need(second)["state"] == "open"
    house.report("done", "washer")  # said again
    assert house.actions.need(second)["state"] == "open"


def test_a_dryer_set_before_its_washing_is_the_only_one(tmp_path):
    house = home(tmp_path)
    house.announce("washer")
    second = another(house, "washer")
    house.announce("dryer")
    waits = another(house, "dryer", after=second)
    house.report("set", waits, start="now")
    assert live(house, "dryer") == [waits]
    house.restart()
    assert live(house, "dryer") == [waits]


@pytest.mark.parametrize("wrong", [{"start": "bad"}, {"start": "now", "program": "x"}])
def test_a_refused_time_changes_nothing(tmp_path, wrong):
    house = home(tmp_path, WASHER)
    house.announce("washer")
    house.report("running", "washer", source="page")
    another(house, "washer", load="b")
    c = another(house, "washer", load="c")
    before = house.registry.program_needs(house.now)
    with pytest.raises(Refused):
        house.report("set", c, **wrong)
    with pytest.raises(Refused):
        house.report("running", c, source="page", program="x")
    assert house.registry.program_needs(house.now) == before


@pytest.mark.parametrize("linked_later", [True, False])
def test_the_dryer_goes_back_with_its_washing(tmp_path, linked_later):
    house = home(tmp_path)
    a = another(house, "washer", load="a")
    b = another(house, "washer", load="b")
    if linked_later:
        house.announce("dryer")
        house.announce("dryer", after=b)
        washing = b
    else:
        house.announce("dryer", after=a)
        house.actions.go_first(b)
        washing = a
    house.cycle()
    dryer = house.view_of("dryer")
    assert (dryer["state"], dryer["after"]) == ("queued", washing)
    washed = house.actions.need(washing)["expected_start"]
    assert washed < dryer["expected_start"] and dryer["start_at"] is None


def test_a_dryer_nobody_loads_gets_new_times(tmp_path):
    house = home(tmp_path)
    house.announce("washer", program="quick")
    first = house.view_of("washer")["id"]
    second = another(house, "washer", program="quick")
    dryer = another(house, "dryer", after=second, program="quick", ready_by="16:00")
    house.report("cancel", first)
    house.report("running", "washer", source="page")
    house.at(8)
    house.report("done", "washer")
    for day in (7, 8):
        house.at(8, day=day)
        house.cycle()
        need = house.actions.need(dryer)
        assert need["state"] == "open"
        assert datetime.fromisoformat(need["start_at"]) >= house.now


def test_what_was_never_washed_is_never_dried(tmp_path):
    house = home(tmp_path)
    house.announce("washer")
    second = another(house, "washer")
    dryer = another(house, "dryer", after=second)
    house.report("cancel", second)
    house.at(7, 30, day=14)
    house.cycle()
    need = house.actions.need(dryer)
    assert need["state"] == "queued" and need["expected_start"] is None
    assert "cancelled" in need["reason"]


def test_a_machine_whose_load_was_missed_keeps_its_queue(tmp_path):
    house = home(tmp_path, WASHER)
    house.actions.save_device("tumbler", {"type": "dryer"})
    house.announce("tumbler", program="quick", ready_by="09:00")
    another(house, "tumbler")
    house.at(10)
    with pytest.raises(Conflict):
        house.actions.remove_device("tumbler")


def test_two_programs_in_a_row_are_two_loads(tmp_path):
    house = home(tmp_path, WASHER)
    another(house, "washer", program="cotton")
    another(house, "washer", program="quick")
    assert len(queue(house, "washer")) == 1


def test_nobody_is_there_until_monday(tmp_path):
    house = home(tmp_path, WASHER, at_home=["mon-fri 16:00-22:00"])
    house.at(10, day=11)  # a Saturday
    house.announce("washer", program="cotton")
    house.cycle()
    need = house.view_of("washer")
    # no time by the rule of the house fits, so the next moment that somebody is there counts
    assert datetime.fromisoformat(need["ready_by"]) >= local(16, day=13)


def test_a_presence_that_the_clock_change_skips():
    day = datetime(2026, 3, 28, tzinfo=TZ)
    found = absences(["sun 02:10-02:40", "mon 10:00-11:00"], TZ, day, day + 48 * HOUR)
    assert all(a < b for a, b in found)
    assert all(b <= c for (_, b), (c, _) in zip(found, found[1:]))
    first = datetime(2026, 3, 29, 1, tzinfo=TZ)
    assert any(a < first and first + 5 * HOUR < b for a, b in found)


def test_what_waiting_saves_follows_the_prices(tmp_path):
    house = home(tmp_path, WASHER, worth_waiting=0.05)
    flat = {"pv_power_forecast": [0.0] * 96}
    house.extra = flat | {"load_cost_forecast": [0.30] * 16 + [0.10] * 80}
    house.announce("washer", program="cotton")
    house.cycle()
    assert house.view_of("washer")["waiting_saves"] > 0.2
    house.extra = flat | {"load_cost_forecast": [0.30] * 16 + [0.299] * 80}
    house.cycle()
    assert (house.view_of("washer")["waiting_saves"] or 0) < 0.01


def test_a_turn_waits_for_room(tmp_path):
    house = home(tmp_path, max_demands=1)
    house.announce("washer")
    second = another(house, "washer")
    dryer = another(house, "dryer", after=second)
    house.report("cancel", "washer")
    assert house.actions.need(second)["state"] == "open"
    assert house.actions.need(dryer)["state"] == "queued"


def test_a_registry_of_the_version_before_can_read_the_devices(tmp_path):
    """What nobody has set is not written."""
    house = home(tmp_path, WASHER)
    house.actions.save_device("tumbler", {"type": "dryer"})
    (saved,) = json.loads((tmp_path / "devices.json").read_text("utf-8"))
    assert not {"attended", "delay", "delay_step_min"} & saved.keys()
    house.actions.save_device("tumbler", {"attended": "no"}, keep=True)
    house.restart()
    (tumbler,) = [d for d in house.actions.list_devices() if d["id"] == "tumbler"]
    assert tumbler["definition"]["attended"] == "no"


# -- and once more ----------------------------------------------------------------------------------


def test_nobody_waits_for_himself_in_a_circle(tmp_path):
    house = home(tmp_path, WASHER, DRYER, DISHWASHER)
    house.announce("washer")
    second = another(house, "washer")
    dryer = another(house, "dryer", after=second)
    another(house, "dishwasher", after=dryer)
    with pytest.raises(Invalid, match="itself"):
        house.announce("dryer", after="dishwasher")
    with pytest.raises(Invalid, match="itself"):
        house.announce("washer", after="washer")


def two_loads(path):
    """The first one ended by the clock, the second one has its turn."""
    house = home(path, WASHER)
    house.announce("washer", program="quick")
    first = house.view_of("washer")["id"]
    house.report("running", "washer", source="page")
    second = another(house, "washer", program="quick")
    house.now += 46 * MINUTE
    assert house.view_of("washer")["id"] == second
    return house, first, second


def test_a_late_done_leaves_a_timer_alone(tmp_path):
    house, first, second = two_loads(tmp_path)
    house.report("set", "washer", start="10:00")
    for _ in range(2):
        house.report("done", "washer")
        assert house.actions.need(first)["state"] == "done"
        assert house.actions.need(second)["state"] == "set"


@pytest.mark.parametrize("target", ["washer", "first"])
def test_it_still_runs_after_its_time(tmp_path, target):
    house, first, second = two_loads(tmp_path)
    house.report("running", first if target == "first" else target, source="home")
    assert house.actions.need(first)["state"] == "running"
    assert house.actions.need(second)["state"] == "queued"
    house.restart()
    assert live(house, "washer") == [first]


@pytest.mark.parametrize("since", ["2026-07-06T04:00:00", "2026-06-25T10:00:00"])
def test_a_start_long_ago_is_not_this_load(tmp_path, since):
    house = home(tmp_path, WASHER)
    house.announce("washer")
    house.report("running", "washer", source="page")
    second = another(house, "washer", program="quick")
    before = house.registry.program_needs(house.now)
    with pytest.raises(Invalid, match="earlier run|too long ago"):
        house.actions.running(second, source="page", started_at=f"{since}+02:00")
    assert house.registry.program_needs(house.now) == before


def test_a_dryer_without_washing_lets_the_others_go_first(tmp_path):
    house = home(tmp_path)
    house.announce("washer")
    first = house.view_of("washer")["id"]
    second = another(house, "washer")
    dryer = another(house, "dryer", after=second)
    house.report("cancel", first)
    assert house.actions.need(dryer)["state"] == "open"
    house.report("cancel", second)
    other = another(house, "dryer", load="towels")
    assert house.view_of("dryer")["id"] == other
    house.cycle()
    assert house.start("dryer") == house.now
    # announced again, it waits for nobody any more
    house.report("cancel", other)
    house.announce("dryer")
    house.cycle()
    assert house.start("dryer")


def test_another_program_keeps_somebody_at_home(tmp_path):
    there = ["07:00-08:00", "19:00-22:00"]
    house = home(tmp_path, WASHER, at_home=there, worth_waiting=0)
    house.announce("washer", program="quick")
    house.announce("washer", program="cotton")
    house.cycle()
    ends = house.start("washer") + 150 * MINUTE
    assert local(18, 15) <= ends <= local(22)


def test_a_long_chain_goes_back_as_a_whole(tmp_path):
    kinds = ["washing-machine", "dryer", "dishwasher", "dishwasher"]
    names = ["washer", "dryer", "e", "f"]
    machines = [{"type": k, "id": n} for k, n in zip(kinds, names, strict=True)]
    house = home(tmp_path, *machines, at_home=["00:00-00:00"])
    for name in reversed(names):
        house.announce(name, ready_by="2026-07-08T06:00:00+02:00")
    for first, then in zip(names, names[1:]):
        house.announce(then, after=first)
    house.actions.go_first(another(house, "washer", load="kit"))
    states = [house.view_of(n)["state"] for n in names]
    assert states == ["open", "queued", "queued", "queued"]


def test_the_week_after_the_clock_change(tmp_path):
    only = ["sun 02:10-02:40"]
    for day in range(1, 5):
        now = datetime(2026, 4, day, 10, tzinfo=TZ)
        (a, b), *_ = absences(only, TZ, now, now + 24 * HOUR)
        assert a < now < b == datetime(2026, 4, 5, 2, 10, tzinfo=TZ)


def test_a_timer_needs_room_too(tmp_path):
    house = home(tmp_path, max_demands=1)
    house.announce("washer")
    second = another(house, "washer")
    dryer = another(house, "dryer", after=second)
    with pytest.raises(Conflict, match="max_demands"):
        house.report("set", dryer, start="09:00")
    house.report("running", dryer, source="page")  # a machine that runs, runs


def test_a_machine_with_a_queue_is_not_only_watched(tmp_path):
    house = home(tmp_path, WASHER)
    house.actions.save_device("tumbler", {"type": "dryer"})
    house.announce("tumbler", program="quick", ready_by="09:00")
    another(house, "tumbler")
    house.at(10)
    with pytest.raises(Conflict):
        house.actions.save_device("tumbler", {"watch_only": True}, keep=True)


def test_a_double_press_when_the_deadline_was_moved(tmp_path):
    house = home(tmp_path, WASHER, at_home=["mon-fri 16:00-22:00"])
    house.at(10, day=11)
    another(house, "washer", program="cotton")
    _, new = house.actions.announce(
        "washer", source="page", another=True, program="cotton"
    )
    assert not new


def test_a_dryer_that_takes_longer_keeps_its_place(tmp_path):
    """Also when the washing of the next load was called off."""
    house = home(tmp_path)
    house.announce("washer")
    washing = house.view_of("washer")["id"]
    house.announce("dryer", program="quick")
    first = house.view_of("dryer")["id"]
    house.report("running", "dryer", source="home")
    second = another(house, "dryer", after=washing)
    house.now += 61 * MINUTE
    house.report("cancel", "washer")
    house.report("running", "dryer", source="home")
    assert live(house, "dryer") == [first]
    house.report("done", "dryer")
    assert house.actions.need(first)["state"] == "done"
    assert house.actions.need(second)["state"] != "done"


def test_washing_that_was_missed_does_not_hold_up_the_dryer(tmp_path):
    house = home(tmp_path)
    house.announce("washer", program="quick", ready_by="09:00")
    washing = house.view_of("washer")["id"]
    house.announce("dryer")
    another(house, "dryer", after=washing)
    house.report("cancel", "dryer")
    towels = another(house, "dryer", load="towels")
    house.at(10)
    assert house.view_of("dryer")["id"] == towels


@pytest.mark.parametrize("waits", [True, False])
def test_a_start_that_nobody_remembers_is_refused(tmp_path, waits):
    house = home(tmp_path, WASHER)
    house.announce("washer")
    target = another(house, "washer", program="quick") if waits else "washer"
    house.report("cancel", "washer")
    house.at(8, day=15)
    before = house.registry.program_needs(house.now)
    with pytest.raises(Invalid, match="too long ago"):
        house.actions.running(
            target, source="page", started_at="2026-07-06T08:00:00+02:00"
        )
    assert house.registry.program_needs(house.now) == before


def test_without_a_queue_another_program_moves_no_deadline(tmp_path):
    house = home(tmp_path, DRYER)
    house.at(16)
    house.announce("dryer", program="quick")
    house.at(20)
    house.announce("dryer", program="cupboard")
    assert house.view_of("dryer")["ready_by"] == local(22).isoformat()
