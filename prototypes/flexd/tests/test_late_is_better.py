"""B3: late is better than tomorrow, and the weekend sleeps longer."""

import time
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from flexd.config import DeviceDefinition, FlexdConfig
from tests.house import TZ, House
from tests.test_fewer_presses import cheap_at

FULL_DAY = "00:00-00:00"
BY_SIX = {"if_started_between": FULL_DAY, "finish_by": "06:00"}
WEEKEND = {"if_started_between": FULL_DAY, "finish_by": "sat-sun 07:00"}
MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)


def program(name, minutes):
    return {"id": name, "energy_wh": 900, "duration_min": minutes}


DISHWASHER = {
    "id": "dishwasher",
    "programs": [program("eco", 300), program("auto", 150), program("quick", 60)],
}


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=TZ)


def home(tmp_path, when, *machines, **config):
    config = {"deadline_rules": [BY_SIX, WEEKEND]} | config
    return House(tmp_path, [*machines] or [DISHWASHER], now=at(when), **config)


def seen(house, name="dishwasher"):
    """(program, start, ready, ready by, late), as a person reads it."""
    need = house.view_of(name)
    clock = lambda k: need[k] and f"{datetime.fromisoformat(need[k]):%a %H:%M}"  # noqa: E731
    times = [clock(k) for k in ("start_at", "ready_at", "ready_by")]
    return need["program"], *times, need["misses_ready_by"]


def pressed(tmp_path, when, **wishes):
    house = home(tmp_path, when)
    house.announce("dishwasher", **wishes)
    house.cycle()
    return house


# 2026-07-09 is a Thursday
@pytest.mark.parametrize(
    "when, name, start, ready, by",
    [
        # the usual one still fits
        ("2026-07-09T22:00", "eco", None, None, "Fri 06:00"),
        # it does not, the shorter one does
        ("2026-07-10T01:30", "auto", None, None, "Fri 06:00"),
        # nothing does: at once, with what is ready first
        ("2026-07-10T03:45", "auto", "Fri 03:45", "Fri 06:15", "Fri 06:00"),
        ("2026-07-10T05:30", "auto", "Fri 05:30", "Fri 08:00", "Fri 06:00"),
        # Friday evening is for Saturday: an hour more
        ("2026-07-10T22:00", "eco", None, None, "Sat 07:00"),
        ("2026-07-11T01:30", "eco", None, None, "Sat 07:00"),
        ("2026-07-11T03:45", "auto", None, None, "Sat 07:00"),
        ("2026-07-11T05:30", "auto", "Sat 05:30", "Sat 08:00", "Sat 07:00"),
        ("2026-07-12T22:00", "eco", None, None, "Mon 06:00"),
        # the clock is set forward: 22:00 to 07:00 are eight hours
        ("2026-03-28T22:00", "eco", None, None, "Sun 07:00"),
        ("2026-03-29T01:30", "auto", None, None, "Sun 07:00"),
        ("2026-03-29T03:45", "auto", None, None, "Sun 07:00"),
        ("2026-03-29T05:30", "auto", "Sun 05:30", "Sun 08:00", "Sun 07:00"),
        # and back: an hour more
        ("2026-10-24T22:00", "eco", None, None, "Sun 07:00"),
        ("2026-10-25T01:30", "eco", None, None, "Sun 07:00"),
        ("2026-10-25T03:45", "auto", None, None, "Sun 07:00"),
        ("2026-10-25T05:30", "auto", "Sun 05:30", "Sun 08:00", "Sun 07:00"),
    ],
)
def test_pressed_in_the_night(tmp_path, when, name, start, ready, by):
    house = pressed(tmp_path, when)
    found = seen(house)
    assert (found[0], found[3], found[4]) == (name, by, start is not None)
    if start:
        assert found[1:3] == (start, ready)
    else:
        need = house.view_of("dishwasher")
        assert at(when) <= datetime.fromisoformat(need["start_at"])
        assert need["ready_at"] <= need["ready_by"]


