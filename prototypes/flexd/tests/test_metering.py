"""Programs learned from a power meter. The curves are made up: three programs of each
machine, with noise, a sampling interval and a start that hits no reading."""

import json
import random
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from flexd.errors import Invalid, Unknown
from flexd.metering import Meter
from flexd.needs import State
from flexd.transports.mqtt_bridge import MqttBridge
from tests.house import ECO, SEVEN, House, device
from tests.test_mqtt_bridge import FakePublisher

IDLE_W = 1.5
# (minutes, watts); below 10 W is a quiet phase
CURVES = {
    "dishwasher": {
        "eco": [(5, 80), (18, 2100), (40, 90), (10, 2), (20, 90), (14, 2050), (25, 40)],
        "auto": [(5, 80), (22, 2100), (45, 90), (16, 2050), (12, 30)],
        "quick": [(3, 80), (15, 2100), (15, 100), (8, 2000), (10, 60)],
    },
    "washer": {
        "cotton-60": [(4, 60), (30, 2000), (60, 150), (8, 3), (20, 200), (9, 450)],
        "easy-care-40": [(4, 60), (12, 2000), (40, 130), (15, 180), (6, 400)],
        "quick": [(2, 60), (8, 2000), (15, 180), (5, 450)],
    },
    "dryer": {
        "cupboard": [(5, 300), (70, 600), (40, 520), (15, 250)],
        "iron": [(5, 300), (50, 600), (20, 450)],
        "towels": [(5, 300), (100, 620), (50, 540), (20, 250)],
    },
}
ALL = [(m, name) for m, programs in CURVES.items() for name in programs]


def truth(curve):
    minutes = sum(d for d, _ in curve)
    return timedelta(minutes=minutes), sum(d * w for d, w in curve) / 60


def readings(curve, begin, every, *, seed=0, gap=None, after=40):
    """(at, watts) from half an hour before the run until `after` minutes later."""
    noise = random.Random(seed)
    at = begin - timedelta(minutes=30) - noise.random() * every
    end = begin + truth(curve)[0] + timedelta(minutes=after)
    while at < end:
        since, watts = (at - begin) / timedelta(minutes=1), IDLE_W
        for minutes, level in curve if since >= 0 else []:
            if since < minutes:
                watts = level
                break
            since -= minutes
        if gap is None or not gap[0] <= at - begin < gap[1]:
            yield at, watts * noise.uniform(0.97, 1.03)
        at += every


def runs_of(feed):
    meter = Meter()
    return [run for at, watts in feed if (run := meter.feed(at, watts))]


@pytest.mark.parametrize("machine, name", ALL)
@pytest.mark.parametrize("seconds, energy", [(10, 0.01), (60, 0.03)])
def test_start_end_and_energy(machine, name, seconds, energy):
    curve = CURVES[machine][name]
    length, wh = truth(curve)
    for seed in range(5):
        feed = readings(curve, SEVEN, timedelta(seconds=seconds), seed=seed)
        (run,) = runs_of(feed)
        assert run.whole
        # never later than the next reading
        tolerance = timedelta(seconds=seconds)
        assert timedelta(0) <= run.start - SEVEN <= tolerance
        assert timedelta(0) <= run.end - (SEVEN + length) <= tolerance
        assert run.energy_wh == pytest.approx(wh, rel=energy)


