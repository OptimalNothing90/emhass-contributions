"""Which program runs, and until when: read from a power meter while the machine runs
(docs/roadmap/A7-watch-only.md). The curves are made up; a run differs from the one that was
learned as real ones do, with colder water and other laundry."""

import json
import random
from datetime import datetime, timedelta

import pytest
from mcp.client import Client

from flexd.errors import Conflict, Invalid
from flexd.device_types import DEVICE_TYPES
from flexd.learned import SeenRun, choose, recognise
from flexd.metering import BIN
from flexd.needs import Program, State
from flexd.transports.mcp_server import create_mcp
from flexd.transports.mqtt_bridge import MqttBridge
from tests.house import SEVEN, House, by_minute, spread
from tests.test_mqtt_bridge import FakePublisher
from tests.test_mcp import Agent
from tests.test_metering import CURVES, feed, learned, machine, play, readings, truth

MINUTE = timedelta(minutes=1)
SHORT = [(4, 60), (22, 2000), (40, 130), (10, 40), (14, 420)]  # 90 minutes
YESTERDAY = SEVEN - timedelta(hours=20)
HALF_AN_HOUR = 30 * MINUTE


def washer(path, *curves, names=("short",)):
    """A washing machine with the typical programs that has shown `curves` before."""
    house = House(path, [{"type": "washing-machine", "id": "washer"}])
    for n, (curve, name) in enumerate(zip(curves, names)):
        play(house, "washer", curve, YESTERDAY + n * timedelta(hours=5))
        (new,) = [
            g for g, seen in learned(house, "washer").items() if seen["needs_name"]
        ]
        house.actions.name_learned("washer", new, name)
    house.now = SEVEN
    house.restart()  # a meter that said nothing all night would be one of changes only
    return house


def run_until(house, curve, begin, minutes, *, every=MINUTE, **how):
    """The run, until so many minutes after its start; what flexd says then."""
    until = begin + minutes * MINUTE
    play(house, "washer", curve, begin, every=every, until=until, **how)
    house.now = until
    return house.view_of("washer")


def minutes_after(begin, iso):
    return (datetime.fromisoformat(iso) - begin) / MINUTE


# -- the case of 2026-12-25 ------------------------------------------------------------------


def test_the_learned_program_is_found_while_it_runs(tmp_path):
    house = washer(tmp_path, SHORT)
    begin = SEVEN + timedelta(hours=1)
    need = run_until(house, SHORT, begin, 12)
    assert need["requirement"]["program"] == "short"
    assert minutes_after(begin, need["ready_at"]) == pytest.approx(90, abs=5)
    assert need["seen"] == "likely"
    # the typical eco is not ruled out yet
    assert "eco" in {m["program"] for m in need["maybe"]}
    assert house.devices.find("washer", house.now).latest_end > datetime.fromisoformat(
        need["ready_at"]
    )
    need = run_until(house, SHORT, begin, 89)
    assert need["state"] == State.RUNNING
    play(house, "washer", SHORT, begin)
    done = house.view_of("washer")
    assert (done["state"], done["seen"], done["maybe"]) == (State.DONE, None, [])
    assert learned(house, "washer")["short"]["runs"] == 2


@pytest.mark.parametrize("every", [10, 60, 300])
@pytest.mark.parametrize("name", list(CURVES["washer"]))
def test_every_program_is_found_and_no_end_lies_behind_us(tmp_path, name, every):
    curves = CURVES["washer"]
    house = washer(tmp_path, *curves.values(), names=curves)
    begin = SEVEN + timedelta(hours=1)
    length, _ = truth(curves[name])
    found = None
    for at, watts in readings(curves[name], begin, timedelta(seconds=every)):
        house.now = at
        house.actions.reading("washer", watts)
        house.actions.tick()
        need = house.view_of("washer")
        if need["state"] != State.RUNNING:
            continue
        assert datetime.fromisoformat(need["ready_at"]) > at
        if need["seen"] and need["requirement"]["program"] != name:
            found = None
        elif need["seen"]:
            found = found or at - begin
    if every < 300:  # a reading every five minutes says too little to be sure of that
        assert found <= 26 * MINUTE  # the heating is over
    assert house.view_of("washer")["state"] == State.DONE
    assert set(learned(house, "washer")) >= set(curves)
    ended = house.registry.program_needs(house.now)[-1].ended_at
    assert abs(ended - begin - length) <= 2 * BIN


