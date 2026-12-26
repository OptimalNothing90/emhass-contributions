"""What a power meter may teach, where one load ends and the next begins, and what a machine
draws while it does nothing: found in a simulated family week
(audits/2026-12-25-family-week.md) and in the review after it."""

import json
from datetime import timedelta

import pytest

from flexd.errors import Conflict, Invalid
from flexd.metering import Meter
from tests.house import SEVEN, House
from tests.test_joint import HOUR
from tests.test_metering import learned

WASHER, DRYER = ({"type": kind} for kind in ("washing-machine", "dryer"))

ECO = [(30, w) for w in (700, 300, 120, 120, 120, 150, 250)]  # as the type has it
QUICK = [(15, 800), (15, 200), (15, 250)]


def feed(house, *course, machine="washing-machine"):
    """(minutes, watts), a reading every minute."""
    for minutes, watts in course:
        for _ in range(minutes):
            house.now += timedelta(minutes=1)
            house.actions.reading(machine, float(watts))
            house.actions.tick()


def metered(path):
    house = House(path, [WASHER])
    feed(house, (40, 1))  # at rest
    return house


def eco_now(house):
    """(how long flexd plans eco, where it has that from)."""
    late = (house.now + 20 * HOUR).isoformat()
    house.actions.announce(
        "washing-machine", source="page", program="eco", ready_by=late
    )
    need = house.view_of("washing-machine")["requirement"]
    house.report("cancel", "washing-machine")
    return need["duration_min"], need["origin"]


def names(house):
    seen = learned(house, "washing-machine")
    return {name: group["needs_name"] for name, group in seen.items()}


@pytest.mark.parametrize("odd", [[(25, 1500)], QUICK, [(300, 400)]])
def test_one_odd_run_changes_no_program(tmp_path, odd):
    """Stopped after 25 minutes; the wrong one chosen at the machine; far too long."""
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *odd, (40, 1))
    assert eco_now(house) == (210, "typical")
    assert list(names(house).values()) == [True]  # kept, without a name


def test_a_run_like_the_program_is_learned(tmp_path):
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    longer = [(minutes + 4, watts * 1.2) for minutes, watts in ECO]
    feed(house, *longer, (40, 1))
    assert eco_now(house) == (240, "learned")
    assert names(house) == {"eco": False}


@pytest.mark.parametrize("when", ["during", "after"])
def test_a_run_that_was_called_off_teaches_nothing(tmp_path, when):
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO[:5])
    if when == "during":
        house.actions.cancel("washing-machine")
        feed(house, (10, 120))
    else:
        feed(house, (5, 1))
        house.actions.cancel("washing-machine")
    feed(house, (40, 1))
    assert names(house) == {} and eco_now(house) == (210, "typical")


def test_a_person_may_say_that_it_was_that_program(tmp_path):
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *QUICK, (40, 1))
    (found,) = names(house)
    house.actions.name_learned("washing-machine", found, "eco")
    house.restart()
    assert eco_now(house) == (45, "learned")


def test_what_an_earlier_version_has_spoiled_does_not_count(tmp_path):
    house = metered(tmp_path)
    run = {"ended_at": "2026-07-05T10:00:00Z", "minutes": 25, "profile_w": [1500] * 5}
    spoiled = {"washing-machine": [{"id": "eco", "named": True, "runs": [run]}]}
    (tmp_path / "learned.json").write_text(json.dumps(spoiled), "utf-8")
    house.restart()
    assert eco_now(house) == (210, "typical")
    assert names(house) == {"25min-600wh": True}  # it asks again


def test_a_second_load_that_is_announced_is_a_second_run(tmp_path):
    house = metered(tmp_path)
    first, _ = house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (10, 1))  # nobody has said that it is finished
    second, new = house.actions.announce(
        "washing-machine", source="page", program="quick"
    )
    assert new and second["id"] != first["id"]
    feed(house, *QUICK, (40, 1))
    assert sorted(names(house)) == ["eco", "quick"]
    assert eco_now(house) == (210, "learned")