@pytest.mark.parametrize("machine, name", ALL)
def test_a_slow_meter_and_a_gap(machine, name):
    """Stated in docs/devices.md: a reading every five minutes finds the run to five
    minutes; five minutes without readings cost at most what the machine drew then."""
    curve = CURVES[machine][name]
    length, wh = truth(curve)
    five = timedelta(minutes=5)
    for seed in range(5):
        (run,) = runs_of(readings(curve, SEVEN, five, seed=seed))
        assert timedelta(0) <= run.start - SEVEN <= five
        assert abs(run.end - (SEVEN + length)) <= five
        assert run.energy_wh == pytest.approx(wh, abs=2100 * 5 / 60 * 2)
        # one place per seed and part of the run, its first and last minutes included
        last = int(length / timedelta(minutes=1)) - 5
        for begin in range(1 + seed, last, max(last // 5, 1)):
            gap = (timedelta(minutes=begin), timedelta(minutes=begin + 5))
            feed = readings(curve, SEVEN, timedelta(seconds=10), seed=seed, gap=gap)
            (run,) = runs_of(feed)
            assert run.whole and abs(run.end - (SEVEN + length)) <= timedelta(minutes=1)
            assert run.energy_wh == pytest.approx(wh, abs=2100 * 5 / 60)


def test_a_meter_that_only_sends_changes():
    meter, minute = Meter(), timedelta(minutes=1)
    meter.feed(SEVEN - 60 * minute, 1)
    at = SEVEN
    for minutes, watts in CURVES["dishwasher"]["eco"]:
        assert meter.feed(at, watts) is None
        at += minutes * minute
    meter.feed(at, 1)
    assert meter.tick(at + 19 * minute) is None
    run = meter.tick(at + 20 * minute)
    length, wh = truth(CURVES["dishwasher"]["eco"])
    assert (run.start, run.end) == (SEVEN, SEVEN + length)
    assert run.energy_wh == pytest.approx(wh, rel=0.001)
    assert meter.tick(at + 21 * minute) is None  # once


def test_a_quiet_phase_does_not_split_a_run_and_a_pause_does():
    minute = timedelta(minutes=1)
    for pause, count in ((10, 1), (19, 1), (21, 2)):
        curve = [(20, 500), (pause, 2), (20, 500)]
        assert len(runs_of(readings(curve, SEVEN, minute / 6))) == count


def test_a_light_is_no_run():
    curve = [(20, 15), (30, 3)]  # 5 Wh
    assert runs_of(readings(curve, SEVEN, timedelta(seconds=10))) == []


def feed_all(meter, *readings):
    """(minute, watts) readings; the runs that ended."""
    found = [meter.feed(SEVEN + timedelta(minutes=m), w) for m, w in readings]
    return [run for run in found if run]


def test_a_run_nobody_saw_whole():
    # flexd starts while the machine runs
    (run,) = feed_all(Meter(), *((m, 500) for m in range(30)), (30, 1), (60, 1))
    assert not run.whole
    # and in the quiet phase of a program
    after = [(m, 2) for m in range(10)] + [(m, 500) for m in range(10, 40)]
    (run,) = feed_all(Meter(), *after, (40, 1), (60, 1))
    assert not run.whole
    # the meter falls silent for good, then is back
    meter = Meter()
    feed_all(meter, *((m, 1) for m in range(25)), (25, 500), (28, 500))
    assert meter.tick(SEVEN + timedelta(minutes=88)) is None
    run = meter.tick(SEVEN + timedelta(minutes=89))
    assert not run.whole and run.end == SEVEN + timedelta(minutes=28)
    (run,) = feed_all(meter, (92, 500), (110, 1), (130, 1))
    assert not run.whole


@pytest.mark.parametrize("minutes, whole", [(4, True), (15, False), (50, False)])
def test_a_long_gap_is_not_learned(minutes, whole):
    """A meter that reports every minute and then says nothing while the heating is on."""
    before = [(m, 1) for m in range(25)] + [(m, 2100) for m in range(25, 40)]
    after = [(m, 80) for m in range(39 + minutes, 39 + minutes + 20)]
    end = 39 + minutes + 20
    (run,) = feed_all(Meter(), *before, *after, (end, 1), (end + 20, 1))
    assert run.whole is whole


def test_standby_above_ten_watts_is_found_out():
    meter, minute = Meter(), timedelta(minutes=1)
    for m in range(120):
        meter.feed(SEVEN + m * minute, 12 + m % 2)
        assert not meter.is_running
    curve = CURVES["washer"]["quick"]
    runs, at = [], SEVEN + 120 * minute
    for minutes, watts in curve:
        for _ in range(minutes):
            runs.append(meter.feed(at, watts))
            at += minute
    for _ in range(25):
        runs.append(meter.feed(at, 12))
        at += minute
    (run,) = filter(None, runs)
    assert (run.start, run.whole) == (SEVEN + 120 * minute, True)
    assert run.end - run.start == truth(curve)[0]


def every_minute(*phases, idle=1):
    """Half an hour of rest, (minutes, watts) phases, half an hour of rest."""
    levels = [idle] * 30
    levels += [w for minutes, w in phases for _ in range(minutes)]
    return feed_all(Meter(), *enumerate(levels + [idle] * 30))


def test_standby_after_a_run_ends_it():
    runs = every_minute((60, 300), (120, 12), (60, 300))
    assert [round(r.energy_wh) for r in runs] == [300, 300]
    assert [r.end - r.start for r in runs] == [timedelta(hours=1)] * 2
    assert runs[1].start == SEVEN + timedelta(minutes=30 + 180)


def test_standby_around_the_threshold():
    meter = Meter()
    levels = [1] * 30 + [500] * 30 + [9, 11] * 60
    runs = [meter.feed(SEVEN + timedelta(minutes=m), w) for m, w in enumerate(levels)]
    (run,) = filter(None, runs)
    assert run.end - run.start == timedelta(minutes=30)
    assert not meter.is_running and len(meter.pieces) < 3


def test_a_drum_that_turns_every_two_minutes():
    turns = [(2, 0), (0.5, 100)] * 36
    (run,) = runs_of(readings([(30, 500), *turns], SEVEN, timedelta(seconds=10)))
    assert run.end - run.start == pytest.approx(
        timedelta(minutes=30), abs=timedelta(minutes=1)
    )


def test_changes_that_are_rare():
    meter = Meter()
    found = []
    for m in range(0, 120):
        at = SEVEN + timedelta(minutes=m)
        if m in (0, 10, 75, 85):
            found.append(meter.feed(at, {0: 600, 10: 610, 75: 620, 85: 1}[m]))
        found.append(meter.tick(at + timedelta(seconds=30)))
    (run,) = filter(None, found)
    assert run.energy_wh == pytest.approx(864.2, rel=0.01)


def test_runs_never_overlap_whatever_arrives():
    for seed in range(60):
        noise = random.Random(seed)
        meter, clock, runs = Meter(), 0.0, []
        for _ in range(400):
            clock += noise.choice([0.1, 0.5, 1, 5, 30, 90])
            now = SEVEN + timedelta(minutes=clock)
            doing = noise.random()
            if doing < 0.75:
                late = timedelta(minutes=noise.choice([0, 0, 0, 1, 40]))
                watts = noise.choice([0, 1, 9, 11, 24, 100, 600, 2100])
                runs.append(meter.feed(now - late, watts))
            elif doing < 0.95:
                runs.append(meter.tick(now))
            else:
                runs.append(meter.cut(now))
        runs = [r for r in runs if r]
        assert runs
        for run in runs:
            assert run.start < run.end and run.energy_wh >= 0
        for one, two in zip(runs, runs[1:]):
            assert one.end <= two.start, seed


def test_weak_phases_belong_to_the_program():
    (run,) = every_minute((60, 500), (5, 2), (25, 20))  # drying
    assert run.end - run.start == timedelta(minutes=90)
    (run,) = every_minute((25, 20), (10, 1800), (30, 80))  # soaking first
    assert run.end - run.start == timedelta(minutes=65)
    assert run.whole and run.energy_wh == pytest.approx(348.3, rel=0.01)
    # a drum that stops every other time the meter looks
    curve = [(1 / 6, 150), (1 / 6, 4)] * 180 + [(10, 400)]
    (run,) = runs_of(readings(curve, SEVEN, timedelta(seconds=10)))
    assert run.end - run.start == pytest.approx(
        timedelta(minutes=70), abs=timedelta(seconds=30)
    )


def test_almost_a_run_is_none():
    meter, reported = Meter(), False
    for minute, watts in enumerate([1] * 30 + [570] + [2] * 40):
        assert meter.feed(SEVEN + timedelta(minutes=minute), watts) is None
        reported |= meter.is_running
    assert not reported  # so that nothing is left open


def test_a_reading_that_comes_after_the_clock_was_looked_at():
    meter, minute = Meter(), timedelta(minutes=1)
    meter.feed(SEVEN - 60 * minute, 1)
    meter.feed(SEVEN, 2000)
    meter.tick(SEVEN + 5 * minute)
    meter.feed(SEVEN + 4.5 * minute, 1)
    run = meter.tick(SEVEN + 30 * minute)
    assert run.end == SEVEN + 4.5 * minute
    assert run.energy_wh == pytest.approx(150, rel=0.001)


def test_the_drum_that_turns_against_creases_is_not_the_program():
    curve = CURVES["dryer"]["cupboard"]
    length, wh = truth(curve)
    turns = [(9.5, 2), (0.5, 100)] * 12
    feed = readings(curve + turns, SEVEN, timedelta(seconds=10))
    (run,) = runs_of(feed)
    assert timedelta(0) <= run.end - (SEVEN + length) <= timedelta(seconds=10)
    assert run.energy_wh == pytest.approx(wh, rel=0.02)


def test_readings_out_of_order_are_left_out():
    meter = Meter()
    meter.feed(SEVEN, 1)
    meter.feed(SEVEN + timedelta(minutes=2), 500)
    meter.feed(SEVEN + timedelta(minutes=1), 1)
    meter.feed(SEVEN + timedelta(minutes=2), 1)
    assert meter.last == (SEVEN + timedelta(minutes=2), 500)


def test_a_machine_that_never_stops(tmp_path):
    meter, minute = Meter(), timedelta(minutes=1)
    meter.feed(SEVEN, 1)
    for i in range(1, 3 * 24 * 60, 10):
        meter.feed(SEVEN + i * minute, 150)
    assert len(meter.pieces) < 300 and meter.is_running
    meter.feed(SEVEN + timedelta(days=3), 1)
    assert meter.tick(SEVEN + timedelta(days=3, hours=1)).whole is False


# -- in the house ----------------------------------------------------------------------------


def machine(name, *programs, **more):
    given = [{"id": p, "energy_wh": 900, "duration_min": 100} for p in programs]
    return {"id": name, "programs": given, **more}


def play(
    house, name, curve, begin, *, every=timedelta(minutes=1), seed=0, until=None, **kw
):
    """The meter sends, the house's clock goes with it."""
    for at, watts in readings(curve, begin, every, seed=seed, **kw):
        if until and at > until:
            break
        house.now = at
        house.actions.reading(name, watts)
        house.actions.tick()


def learned(house, name):
    (found,) = [d for d in house.actions.list_devices() if d["id"] == name]
    return {g["id"]: g for g in found["learned"]}


def test_a_machine_started_by_hand_is_known(tmp_path):
    house = House(tmp_path, [machine("washer", "cotton")])
    curve = CURVES["washer"]["cotton-60"]
    begin = SEVEN + timedelta(hours=1)
    states = []
    for at, watts in readings(curve, begin, timedelta(seconds=30)):
        house.now = at
        house.actions.reading("washer", watts)
        need = house.view_of("washer")
        if need and (not states or states[-1][0] != need["state"]):
            states.append((need["state"], at))
    (_, seen), *_ = states
    # its time is up before twenty minutes of rest have shown that it is over
    assert [s for s, _ in states] == ["running", "probably-done", "done"]
    assert seen - begin < timedelta(minutes=11)  # known once it has drawn 10 Wh
    need = house.view_of("washer")
    assert need["source"] == "meter"
    start = datetime.fromisoformat(need["actual_start"])
    assert timedelta(0) <= start - begin <= timedelta(seconds=30)


def test_a_run_that_was_announced_and_set(tmp_path):
    house = House(tmp_path, [machine("washer", "cotton")])
    house.announce("washer")
    house.report("set", "washer", start="09:00")
    before = house.view_of("washer")["id"]
    play(house, "washer", CURVES["washer"]["quick"], SEVEN + timedelta(hours=2))
    need = house.view_of("washer")
    assert (need["id"], need["state"]) == (before, State.DONE)


def test_similar_programs_are_one_and_others_stay_apart(tmp_path):
    house = House(tmp_path, [machine("washer", "a", "b")])
    begin = SEVEN
    for round_ in range(2):
        for curve in CURVES["washer"].values():
            begin += timedelta(hours=5)
            play(house, "washer", curve, begin, seed=round_)
    found = learned(house, "washer")
    assert [g["runs"] for g in found.values()] == [2, 2, 2]
    for name, curve in CURVES["washer"].items():
        length, wh = truth(curve)
        (group,) = [
            g
            for g in found.values()
            if abs(g["duration_min"] - length / timedelta(minutes=1)) <= 2
        ]
        assert group["energy_wh"] == pytest.approx(wh, rel=0.05), name
    # nearly the same program: five minutes and five percent more
    longer = [(d + 5 * (i == 2), w * 1.05) for i, (d, w) in enumerate(curve)]
    play(house, "washer", longer, begin + timedelta(hours=5))
    assert sorted(g["runs"] for g in learned(house, "washer").values()) == [2, 2, 3]


def test_a_name_makes_it_the_program(tmp_path):
    house = House(tmp_path, [machine("washer", "eco", "cotton")])
    play(house, "washer", CURVES["washer"]["cotton-60"], SEVEN + timedelta(hours=1))
    (found,) = learned(house, "washer")
    assert house.actions.list_devices()[0]["programs"] == ["eco", "cotton", found]
    house.actions.name_learned("washer", found, "cotton")
    (group,) = learned(house, "washer").values()
    assert (group["id"], group["needs_name"], group["used"]) == ("cotton", False, True)
    house.announce("washer", program="cotton")
    requirement = house.view_of("washer")["requirement"]
    assert requirement["origin"] == "learned"
    assert requirement["duration_min"] == pytest.approx(135, abs=5)
    assert house.view_of("washer")["estimate"] is False
    # the next run of it, with nobody naming anything, joins
    house.report("cancel", "washer")
    play(house, "washer", CURVES["washer"]["cotton-60"], SEVEN + timedelta(hours=9))
    assert learned(house, "washer")["cotton"]["runs"] == 2
    with pytest.raises(Unknown, match="it has: cotton"):
        house.actions.name_learned("washer", "nothing", "eco")
    with pytest.raises(Invalid):
        house.actions.name_learned("washer", "cotton", "Sehr heiß!")
    house.actions.forget_learned("washer", "cotton")
    assert learned(house, "washer") == {}


def test_the_program_somebody_announced_is_the_name(tmp_path):
    house = House(tmp_path, [machine("washer", "eco", "cotton")])
    house.announce("washer", program="cotton", ready_by="17:00")
    play(house, "washer", CURVES["washer"]["cotton-60"], SEVEN + timedelta(hours=1))
    assert list(learned(house, "washer")) == ["cotton"]
    # the usual program, which nobody has chosen, is no name
    house.announce("washer", ready_by="23:00")
    play(house, "washer", CURVES["washer"]["quick"], SEVEN + timedelta(hours=8))
    assert len(learned(house, "washer")) == 2 and "eco" not in learned(house, "washer")


def test_the_only_program_needs_no_name(tmp_path):
    house = House(tmp_path, [machine("dryer", "default")])
    play(house, "dryer", CURVES["dryer"]["cupboard"], SEVEN + timedelta(hours=1))
    assert learned(house, "dryer")["default"]["used"]


def test_what_the_user_wrote_stays(tmp_path):
    house = House(tmp_path, [device("dishwasher", ECO)])
    play(house, "dishwasher", [(15, w) for w in ECO], SEVEN + timedelta(hours=1))
    assert learned(house, "dishwasher")["default"]["used"] is False
    # another course is another program, also when only one is written down
    play(house, "dishwasher", [(60, 2300)], SEVEN + timedelta(hours=5))
    assert len(learned(house, "dishwasher")) == 2
    house.announce("dishwasher")
    requirement = house.view_of("dishwasher")["requirement"]
    assert (requirement["profile_w"], requirement["origin"]) == (ECO, "manual")


def test_a_restart_keeps_what_was_learned(tmp_path):
    house = House(tmp_path, [machine("washer", "cotton")])
    play(house, "washer", CURVES["washer"]["cotton-60"], SEVEN + timedelta(hours=1))
    before = learned(house, "washer")
    house.restart()
    assert learned(house, "washer") == before != {}


def test_a_restart_during_a_run_learns_no_half_program(tmp_path):
    house = House(tmp_path, [machine("washer", "cotton")])
    curve, begin = CURVES["washer"]["cotton-60"], SEVEN + timedelta(hours=1)
    restarted = False
    for at, watts in readings(curve, begin, timedelta(minutes=1)):
        house.now = at
        if not restarted and at > begin + timedelta(minutes=50):
            first = house.view_of("washer")["id"]
            house.restart()
            restarted = True
        house.actions.reading("washer", watts)
        house.actions.tick()
    need = house.view_of("washer")
    assert (need["id"], need["state"]) == (first, State.DONE)
    assert learned(house, "washer") == {}


def test_the_learned_profile_finds_the_audits_start(tmp_path):
    """0.105 EUR instead of 0.182 with a flat average
    (audits/2026-12-25-appliance-model.md)."""
    curve = [(15, w) for w in ECO]
    house = House(tmp_path / "learns", [machine("dishwasher", "eco")])
    yesterday = SEVEN - timedelta(hours=20)
    play(house, "dishwasher", curve, yesterday, every=timedelta(seconds=10))
    house.now = SEVEN
    written = House(tmp_path / "written", [device("dishwasher", ECO)])
    for each in (house, written):
        each.announce("dishwasher", ready_by="17:00")
        assert each.cycle() == "ok"
    assert house.view_of("dishwasher")["requirement"]["origin"] == "learned"
    assert house.start("dishwasher") == written.start("dishwasher") != None  # noqa: E711


def test_ways_in(tmp_path):
    house = House(tmp_path, [machine("washer", "cotton")])
    web = TestClient(house.flexd.web_app())
    url = "/api/v1/devices/washer/power"
    assert web.post(url, json={"watts": 1.5}).status_code == 204
    late = (house.now - timedelta(minutes=5)).isoformat()
    assert web.post(url, json={"watts": 1.5, "at": late}).status_code == 204
    assert web.post("/simple/devices/washer/power?watts=2.5").text == "1"
    for wrong in ({"watts": -1}, {"watts": "NaN"}, {"watts": 1, "at": "2030-01-01"}):
        assert web.post(url, json=wrong).status_code == 422, wrong
    ahead = (house.now + timedelta(hours=1)).isoformat()
    assert web.post(url, json={"watts": 1, "at": ahead}).status_code == 422
    unknown = web.post("/api/v1/devices/oven/power", json={"watts": 1})
    assert unknown.status_code == 404
    play(house, "washer", CURVES["washer"]["cotton-60"], SEVEN + timedelta(hours=1))
    learned_url = "/api/v1/devices/washer/learned/cotton"
    renamed = web.put(learned_url, json={"program": "wool"})
    assert renamed.status_code == 200 and renamed.json()["programs"][-1] == "wool"
    assert web.delete(learned_url).status_code == 404
    assert web.delete(learned_url.replace("cotton", "wool")).status_code == 204


# -- which need a run belongs to -------------------------------------------------------------


def feed(house, name, watts, *minutes):
    for m in minutes:
        house.now = SEVEN + timedelta(minutes=m)
        house.actions.reading(name, watts)
        house.actions.tick()


def test_the_end_of_a_run_does_not_end_the_next_need(tmp_path):
    house = House(tmp_path, [machine("washer", "eco", "cotton")])
    feed(house, "washer", 1, *range(0, 25))
    feed(house, "washer", 500, *range(25, 60))
    first = house.view_of("washer")["id"]
    feed(house, "washer", 1, 60, 62)
    house.report("done", "washer")
    house.now = SEVEN + timedelta(minutes=65)
    house.announce("washer", program="cotton")  # loaded again at once
    feed(house, "washer", 1, *range(66, 90))
    need = house.view_of("washer")
    assert need["state"] == State.OPEN and need["id"] != first
    (group,) = learned(house, "washer").values()
    assert group["needs_name"]  # the first run was not cotton


def test_loaded_again_at_once_is_a_new_run(tmp_path):
    house = House(tmp_path, [machine("washer", "eco")])
    feed(house, "washer", 1, *range(0, 25))
    feed(house, "washer", 500, *range(25, 60))
    first = house.view_of("washer")["id"]
    feed(house, "washer", 1, 60, 62)
    house.report("done", "washer")
    house.announce("washer")
    feed(house, "washer", 500, *range(68, 90))
    need = house.view_of("washer")
    assert need["state"] == State.RUNNING and need["id"] != first


def test_a_machine_that_needs_longer_stays_running(tmp_path):
    house = House(tmp_path, [machine("washer", "eco")])  # 100 minutes, says the user
    feed(house, "washer", 1, *range(0, 25))
    for m in range(25, 25 + 160):
        feed(house, "washer", 500, m)
        need = house.view_of("washer")
        if m > 30:
            assert need["state"] == State.RUNNING, m
            ready = datetime.fromisoformat(need["ready_at"])
            assert ready > house.now
    feed(house, "washer", 1, *range(185, 210))
    need = house.view_of("washer")
    ended = house.registry.program_needs(house.now)[-1].ended_at
    assert need["state"] == State.DONE
    assert ended == SEVEN + timedelta(minutes=185)  # not when the clock thought so


def test_old_readings_end_nothing_of_today(tmp_path):
    house = House(tmp_path, [machine("washer", "eco", "cotton")])
    house.announce("washer")
    yesterday = SEVEN - timedelta(days=1)
    curve = CURVES["washer"]["cotton-60"]
    for at, watts in readings(curve, yesterday, timedelta(minutes=1)):
        house.actions.reading("washer", watts, at.isoformat())
    assert house.view_of("washer")["state"] == State.OPEN
    assert len(learned(house, "washer")) == 1  # but the program is a program


def test_old_readings_without_a_beginning_end_nothing_either(tmp_path):
    house = House(tmp_path, [machine("washer", "eco")])
    house.announce("washer")
    noon = SEVEN - timedelta(hours=17)
    for m in range(90):
        at = noon + timedelta(minutes=m)
        house.actions.reading("washer", 500 if m < 60 else 1, at.isoformat())
    assert house.view_of("washer")["state"] == State.OPEN


def test_recorded_readings_are_not_what_happens_now(tmp_path):
    house = House(tmp_path, [machine("washer", "eco")])
    house.announce("washer")
    for m in range(-60, 11):  # sent at once, the run ended ten minutes ago
        at = SEVEN + timedelta(minutes=m)
        house.now = max(at, SEVEN)
        house.actions.reading("washer", 500 if -35 <= m < -10 else 1, at.isoformat())
    assert house.view_of("washer")["state"] == State.OPEN


def test_a_restart_between_two_runs(tmp_path):
    house = House(tmp_path, [machine("washer", "eco")])
    feed(house, "washer", 1, *range(-30, 0))
    feed(house, "washer", 500, *range(0, 30))
    feed(house, "washer", 1, *range(30, 35))
    first = house.view_of("washer")["id"]
    house.restart()
    feed(house, "washer", 1, *range(35, 57))
    feed(house, "washer", 500, *range(57, 85))
    need = house.view_of("washer")
    assert need["id"] != first and need["state"] == State.RUNNING
    before = [n for n in house.registry.program_needs(house.now) if n.id == first]
    assert before[0].state is State.DONE
    assert before[0].ended_at == SEVEN + timedelta(minutes=35)  # seen at rest first


def test_a_restart_during_a_run_that_takes_longer(tmp_path):
    house = House(tmp_path, [machine("washer", "eco")])  # 100 minutes, says the user
    feed(house, "washer", 1, *range(0, 25))
    feed(house, "washer", 500, *range(25, 75))
    first = house.view_of("washer")
    house.restart()
    for m in range(75, 185):
        feed(house, "washer", 500, m)
        need = house.view_of("washer")
        assert (need["id"], need["state"]) == (first["id"], State.RUNNING), m
        assert need["actual_start"] == first["actual_start"]
        assert datetime.fromisoformat(need["ready_at"]) > house.now, m


def test_what_somebody_said_stays(tmp_path):
    house = House(tmp_path, [machine("washer", "eco")])
    feed(house, "washer", 1, *range(0, 25))
    feed(house, "washer", 500, *range(25, 40))
    house.report("cancel", "washer")
    feed(house, "washer", 500, *range(40, 50))
    feed(house, "washer", 1, *range(50, 75))
    assert house.view_of("washer")["state"] == State.CANCELLED


def test_a_meter_that_only_sends_changes_says_it_runs(tmp_path):
    house = House(tmp_path, [machine("washer", "eco")])
    feed(house, "washer", 1, 0)
    house.now = SEVEN + timedelta(minutes=40)
    house.actions.reading("washer", 600)
    house.now += timedelta(minutes=2)
    house.actions.tick()
    need = house.view_of("washer")
    assert need["state"] == State.RUNNING
    assert need["actual_start"] == "2026-07-06T07:40:00+02:00"


def test_a_program_named_when_it_was_started_by_hand(tmp_path):
    house = House(tmp_path, [machine("washer", "eco", "cotton")])
    feed(house, "washer", 1, *range(0, 25))
    house.report("running", "washer", source="home", program="cotton")
    feed(house, "washer", 500, *range(25, 115))
    feed(house, "washer", 1, *range(115, 140))
    assert list(learned(house, "washer")) == ["cotton"]


def test_another_course_is_another_program(tmp_path):
    """As long and as much energy, but heated at the end: not taken for the named one."""
    house = House(tmp_path, [machine("washer", "eco", "cotton")])
    house.announce("washer", program="eco", ready_by="23:00")
    curve = [(30, 2000), (90, 120)]
    play(house, "washer", curve, SEVEN + timedelta(hours=1))
    play(house, "washer", curve[::-1], SEVEN + timedelta(hours=5))
    found = learned(house, "washer")
    assert found["eco"]["runs"] == 1 and len(found) == 2


@pytest.mark.parametrize("profile", [[0, 0], [-5, 100], [100] * 289, ["x"]])
def test_a_damaged_file_falls_back_to_the_one_before(tmp_path, profile):
    house = House(tmp_path, [machine("washer", "cotton")])
    curve = CURVES["washer"]["cotton-60"]
    play(house, "washer", curve, SEVEN + timedelta(hours=1))
    play(house, "washer", curve, SEVEN + timedelta(hours=5))
    file = tmp_path / "learned.json"
    content = json.loads(file.read_text())
    content["washer"][0]["runs"][0]["profile_w"] = profile
    file.write_text(json.dumps(content))
    house.restart()
    assert learned(house, "washer")["cotton"]["runs"] == 1


def test_a_disk_that_is_full_changes_nothing(tmp_path, monkeypatch):
    house = House(tmp_path, [machine("washer", "eco", "cotton")])
    play(house, "washer", CURVES["washer"]["quick"], SEVEN + timedelta(hours=1))
    (name,) = before = learned(house, "washer")

    def full(*_, **__):
        raise OSError("no space left on device")

    monkeypatch.setattr("flexd.learned.write_json", full)
    with pytest.raises(OSError):
        house.actions.name_learned("washer", name, "eco")
    assert learned(house, "washer") == before


async def test_an_agent_asks_and_names(tmp_path):
    from mcp import Client

    from flexd.transports.mcp_server import create_mcp
    from tests.test_mcp import Agent

    house = House(tmp_path, [machine("washer", "eco", "cotton")])
    play(house, "washer", CURVES["washer"]["cotton-60"], SEVEN + timedelta(hours=1))
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        (washer,) = (await ask("overview"))["devices"]
        (seen,) = washer["unnamed"]
        named = {"device": "washer", "learned": seen, "program": "cotton"}
        assert await ask("name_program", **named) == {"programs": ["eco", "cotton"]}
        (washer,) = (await ask("overview"))["devices"]
        assert "unnamed" not in washer
        forget = {"device": "washer", "learned": "cotton", "program": None}
        assert await ask("name_program", **forget) == {"forgotten": "cotton"}
        assert learned(house, "washer") == {}


async def test_over_mqtt(tmp_path):
    house = House(tmp_path, [machine("washer", "cotton")])
    client = FakePublisher()
    bridge = MqttBridge(client=client, base_topic="flexd", actions=house.actions)
    topic = "flexd/devices/shelly/washer/power"
    for minutes, watts in ((0, "1.2"), (5, "600"), (10, "610.5")):
        house.now = SEVEN + timedelta(minutes=minutes)
        await bridge.handle_message(topic, watts)
    assert house.view_of("washer")["state"] == State.RUNNING
    await bridge.handle_message(topic, "lots")
    await bridge.handle_message("flexd/devices/shelly/oven/power", "5")
    errors = [t for t, *_ in client.published if t.endswith("/error")]
    assert errors == [
        "flexd/devices/shelly/washer/error",
        "flexd/devices/shelly/oven/error",
    ]