@pytest.mark.parametrize("machine_name", [*CURVES, "similar"])
def test_share_of_right_guesses(machine_name):
    """The numbers in the package file. The right one is never ruled out."""
    curves = CURVES.get(machine_name) or {
        "eco-50": CURVES["dishwasher"]["eco"],
        "eco-55": [(5, 80), (21, 2100), (45, 90), (10, 2), (25, 90), (17, 2050)],
        "half": [(5, 80), (16, 2100), (25, 90), (12, 2050), (20, 40)],
    }
    programs = [
        Program(id=k, profile_w=by_minute(v), step_min=5, origin="learned")
        for k, v in curves.items()
    ]
    lasts = {p.id: p.duration for p in programs}
    share, in_time = {}, {}
    for minutes in (5, 15, 30, 60):
        right = total = near = 0
        for name, curve in curves.items():
            for seed in range(100):
                run = by_minute(spread(curve, random.Random(f"{name}{seed}"), 0.1))
                if len(run) * 5 < minutes:
                    continue
                shown = programs[0].id  # the usual one, until something is known
                for bins in range(1, minutes // 5 + 1):
                    order = sorted(programs, key=lambda p: p.id != shown)
                    found = recognise(run[:bins], 0, order)
                    assert name in [p.id for p in found]
                    shown = choose(found, shown).id
                total += 1
                right += shown == name
                near += abs(lasts[shown] - lasts[name]) <= 3 * BIN
        share[minutes] = round(100 * right / total)
        in_time[minutes] = round(100 * near / total)
    print(machine_name, share, "end to a quarter of an hour", in_time)
    least = {"washer": 99, "dishwasher": 90, "similar": 45, "dryer": 40}
    assert share[30] >= least[machine_name]


# -- when it is not clear ----------------------------------------------------------------------


def test_a_program_nobody_knows_is_said_and_learned(tmp_path):
    house = washer(tmp_path, SHORT)
    begin = SEVEN + timedelta(hours=1)
    strange = [(60, 2300), (20, 900)]
    need = run_until(house, strange, begin, 45)
    assert (need["seen"], need["maybe"]) == ("unknown", [])
    assert datetime.fromisoformat(need["ready_at"]) > house.now
    play(house, "washer", strange, begin)
    groups = learned(house, "washer")
    assert len(groups) == 2 and groups["short"]["runs"] == 1


def test_a_named_program_counts_until_the_readings_contradict(tmp_path):
    curves = CURVES["washer"]
    house = washer(tmp_path, *curves.values(), names=curves)
    begin = SEVEN + timedelta(hours=1)
    house.announce("washer", program="cotton-60")
    need = run_until(house, curves["easy-care-40"], begin, 10)
    assert need["requirement"]["program"] == "cotton-60"  # both begin alike
    need = run_until(house, curves["easy-care-40"], begin, 40)
    assert need["requirement"]["program"] == "easy-care-40"
    assert need["announced_as"] == "cotton-60"
    play(house, "washer", curves["easy-care-40"], begin)
    seen = learned(house, "washer")
    assert (seen["cotton-60"]["runs"], seen["easy-care-40"]["runs"]) == (1, 2)


def test_a_program_that_is_only_an_estimate_is_not_guessed(tmp_path):
    """As before A7: nothing learned, nothing written with a profile."""
    house = washer(tmp_path)
    need = run_until(house, CURVES["washer"]["quick"], SEVEN + timedelta(hours=1), 25)
    assert (need["seen"], need["requirement"]["program"]) == (None, "eco")


@pytest.mark.parametrize("silence", [(20, 45), (12, 24)])
def test_a_meter_that_is_silent_in_the_middle(tmp_path, silence):
    """What was held during the silence rules nothing out."""
    house = washer(tmp_path, SHORT)
    begin = SEVEN + timedelta(hours=1)
    gap = tuple(m * MINUTE for m in silence)
    need = run_until(house, SHORT, begin, 60, gap=gap)
    assert need["requirement"]["program"] == "short" and need["seen"] != "unknown"


def test_a_restart_in_the_middle(tmp_path):
    curves = CURVES["washer"]
    house = washer(tmp_path, *curves.values(), names=curves)
    begin = SEVEN + timedelta(hours=1)
    before = run_until(house, curves["easy-care-40"], begin, 12)
    house.registry.flush()
    house.restart()
    for m in range(12, 60):
        feed(house, "washer", by_minute(curves["easy-care-40"], 1)[m], 60 + m)
    need = house.view_of("washer")
    assert (need["id"], need["requirement"]["program"]) == (
        before["id"],
        "easy-care-40",
    )


@pytest.mark.parametrize("pause", [6, 12])
def test_a_pause_at_the_end_does_not_let_the_dryer_start(tmp_path, pause):
    """The likely program is over in its pause; a longer one would still go on."""
    longer = [*SHORT[:-1], (14, 420), (pause, 0), (40, 900)]
    house = washer(tmp_path, SHORT, longer, names=("short", "longer"))
    house.actions.save_device("dryer", {"type": "dryer", "quiet": []})
    begin = SEVEN + timedelta(hours=1)
    run_until(house, longer, begin, 20)
    house.announce("dryer", after="washer", ready_by="23:00", transfer_min=0)
    for minutes in range(86, 90 + pause):
        need = run_until(house, longer, begin, minutes)
        assert need["state"] == State.RUNNING, minutes
        assert house.devices.find("dryer", house.now).opens > house.now + 4 * MINUTE
    play(house, "washer", longer, begin)
    ended = house.registry.program_needs(house.now)
    assert [n.state for n in ended if n.actual_start and n.actual_start >= begin] == [
        State.DONE
    ]


def test_when_its_program_is_over_a_short_rest_is_enough(tmp_path):
    """As long as another program is possible, the usual twenty minutes count."""
    house = House(tmp_path, [{"id": "washer", "watch_only": True}])
    play(house, "washer", SHORT, YESTERDAY)
    house.now = SEVEN
    house.restart()
    begin, done = SEVEN + timedelta(hours=1), None
    for minutes in range(80, 115):
        need = run_until(house, SHORT, begin, minutes)
        if need["state"] == State.DONE:
            done = minutes
            break
    assert done <= 95 + 7
    assert minutes_after(begin, need["ended_at"]) == pytest.approx(90, abs=1)


def test_a_pause_in_the_program_is_not_its_end(tmp_path):
    paused = [
        (60, 900),
        (20, 300),
        (8, 0),
        (4, 400),
    ]  # 92 minutes, a pause near the end
    house = House(tmp_path, [{"id": "washer", "watch_only": True}])
    play(house, "washer", paused, YESTERDAY)
    house.now = SEVEN
    house.restart()
    begin = SEVEN + timedelta(hours=1)
    for minutes in range(80, 92):
        assert run_until(house, paused, begin, minutes)["state"] == State.RUNNING
    play(house, "washer", paused, begin)
    assert len(learned(house, "washer")) == 1


def test_a_program_that_is_over_already_is_never_shown_as_done(tmp_path):
    long = [(25, 100), (5, 2000), (15, 100)]
    house = washer(tmp_path, long, [(20, 100)], names=("long", "short"))
    begin = SEVEN + timedelta(hours=1)
    for at, watts in readings([(60, 100)], begin, MINUTE):
        if at > begin + 40 * MINUTE:
            break
        house.now = at
        house.actions.reading("washer", watts)
        need = house.view_of("washer")  # before the clock is looked at
        if at > begin + 10 * MINUTE:
            assert need["state"] == State.RUNNING, at
        house.actions.tick()


def test_a_meter_that_dies_says_nothing_about_the_end(tmp_path):
    house = washer(tmp_path, SHORT)
    begin = SEVEN + timedelta(hours=1)
    run_until(house, SHORT, begin, 20)
    for _ in range(5 * 60):
        house.now += MINUTE
        house.actions.tick()
    need = house.view_of("washer")
    assert need["state"] == "probably-done"


def test_a_silence_that_goes_on_rules_nothing_out(tmp_path):
    house = washer(tmp_path, [(10, 2000), (60, 100)], names=("quick-heat",))
    begin = SEVEN + timedelta(hours=1)
    curve = [(10, 2000), (60, 100)]
    run_until(house, curve, begin, 9)
    for _ in range(25):  # the last word was 2000 W
        house.now += MINUTE
        house.actions.tick()
    need = house.view_of("washer")
    assert (need["program"], need["seen"]) == ("quick-heat", "likely")


def test_a_run_that_was_under_way_when_flexd_came(tmp_path):
    """Compared with the beginning of its program it would be another one."""
    house = washer(tmp_path, SHORT)
    begin = SEVEN + timedelta(hours=1)
    for minute in range(30, 60):
        house.now = begin + minute * MINUTE
        house.actions.reading("washer", by_minute(SHORT, 1)[minute])
        house.actions.tick()
    need = house.view_of("washer")
    assert (need["state"], need["seen"]) == (State.RUNNING, None)


def test_an_announced_estimate_goes_before_a_learned_program(tmp_path):
    house = washer(tmp_path, SHORT)
    house.announce("washer", program="eco", ready_by="23:00")
    begin = SEVEN + timedelta(hours=1)
    need = run_until(house, SHORT, begin, 15)
    assert (need["program"], need["announced_as"]) == ("eco", None)


def test_what_was_announced_and_clearly_did_not_run_is_not_learned(tmp_path):
    given = [
        {"id": name, "energy_wh": energy, "duration_min": 100}
        for name, energy in (("small", 300), ("large", 500))
    ]
    usual = {"default_program": "large"}
    house = House(tmp_path, [{"id": "washer", "programs": given, **usual}])
    house.announce("washer", program="small", ready_by="23:00")
    strange = [(60, 2300)]
    begin = SEVEN + timedelta(hours=1)
    need = run_until(house, strange, begin, 50)
    assert (need["seen"], need["announced_as"]) == ("unknown", "small")
    assert need["program"] == "large"  # the usual one
    play(house, "washer", strange, begin)
    assert "small" not in learned(house, "washer")


def test_when_no_program_fits_any_more_the_usual_one_is_back(tmp_path):
    house = washer(tmp_path, SHORT)
    begin = SEVEN + timedelta(hours=1)
    twice = [(4, 60), (22, 2000), (6, 130), (30, 2100), (90, 200)]
    assert run_until(house, twice, begin, 25)["program"] == "short"
    need = run_until(house, twice, begin, 65)
    assert (need["program"], need["seen"]) == ("eco", "unknown")
    assert all(
        m["ready_at"] > house.devices.rules.iso(house.now) for m in need["maybe"]
    )


def test_changing_a_machine_that_is_watched(tmp_path):
    house = House(tmp_path, [])
    house.actions.save_device("washer", {"watch_only": True})
    eco = {"id": "eco", "energy_wh": 800, "duration_min": 90}
    more = {"watch_only": False, "programs": [eco]}
    saved, _ = house.actions.save_device("washer", more, keep=True)
    assert saved["default_program"] == "eco"
    house.announce("washer")
    with pytest.raises(Conflict, match="cancel it first"):
        house.actions.save_device("washer", {"watch_only": True}, keep=True)


# -- what it is good for -----------------------------------------------------------------------


def test_the_plan_makes_room_for_the_rest_of_the_run(tmp_path):
    house = washer(tmp_path, SHORT)
    begin = SEVEN + timedelta(hours=1)
    run_until(house, SHORT, begin, 2)
    house.actions.plan_car("car", energy_wh=4000, max_w=4000, ready_by="16:00")
    run_until(house, SHORT, begin, 14)
    house.cycle()
    sent = max(house.sent(), key=lambda row: len(row[2]))
    # from the running quarter of an hour until a quarter to ten, and not until half past eleven
    assert 5 <= len(sent[2]) <= 6
    assert sum(sent[2]) / 4 == pytest.approx(sum(m * w for m, w in SHORT) / 60, rel=0.5)


def test_a_reading_alone_asks_for_no_plan(tmp_path):
    house = washer(tmp_path, SHORT)
    begin = SEVEN + timedelta(hours=1)
    run_until(house, SHORT, begin, 12)
    asked = house.asked
    run_until(house, SHORT, begin, 60)
    assert house.asked - asked <= 1  # when the last other program is ruled out


def test_the_dryer_waits_for_the_longest_that_is_possible(tmp_path):
    house = washer(tmp_path, SHORT)
    house.actions.save_device("dryer", {"type": "dryer", "quiet": []})
    begin = SEVEN + timedelta(hours=1)
    run_until(house, SHORT, begin, 12)
    house.announce("dryer", after="washer", ready_by="23:00")
    dryer = house.devices.find("dryer", house.now)
    assert dryer.opens - begin > timedelta(hours=3.5)
    play(house, "washer", SHORT, begin)
    dryer = house.devices.find("dryer", house.now)
    assert dryer.opens - begin < timedelta(hours=2)


# -- a machine that people start when they like ------------------------------------------------


def watched(path):
    house = House(path, [])
    device = {"type": "washing-machine", "watch_only": True}
    house.actions.save_device("washer", device)
    return house


def test_the_first_run_of_an_unknown_machine(tmp_path):
    house = watched(tmp_path)
    begin = SEVEN + timedelta(hours=1)
    for minutes in (10, 30, 60, 85):
        need = run_until(house, SHORT, begin, minutes)
        assert (need["state"], need["seen"]) == (State.RUNNING, "unknown"), minutes
        assert need["ready_at"] is need["ready_by"] is need["latest_start"] is None
        assert not need["misses_ready_by"]
        assert house.actions.list_needs()[0]["id"] == need["id"]
        assert abs(minutes_after(begin, need["start_at"])) <= 1
        (row,) = house.actions.timeline()["rows"]
        assert row["blocks"]
        assert house.cycle() == "ok"
    play(house, "washer", SHORT, begin)
    need = house.view_of("washer")
    assert need["state"] == State.DONE
    assert minutes_after(begin, need["ended_at"]) == pytest.approx(90, abs=1)
    # from the second run on it has a time, without a word from anybody
    house.restart()
    later = begin + timedelta(hours=5)
    need = run_until(house, SHORT, later, 12)
    assert need["seen"] == "certain"
    assert minutes_after(later, need["ready_at"]) == pytest.approx(90, abs=5)


def test_a_watched_machine_gets_no_suggestion(tmp_path):
    house = watched(tmp_path)
    with pytest.raises(Conflict, match="only watches"):
        house.announce("washer")
    (described,) = house.actions.list_devices()
    assert described["watch_only"] and described["programs"] == []
    # nothing written down is only enough for one that is watched
    with pytest.raises(Invalid, match="at least one"):
        house.actions.save_device("other", {"name": "Other"})


# -- told ----------------------------------------------------------------------------------------


async def test_how_an_agent_hears_of_it(tmp_path):
    house = washer(tmp_path, SHORT)
    begin = SEVEN + timedelta(hours=1)
    run_until(house, SHORT, begin, 12)
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        (machine_,) = (await ask("overview"))["devices"]
        need = machine_["need"]
        assert (need["runs_for_min"], need["of_min"]) == (12, 90)
        assert need["program_by_meter"] == "likely" and "eco" in need["or_ready"]
        saved = await ask("save_device", id="old-washer", watch_only=True)
        assert "power" in saved["next"]
        seen = {d["id"]: d for d in (await ask("overview"))["devices"]}
        assert seen["old-washer"]["watch_only"] == "started by hand"


async def test_the_end_is_an_event_and_only_when_it_is_known(tmp_path):
    house = House(tmp_path, [machine("washer", "eco"), machine("dryer", "eco")])
    broker = FakePublisher()
    bridge = MqttBridge(client=broker, base_topic="flexd", actions=house.actions)

    def events():
        return [
            (t, json.loads(p)) for t, p, _ in broker.published if t.endswith("event")
        ]

    for name in ("washer", "dryer"):
        house.report("running", name, source="home")
    await bridge.publish_plan(now=house.now)
    house.now += timedelta(minutes=50)
    house.report("done", "washer")
    await bridge.publish_plan(now=house.now)
    await bridge.publish_plan(now=house.now)
    house.now += timedelta(hours=3)  # the time of the dryer's program is up
    await bridge.publish_plan(now=house.now)
    ((topic, event),) = events()
    house.report("done", "dryer")  # and now somebody says so
    await bridge.publish_plan(now=house.now)
    assert events()[-1][1]["name"] == "dryer" and len(events()) == 2
    assert topic == "flexd/plan/devices/washer/event"
    assert (event["event"], event["name"]) == ("done", "washer")
    assert event["ended_at"] == "2026-07-06T07:50:00+02:00"


# -- dishes dry at the end, and no meter sees it -------------------------------------------

ECO = [(30, 900), (30, 100), (90, 60), (30, 700), (30, 20)]  # and 30 minutes of nothing
WISH = {"program": "eco", "ready_by": "17:00"}


def dishwasher(path, *runs, **more):
    """One that has shown these runs of its program eco before."""
    house = House(path, [{"type": "dishwasher"} | more])
    for n, curve in enumerate(runs):
        house.now = YESTERDAY + n * timedelta(hours=6)
        play(house, more.get("id", "dishwasher"), [(25, 1), *curve, (25, 1)], house.now)
    name = more.get("id", "dishwasher")
    (new,) = [g for g, seen in learned(house, name).items() if seen["needs_name"]]
    house.actions.name_learned(name, new, "eco")
    house.now = SEVEN
    house.restart()
    return house


def planned_minutes(house, name="dishwasher"):
    house.announce(name, **WISH)
    house.cycle()
    need = house.view_of(name)
    assert house.start(name) + need["requirement"]["duration_min"] * MINUTE <= (
        SEVEN + timedelta(hours=10)
    )
    return need["requirement"]["duration_min"]


def test_the_dishes_dry_until_the_end_of_the_program(tmp_path):
    house = dishwasher(tmp_path, ECO, ECO)
    seen = learned(house, "dishwasher")["eco"]
    assert (seen["duration_min"], seen["used"]) == (210, True)
    assert planned_minutes(house) == 240


def test_what_somebody_wrote_down_says_how_long_they_dry(tmp_path):
    wrote = {"id": "eco", "duration_min": 280, "energy_wh": 1000}
    house = dishwasher(tmp_path, ECO, programs=[wrote])
    assert planned_minutes(house) == 280


def test_another_program_of_the_same_name_ends_when_it_ends(tmp_path):
    short = [(30, 900), (30, 100), (30, 700), (30, 20)]  # half of the typical one
    house = dishwasher(tmp_path, short)
    assert planned_minutes(house) == 120


def test_a_run_that_is_longer_than_described_stays_as_long(tmp_path):
    house = dishwasher(tmp_path, [*ECO, (60, 60)])
    assert planned_minutes(house) == 270


def test_washing_is_done_when_its_meter_says_so(tmp_path):
    eco = [(30, 700), (30, 300), (90, 120), (20, 250)]  # 170 of 210 minutes
    house = washer(tmp_path, eco, names=("eco",))
    assert planned_minutes(house, "washer") == 170


def test_two_loads_of_dishes_are_still_two(tmp_path):
    """What is compared with the readings is what a meter sees."""
    house = dishwasher(tmp_path, ECO, ECO)
    play(house, "dishwasher", [(25, 1), *ECO, (8, 1), (30, 900), (10, 100)], SEVEN)
    runs = [n for n in house.registry.program_needs(house.now) if n.actual_start]
    first, second = runs[-2:]
    assert (first.ended_at - first.actual_start) / MINUTE == pytest.approx(210, abs=2)
    assert (second.actual_start - first.ended_at) / MINUTE == pytest.approx(8, abs=2)


def test_a_program_that_is_found_while_it_runs_dries_too(tmp_path):
    house = dishwasher(tmp_path, ECO, ECO, default_program="auto")
    begin = SEVEN + timedelta(minutes=25)
    play(house, "dishwasher", [(25, 1), *ECO], SEVEN, until=begin + 90 * MINUTE)
    need = house.view_of("dishwasher")
    assert need["requirement"]["program"] == "eco"
    assert minutes_after(begin, need["ready_at"]) == pytest.approx(240, abs=5)


def test_somebody_names_a_program_while_the_meter_compares(tmp_path, monkeypatch):
    house = House(tmp_path, [{"type": "dishwasher"}])
    house.now = YESTERDAY
    play(house, "dishwasher", [(25, 1), *ECO, (25, 1)], YESTERDAY)
    (name,) = learned(house, "dishwasher")
    house.now = SEVEN
    play(house, "dishwasher", [(25, 1), (30, 900)], SEVEN, until=SEVEN + HALF_AN_HOUR)
    need = house.registry.program_needs(house.now)[-1]
    real, asked = house.devices.catalog.learned.of, []

    def and_then_it_is_named(device):
        found = list(real(device))
        if not asked:
            asked.append(device)
            house.devices.catalog.learned.name(device, name, "mine")
        return found

    monkeypatch.setattr(house.devices.catalog.learned, "of", and_then_it_is_named)
    how = {"begun": True, "blur_wh": 0.0, "now": house.now}
    house.devices.compare(need.id, need.actual_start, [900.0], **how)
    assert asked and "mine" in learned(house, "dishwasher")


def test_a_course_that_somebody_took_from_elsewhere(tmp_path):
    wrote = {"id": "eco", "step_min": 30, "origin": "learned"}
    wrote["profile_w"] = [900, 100, 60, 60, 60, 700, 20]
    house = House(tmp_path, [{"type": "dishwasher", "programs": [wrote]}])
    play(house, "dishwasher", [(25, 1), *ECO], SEVEN)
    assert learned(house, "dishwasher")


@pytest.mark.parametrize("more", [0.9, 1.0, 1.1])
def test_how_much_of_the_quiet_end_a_meter_sees_does_not_matter(tmp_path, more):
    whole = [*ECO[:-1], (30, 20 * more), (30, 10 * more)]
    house = House(tmp_path, [{"type": "dishwasher"}])
    house.now = YESTERDAY
    house.announce("dishwasher", program="eco")
    play(house, "dishwasher", [(25, 1), *whole, (110, 1)], YESTERDAY)
    seen = learned(house, "dishwasher")["eco"]  # and nobody is asked which it was
    assert seen["used"] and seen["duration_min"] < 240
    house.now = SEVEN
    assert planned_minutes(house) == 240


def run_of(minutes, watts):
    """A run as learned; `watts` by minute."""
    course = [watts(m + 2) for m in range(0, minutes, 5)]
    return SeenRun(ended_at=SEVEN, minutes=minutes, profile_w=course)


def test_only_the_quiet_end_may_be_missing():
    (eco,) = [p for p in DEVICE_TYPES["dishwasher"] if p.id == "eco"]
    course = lambda m: eco.profile_w[int(m // 30)]  # noqa: E731
    assert all(run_of(m, course).may_be(eco) for m in (175, 180, 210, 240))
    # stopped before the second heating
    assert not run_of(150, course).may_be(eco)
    assert not run_of(165, lambda m: 1.2 * course(m)).is_whole(eco)
    # the last step of the grid is not full, and nothing is quiet about it
    flat = Program(id="flat", profile_w=[100], step_min=61)
    assert not run_of(47, lambda m: 100).may_be(flat)
    # nobody has said when it draws, or it is quiet all the time
    gentle = Program(id="gentle", duration_min=240, energy_wh=80)
    assert not run_of(30, lambda m: 160).may_be(gentle)
    hum = Program(id="hum", profile_w=[20] * 8, step_min=30, origin="typical")
    assert not run_of(30, lambda m: 160).may_be(hum)


SHORT_ECO = {"id": "eco", "origin": "typical", "step_min": 30}
SHORT_ECO |= {"profile_w": [900, 700, 20, 10]}
PAUSED = [(30, 1700), (30, 100), (90, 60), (15, 700), (10, 1), (15, 1000)]


@pytest.mark.parametrize(
    ("more", "hot", "minutes"),
    [
        ({}, PAUSED, 185),
        ({"programs": [SHORT_ECO]}, [(30, 1600), (20, 700), (10, 1), (15, 1000)], 74),
    ],
)
def test_a_pause_before_the_last_heating_is_no_end(tmp_path, more, hot, minutes):
    house = House(tmp_path, [{"type": "dishwasher"} | more])
    house.now = YESTERDAY
    house.announce("dishwasher", program="eco")
    until = YESTERDAY + (25 + minutes) * MINUTE
    play(house, "dishwasher", [(25, 1), *hot], YESTERDAY, until=until)
    runs = [n for n in house.registry.program_needs(house.now) if n.actual_start]
    assert [n.state for n in runs] == [State.RUNNING]