def test_a_holiday_is_a_sunday(tmp_path):
    house = home(tmp_path, "2026-07-09T22:00")
    house.actions.set_exception("holidays", until="2026-07-13")
    house.announce("dishwasher")
    house.cycle()
    assert seen(house)[3] == "Fri 07:00"


def test_late_waits_for_no_cheap_hour(tmp_path):
    house = home(tmp_path, "2026-07-10T03:45", worth_waiting=0)
    cheap_at(house, 5)
    house.announce("dishwasher")
    house.cycle()
    assert seen(house)[1] == "Fri 03:45"


def test_start_now_stays_on_until_somebody_does(tmp_path):
    """Announced in time, and nobody came."""
    house = pressed(tmp_path, "2026-07-09T22:00")
    first = house.view_of("dishwasher")["id"]
    found = {}
    while house.now < at("2026-07-10T09:00"):
        house.now += 15 * MINUTE
        house.cycle()
        need = house.view_of("dishwasher")
        assert (need["id"], need["state"]) == (first, "open"), house.now
        found[need["program"], need["misses_ready_by"]] = house.now
        if need["misses_ready_by"]:
            assert need["phase"] == "now" and need["start_now_until"], house.now
    assert [*found] == [("eco", False), ("auto", False), ("auto", True)]
    assert found["eco", False] == at("2026-07-10T01:00")
    assert found["auto", False] == at("2026-07-10T03:30")
    # pressing again is no other load, and does not put it off until tomorrow
    house.announce("dishwasher")
    assert house.view_of("dishwasher")["id"] == first
    house.restart()
    house.cycle()
    assert seen(house) == ("auto", "Fri 09:00", "Fri 11:30", "Fri 06:00", True)
    house.report("running", "dishwasher", source="page")
    run = house.view_of("dishwasher")
    assert run["misses_ready_by"] and "after 2026-07-10T06:00" in run["reason"]


def test_after_a_day_nobody_waits_for_it(tmp_path):
    house = pressed(tmp_path, "2026-07-09T22:00")
    house.now = at("2026-07-11T05:59")
    assert house.view_of("dishwasher")["state"] == "open"
    house.now = at("2026-07-11T06:01")
    assert house.view_of("dishwasher")["state"] == "missed"
    assert house.registry.snapshot(house.now).live == []


def test_a_program_that_somebody_names_stays(tmp_path):
    house = pressed(tmp_path, "2026-07-10T01:30", program="eco")
    assert seen(house) == ("eco", "Fri 01:30", "Fri 06:30", "Fri 06:00", True)
    need = house.view_of("dishwasher")
    assert [p["program"] for p in need["programs"]] == ["eco", "auto"]
    assert "auto still fits, started by 2026-07-10T03:30" in need["reason"]
    # and whoever takes that one is in time
    house.announce("dishwasher", program="auto")
    house.cycle()
    assert seen(house)[0] == "auto" and not seen(house)[4]


def test_a_time_that_somebody_says_is_kept_or_missed(tmp_path):
    house = pressed(tmp_path, "2026-07-10T03:45", ready_by="06:00")
    assert house.view_of("dishwasher")["state"] == "missed"
    house.announce("dishwasher")  # as you like, then
    house.cycle()
    assert seen(house)[4] and seen(house)[1] == "Fri 03:45"


def test_quiet_hours_are_not_broken_to_be_less_late(tmp_path):
    quiet = DISHWASHER | {"quiet": ["22:00-05:00"]}
    house = home(tmp_path, "2026-07-10T03:45", quiet)
    house.announce("dishwasher")
    house.cycle()
    assert seen(house) == ("auto", "Fri 05:00", "Fri 07:30", "Fri 06:00", True)
    house.at(3, 50, day=10)
    assert house.view_of("dishwasher")["start_now_until"] is None


def test_a_dryer_waits_for_the_morning(tmp_path):
    house = home(tmp_path, "2026-07-09T23:00", {"type": "dryer"})
    house.announce("dryer")
    house.cycle()
    need = house.view_of("dryer")
    assert not need["misses_ready_by"] and need["start_at"] >= "2026-07-10T06:00"
    # and one that is late does not run at night either
    dryer = {"type": "dryer", "deadline_rules": [BY_SIX]}
    house = home(tmp_path / "b", "2026-07-09T23:00", dryer)
    house.announce("dryer")
    house.cycle()
    assert seen(house, "dryer")[1] == "Fri 06:00" and seen(house, "dryer")[4]