def test_a_press_in_a_pause_of_two_minutes_is_not_a_second_load(tmp_path):
    house = metered(tmp_path)
    first, _ = house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO[:3], (2, 1))
    again, new = house.actions.announce("washing-machine", source="page")
    assert not new and again["id"] == first["id"]


def test_a_second_load_nobody_announced_is_one_after_a_known_program(tmp_path):
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (40, 1))
    assert eco_now(house) == (210, "learned")
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (8, 1), *QUICK, (40, 1))
    assert len(names(house)) == 2 and eco_now(house) == (210, "learned")


def test_a_pause_inside_a_program_stays_one(tmp_path):
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO[:4], (12, 1), *ECO[4:], (40, 1))
    assert names(house) == {"eco": False}


# -- what a machine draws while it does nothing --------------------------------------------------------


@pytest.mark.parametrize("idle", [8, 20, 30, 45])
def test_idle_draw_is_no_run(tmp_path, idle):
    """Finished, door locked, display on."""
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (4 * 60, idle))
    need = house.view_of("washing-machine")
    assert need["state"] == "done"
    _, new = house.actions.announce("washing-machine", source="page")
    assert new
    # known from now on: the next run ends in time
    feed(house, *QUICK, (30, idle))
    assert house.view_of("washing-machine")["state"] == "done"


def test_idle_draw_after_a_restart_is_no_run_either(tmp_path):
    house = House(tmp_path, [WASHER])
    feed(house, (4 * 60, 30))
    assert house.view_of("washing-machine") is None


def test_a_long_gentle_phase_belongs_to_the_program(tmp_path):
    house = metered(tmp_path)
    feed(house, (20, 2000), (110, 60), (15, 1800), (40, 1))
    assert len(names(house)) == 1
    (washer,) = house.actions.list_devices()
    assert washer["learned"][0]["duration_min"] == 145


# -- from the review ----------------------------------------------------------------------------

COTTON = [(30, 1500), (30, 300), (60, 120), (30, 250)]  # as the type has it, 150 min


@pytest.mark.parametrize("instead", [COTTON, ECO[:5]])
def test_another_program_or_one_that_was_stopped_is_not_the_announced(
    tmp_path, instead
):
    """Both last 150 of the 210 minutes, and nobody has called anything off."""
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *instead, (40, 1))
    assert eco_now(house) == (210, "typical")
    assert list(names(house).values()) == [True]


def test_two_loads_on_a_new_machine_are_two(tmp_path):
    """Nothing is learned yet; the typical course is enough to see that eco was over."""
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (8, 1), *QUICK, (40, 1))
    assert len(names(house)) == 2 and eco_now(house) == (210, "learned")


@pytest.mark.parametrize("watts", [20, 150])
def test_a_pump_after_the_program_is_not_the_next_load(tmp_path, watts):
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (8, 1), (4, watts), (40, 1))
    assert len(names(house)) == 1
    needs = house.actions.list_needs(ended=True)
    assert len(needs) == 1


def test_an_announcement_that_is_refused_ends_nothing(tmp_path):
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO[:4], (6, 1))
    soon = (house.now + timedelta(minutes=30)).isoformat()
    with pytest.raises(Invalid):
        house.actions.announce(
            "washing-machine", source="page", program="eco", ready_by=soon,
            not_before=(house.now + timedelta(minutes=5)).isoformat(),
        )  # fmt: skip
    assert house.view_of("washing-machine")["state"] == "running"
    feed(house, *ECO[4:], (40, 1))
    assert names(house) == {"eco": False}


@pytest.mark.parametrize("idle", [60, 61, 95])
def test_a_dryer_with_a_strong_lamp(tmp_path, idle):
    house = House(tmp_path, [DRYER])
    feed(house, (40, 1), (180, 600), (4 * 60, idle), machine="dryer")
    need = house.view_of("dryer")
    assert need["state"] == "done"
    ended = house.registry.program_needs(house.now)[-1].ended_at
    assert abs(ended - SEVEN - timedelta(minutes=220)) <= timedelta(minutes=1)
    # flexd starts anew and knows it still
    house.restart()
    feed(house, (60, idle), (180, 600), (25, idle), machine="dryer")
    need = house.view_of("dryer")
    assert need["state"] == "done"