def test_washing_that_nobody_could_take_out_is_not_late(tmp_path):
    """Nobody is there: it comes later, as before, and that is no fault of its time."""
    washer = {"id": "washer", "attended": "end", "programs": [program("eco", 120)]}
    house = home(tmp_path, "2026-07-09T20:00", washer, at_home=["08:00-21:00"])
    house.announce("washer")
    house.cycle()
    need = house.view_of("washer")
    assert not need["misses_ready_by"] and need["ready_at"] >= "2026-07-10T07:15"


def test_recommendation_and_plain_addresses_follow(tmp_path):
    house = home(tmp_path, "2026-07-10T03:45")
    house.cycle()
    web = TestClient(house.flexd.web_app(), base_url="http://localhost")
    said = web.get("/api/v1/devices/dishwasher/recommendation").json()
    assert (said["program"], said["delay_min"]) == ("auto", 0)
    assert "when the rule of the house wants it" in said["reason"]
    assert house.registry.program_needs(house.now) == []


def test_rules_that_meet(tmp_path):
    def rules(*finish_by):
        found = [{"if_started_between": FULL_DAY, "finish_by": f} for f in finish_by]
        return FlexdConfig(deadline_rules=found)

    rules("06:00", "sat-sun 07:00", "fri 05:00")
    for wrong in (["06:00", "07:00"], ["sat-sun 07:00", "sun 08:00"]):
        with pytest.raises(ValueError, match="overlap"):
            rules(*wrong)
    for wrong in ("weekend 07:00", "sat-sun", "7:00"):
        with pytest.raises(ValueError):
            rules(wrong)
    assert DeviceDefinition(**DISHWASHER).deadline_rules is None


def test_only_a_rule_for_other_days(tmp_path):
    house = home(tmp_path, "2026-07-09T22:00", deadline_rules=[WEEKEND])
    with pytest.raises(ValueError, match="no deadline rule"):
        house.announce("dishwasher")


# -- found in review -------------------------------------------------------------------------


def test_the_program_that_flexd_has_chosen_is_named(tmp_path):
    """A machine that starts by itself would start the one that is set at it."""
    house = pressed(tmp_path, "2026-07-10T03:45")
    (only,) = house.view_of("dishwasher")["programs"]
    assert (only["program"], only["latest_start"]) == ("auto", None)
    house.restart()
    house.now += 3 * HOUR
    house.cycle()
    assert [p["program"] for p in house.view_of("dishwasher")["programs"]] == ["auto"]
    # nothing was chosen where there is one only
    one = {"id": "one", "programs": [program("eco", 300)]}
    house = home(tmp_path / "b", "2026-07-10T03:45", one)
    house.announce("one")
    assert house.view_of("one")["programs"] == []


def test_a_quiet_night_counts_also_when_no_rule_is_left(tmp_path):
    fridays = [{"if_started_between": FULL_DAY, "finish_by": "fri 06:00"}]
    house = home(tmp_path, "2026-07-09T22:00", deadline_rules=fridays)
    house.announce("dishwasher")
    house.actions.set_exception("holidays", until="2026-07-11")
    house.actions.set_exception("quiet", until="2026-07-10T02:00:00+02:00")
    house.cycle()
    need = house.view_of("dishwasher")
    assert need["start_at"] is None or need["start_at"] >= "2026-07-10T02:00"


@pytest.mark.parametrize("report", ["running", "set"])
def test_another_program_that_is_in_time_is_not_late(tmp_path, report):
    house = pressed(tmp_path, "2026-07-10T01:30", program="eco")
    how = {"source": "page"} if report == "running" else {"start": "now"}
    house.report(report, "dishwasher", program="auto", **how)
    need = house.view_of("dishwasher")
    assert not need["misses_ready_by"] and need["reason"] is None
    house.report("done", "dishwasher")
    assert not house.view_of("dishwasher")["misses_ready_by"]


def test_a_day_is_a_day_also_when_somebody_looks_all_the_time(tmp_path):
    house = pressed(tmp_path, "2026-07-10T03:45")
    while house.now < at("2026-07-11T06:30"):
        house.now += 30 * MINUTE
        house.cycle()
        is_open = house.view_of("dishwasher")["state"] == "open"
        assert is_open == (house.now < at("2026-07-11T06:00")), house.now
    assert "ready by 2026-07-10T06:00" in house.view_of("dishwasher")["reason"]


async def test_the_question_has_an_answer_while_the_clock_goes_on(tmp_path):
    house = home(tmp_path, "2026-07-10T03:45")
    await house.scheduler.run_once()
    began, real = house.now, time.monotonic()
    clock = lambda: began + timedelta(seconds=time.monotonic() - real)  # noqa: E731
    house.actions.clock = house.scheduler._clock = clock
    said = await house.actions.recommend("dishwasher")
    assert (said["program"], said["delay_min"]) == ("auto", 0)


def test_no_message_names_the_bound(tmp_path):
    house = home(tmp_path, "2026-07-10T03:45", at_home=["00:00-00:00"])
    house.solver.errors = [OSError("away")] * 99
    house.announce("dishwasher", take=True)
    house.now += 20 * MINUTE
    texts = [m["text"] for m in house.actions.messages()]
    assert texts and not [t for t in texts if "05:" in t or "06:" in t]
    (task,) = house.device_view.at_a_glance(house.now)["tasks"]
    assert task["kind"] == "no-time" and task["latest_start"] is None


def test_a_chain_needs_no_rule_for_the_hour_between(tmp_path):
    evening = {"if_started_between": "20:00-23:00", "finish_by": "fri 06:00"}
    washer = {"id": "washer", "programs": [program("eco", 180)]}
    dryer = {"id": "dryer", "programs": [program("eco", 120)]}
    machines = washer, dryer | {"deadline_rules": [evening]}
    house = home(tmp_path, "2026-07-09T22:00", *machines)
    house.actions.announce("washer", source="page", then="dryer")
    assert house.view_of("dryer")["state"] == "open"


def test_the_usual_hour_said_aloud_is_a_time_that_somebody_says(tmp_path):
    house = pressed(tmp_path, "2026-07-10T03:45")
    house.announce("dishwasher", ready_by="06:00")
    assert house.view_of("dishwasher")["state"] == "missed"


def test_a_late_washing_names_no_latest_start_for_the_dryer_either(tmp_path):
    washer = {"id": "washer", "programs": [program("eco", 180)]}
    dryer = {"id": "dryer", "programs": [program("eco", 120)]}
    evening = [{"if_started_between": FULL_DAY, "finish_by": "20:00"}]
    machines = washer, dryer | {"deadline_rules": evening}
    house = home(tmp_path, "2026-07-10T03:45", *machines)
    house.actions.announce("washer", source="page", then="dryer")
    house.cycle()
    need = house.view_of("washer")
    assert need["misses_ready_by"] and need["latest_start"] is None
    assert not need["latest_for_next"]


def test_a_holiday_that_ends_takes_the_program_along(tmp_path):
    house = home(tmp_path, "2026-07-10T01:45")
    house.actions.set_exception("holidays", until="2026-07-13")
    house.announce("dishwasher")
    house.cycle()
    assert seen(house)[0] == "eco" and seen(house)[3] == "Fri 07:00"
    house.actions.set_exception("holidays")
    house.cycle()
    assert seen(house)[0] == "auto" and seen(house)[3:] == ("Fri 06:00", False)


def test_a_rule_for_other_days_is_no_matter_at_the_clock_change(tmp_path):
    """02:30 does not exist on this Sunday, and the rule is not for Sundays."""
    weekday = {"if_started_between": FULL_DAY, "finish_by": "mon-fri 02:30"}
    house = home(tmp_path, "2026-03-28T22:00", deadline_rules=[weekday, BY_SIX])
    house.announce("dishwasher")
    house.cycle()
    assert seen(house)[3] == "Sun 06:00"