def test_idle_draw_alone_ends_no_need_that_waits(tmp_path):
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page")
    feed(house, (35, 30), (40, 1))
    assert house.view_of("washing-machine")["state"] == "open"
    assert names(house) == {}


def test_the_programs_are_changed_while_it_runs(tmp_path):
    house = House(tmp_path, [])
    save = house.actions.save_device
    save("washing-machine", {"type": "washing-machine"})
    feed(house, (40, 1))
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO[:3])
    wool = {"id": "wool", "energy_wh": 300, "duration_min": 60}
    save("washing-machine", {"name": "Washer", "programs": [wool]})
    feed(house, *ECO[3:], (40, 1))
    assert house.view_of("washing-machine")["state"] == "done"


def test_the_file_can_still_be_read_by_0_2_0(tmp_path):
    """There a group has these three fields and no other."""
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (40, 1))
    content = json.loads((tmp_path / "learned.json").read_text("utf-8"))
    groups = [g for device in content.values() for g in device]
    assert groups and all(g.keys() == {"id", "named", "runs"} for g in groups)
    # checked once: what a person has said since then stays
    feed(house, *QUICK, (40, 1))
    odd = next(name for name, asks in names(house).items() if asks)
    house.actions.name_learned("washing-machine", odd, "cotton")
    house.restart()
    assert names(house) == {"eco": False, "cotton": False}


def test_a_machine_with_a_display_and_a_meter_that_comes_late():
    """Fifteen watts for half an hour and then the heating: that is where it began."""
    meter, minute = Meter(), timedelta(minutes=1)
    for m in range(30):
        meter.feed(SEVEN + m * minute, 15)
    for m in range(30, 60):
        meter.feed(SEVEN + m * minute, 2000)
    assert meter.start == SEVEN + 30 * minute


def test_what_is_known_of_a_lamp_counts_from_the_first_reading():
    meter, minute = Meter(idle_w=61), timedelta(minutes=1)
    for m in range(15):
        meter.feed(SEVEN + m * minute, 61)
    assert not meter.is_on and not meter.is_running


def test_another_course_is_not_the_announced_one_that_is_known(tmp_path):
    """As long and as much energy as the learned eco, but heated at the end."""
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (40, 1))
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *[(30, w) for w in (150, 120, 120, 120, 250, 300, 700)], (40, 1))
    assert sorted(names(house).values()) == [False, True]


# -- from the second review ------------------------------------------------------------------------


def test_no_reading_comes_between_the_question_and_the_cut(tmp_path):
    """While somebody announces, the meter has to wait: there is never a second run."""
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (8, 1))
    meters = house.actions._meters
    with meters.at_rest("washing-machine", house.now) as end_run:
        assert end_run.need == house.view_of("washing-machine")["id"]
        assert meters._watched["washing-machine"].lock.locked()


def test_the_next_load_finds_a_place_when_the_house_is_full(tmp_path):
    house = House(tmp_path, [WASHER], max_demands=1)
    feed(house, (40, 1))
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (8, 1))
    _, new = house.actions.announce("washing-machine", source="page", program="quick")
    assert new and len(house.registry.snapshot(house.now).live) == 1


def test_a_second_heating_is_no_second_load_while_a_longer_program_can_run(tmp_path):
    house = House(tmp_path, [DRYER])
    feed(house, (40, 1), machine="dryer")
    until = (house.now + 10 * HOUR).isoformat()
    house.actions.announce("dryer", source="page", program="cupboard", ready_by=until)
    feed(house, (60, 550), (8, 1), (100, 550), (40, 1), machine="dryer")
    runs = [n for n in house.registry.program_needs(house.now) if n.actual_start]
    assert len(runs) == 1


def test_a_known_lamp_that_goes_on_again_is_no_run(tmp_path):
    house = House(tmp_path, [DRYER])
    feed(house, (40, 1), (180, 600), (200, 61), (60, 1), machine="dryer")
    before = len(house.registry.program_needs(house.now))
    feed(house, (90, 61), (30, 1), machine="dryer")
    assert len(house.registry.program_needs(house.now)) == before


def test_an_old_name_that_belongs_to_another_program_goes(tmp_path):
    given = [
        {"id": name, "energy_wh": energy, "duration_min": 60}
        for name, energy in (("a", 700), ("b", 600))
    ]
    house = House(tmp_path, [{"id": "washing-machine", "programs": given}])
    run = {"ended_at": "2026-07-05T10:00:00Z", "minutes": 60, "profile_w": [600] * 12}
    file = {"washing-machine": [{"id": "a", "named": True, "runs": [run]}]}
    (tmp_path / "learned.json").write_text(json.dumps(file), "utf-8")
    house.restart()
    assert names(house) == {"60min-600wh": True}


def test_a_program_that_contradicts_the_run_takes_no_name_away(tmp_path):
    late = {"id": "late", "profile_w": [0, 1200], "step_min": 30}
    said = {"id": "said", "energy_wh": 700, "duration_min": 60}
    house = House(tmp_path, [{"id": "washing-machine", "programs": [late, said]}])
    feed(house, (40, 1))
    house.actions.announce("washing-machine", source="page", program="said")
    feed(house, (30, 1200), (30, 11), (40, 1))
    assert names(house) == {"said": False}


def test_a_meter_of_changes_and_two_loads(tmp_path):
    house = metered(tmp_path)
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO, (8, 1))
    for minutes, watts in ((1, 1200), (2, None), (3, None), (10, None)):
        house.now += timedelta(minutes=minutes)
        if watts:
            began = house.now
            house.actions.reading("washing-machine", float(watts))
        house.actions.tick()
    need = house.registry.program_needs(house.now)[-1]
    assert need.actual_start == began


@pytest.mark.parametrize("content", ['{"dryer": 5000}', '{"dryer": NaN}', "[1]", "{"])
def test_a_damaged_file_of_idle_draws_is_left_out(tmp_path, content):
    (tmp_path / "meters.json").write_text(content, "utf-8")
    house = House(tmp_path, [DRYER])
    feed(house, (40, 1), (60, 600), (30, 1), machine="dryer")
    assert house.view_of("dryer")["state"] == "done"


def test_a_late_second_heating_belongs_to_the_program(tmp_path):
    long = {"id": "long", "energy_wh": 1200, "duration_min": 120}
    house = House(tmp_path, [{"id": "washing-machine", "programs": [long]}])
    feed(house, (40, 1))
    house.actions.announce("washing-machine", source="page", program="long")
    feed(house, (110, 600), (5, 1), (10, 600), (40, 1))
    assert len(house.actions.list_needs(ended=True)) == 1


def test_a_place_is_only_kept_for_a_run_that_is_replaced(tmp_path):
    house = House(tmp_path, [WASHER, DRYER], max_demands=1)
    feed(house, (40, 1))
    house.actions.announce("washing-machine", source="page", program="eco")
    feed(house, *ECO[:2], (2, 1))
    house.actions.cancel("washing-machine")
    until = (house.now + 20 * HOUR).isoformat()
    house.actions.announce("dryer", source="page", ready_by=until)
    feed(house, (6, 1))
    with pytest.raises(Conflict):
        house.actions.announce("washing-machine", source="page", ready_by=until)


def test_an_idle_draw_that_creeps_up_stays_within_its_limit(tmp_path):
    house = House(tmp_path, [DRYER])
    feed(house, (40, 1), (60, 900), (200, 95), machine="dryer")
    for idle in (120, 125):
        feed(house, (60, 900), (240, idle), machine="dryer")
    kept = json.loads((tmp_path / "meters.json").read_text("utf-8"))
    assert 0 < kept["dryer"] <= 100
    house.restart()
    assert house.actions._meters._idle == kept
