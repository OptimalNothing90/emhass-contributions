"""A1: one registry for every need, with the machines of a household on top."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from flexd.config import DeadlineRule, DeviceDefinition
from tests.parts import load_config
from flexd.device_view import DeviceView
from flexd.devices import DeviceManager, past_instant
from flexd.errors import Conflict, Unknown
from flexd.localtime import (
    NoSuchTime,
    RuleConflict,
    latest_start,
    next_local,
    quiet_blocks,
    rule_times,
)
from flexd.needs import Program, State
from flexd.registry import OwnershipError, Registry, RegistryFull
from tests.conftest import make_demand
from tests.parts import actions, create_app
from tests.test_scheduler import FakeDriver, FakeView, make_scheduler

TZ = ZoneInfo("Europe/Berlin")
MONDAY = datetime(2026, 7, 6, 7, 0, tzinfo=TZ)

YAML = """
timezone: Europe/Berlin
devices:
  - id: dishwasher
    name: Dishwasher
    programs:
      - {id: eco, profile_w: [2100, 600, 100, 100, 100, 100, 2100, 50], step_min: 15}
      - {id: quick, energy_wh: 900, duration_min: 60, peak_w: 2200}
    deadline_rules:
      - {if_started_between: "06:00-12:00", finish_by: "15:00"}
      - {if_started_between: "12:00-06:00", finish_by: "06:30", not_before: "21:30"}
  - id: dryer
    programs: [{energy_wh: 2000, duration_min: 120}]
    deadline_rules: [{if_started_between: "00:00-00:00", finish_by: "18:00"}]
    quiet: ["22:00-06:00"]
"""
for n in range(6):
    YAML += (
        f"  - id: machine-{n}\n    programs: [{{energy_wh: 500, duration_min: 90}}]\n"
    )


class Home:
    """flexd with its data directory; restart() is a new process on the same files."""

    def __init__(self, tmp_path, now=MONDAY, text=YAML):
        self.path, self.now = tmp_path, now
        config = tmp_path / "flexd.yaml"
        config.write_text(text, encoding="utf-8")
        self.cfg = load_config(config)
        self.restart()

    def restart(self):
        self.registry = Registry(
            self.path / "demands.json", max_demands=self.cfg.max_demands
        )
        self.devices = DeviceManager(
            self.cfg.devices,
            tz=self.cfg.timezone,
            registry=self.registry,
            path=self.path / "devices.json",
        )
        self.device_view = DeviceView(self.devices)

    def needs(self, **kw):
        parts = {"registry": self.registry, "view": None, "scheduler": None}
        all_of_it = actions(**parts, devices=self.devices, clock=lambda: self.now)
        return all_of_it.list_needs(**kw)

    def at(self, hour, minute=0, day=6):
        self.now = datetime(2026, 7, day, hour, minute, tzinfo=TZ)
        return self

    def announce(self, device="dishwasher", **kw):
        return self.devices.announce(device, source="home", now=self.now, **kw)[0]

    def running(self, target="dishwasher", **kw):
        if since := kw.get("started_at"):
            kw["started_at"] = past_instant(since, "started_at", self.now)
        return self.devices.running(target, source="home", now=self.now, **kw)

    def view(self, target="dishwasher"):
        return self.device_view.newest(target, self.now)


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


def berlin(at: datetime) -> str:
    return at.astimezone(TZ).isoformat()


# -- announce -----------------------------------------------------------------------------


def test_loaded_in_the_evening_for_breakfast(home):
    need = home.at(21).announce()
    assert berlin(need.ready_by) == "2026-07-07T06:30:00+02:00"
    assert berlin(need.not_before) == "2026-07-06T21:30:00+02:00"
    assert berlin(need.latest_start) == "2026-07-07T04:30:00+02:00"
    view = home.view()
    assert (view["state"], view["start_at"], view["estimate"]) == ("open", None, False)
    assert view["latest_start"] == "2026-07-07T04:30:00+02:00"
    assert view["reason"] and view["requirement"]["program"] == "eco"


def test_a_rules_start_that_has_passed_binds_no_more(home):
    assert home.at(22).announce().not_before is None
    # after midnight the evening before counts, not the one to come
    home.devices.cancel("dishwasher", now=home.now)
    assert home.at(1, day=7).announce().not_before is None


def test_pressing_twice_changes_nothing(home):
    first = home.announce()
    stored = (home.path / "demands.json").read_bytes()
    home.now += timedelta(minutes=5)
    again = home.devices.announce("dishwasher", source="other", now=home.now)
    assert again == (first, "unchanged")
    assert (home.path / "demands.json").read_bytes() == stored


def test_pressing_twice_at_the_same_moment_is_one_need(home):
    with ThreadPoolExecutor(8) as pool:
        needs = list(pool.map(lambda _: home.announce().id, range(16)))
    assert len(set(needs)) == 1
    assert len(home.registry.program_needs(home.now)) == 1


def test_a_new_need_after_the_last_one_has_ended_gets_its_own_id(home):
    first = home.announce()
    home.devices.done("dishwasher", now=home.now)
    second = home.announce()
    assert first.id != second.id and second.is_live


def test_the_need_keeps_the_program_it_was_announced_with(home):
    need = home.announce()
    home.cfg.devices[0].programs[0].profile_w[0] = 1
    home.restart()
    (stored,) = home.registry.program_needs(home.now)
    assert stored.program.profile_w[0] == need.program.profile_w[0] == 2100


@pytest.mark.parametrize(
    "request_, error, words",
    [
        ({"device": "toaster"}, Unknown, "unknown device"),
        ({"program": "turbo"}, Unknown, "no program 'turbo'"),
        ({"device": "machine-0"}, ValueError, "no deadline rule"),
        ({"ready_by": "6.30"}, ValueError, "must be HH:MM"),
        ({"ready_by": "2026-07-06T15:00:00"}, ValueError, "no timezone"),
        ({"ready_by": "2026-08-06T15:00:00Z"}, ValueError, "7 days"),
        ({"ready_by": "0001-01-01T00:00:00+01:00"}, ValueError, "out of range"),
        (
            {"not_before": "13:30", "ready_by": "15:00"},
            ValueError,
            "does not fit between",
        ),
    ],
)
def test_announcements_that_cannot_be_kept_are_refused(home, request_, error, words):
    with pytest.raises(error, match=words):
        home.announce(**request_)
    assert home.registry.program_needs(home.now) == []


def test_the_limit_counts_needs_not_devices(home):
    home.registry._max_demands = 2
    home.registry.upsert(
        make_demand(
            id="car",
            deadline=MONDAY + timedelta(hours=9),
            expires_at=MONDAY + timedelta(hours=9),
        ),
        now=MONDAY,
    )
    home.announce()
    with pytest.raises(RegistryFull):
        home.announce("dryer")
    with pytest.raises(RegistryFull):
        home.registry.upsert(make_demand(id="pump"), now=MONDAY)
    assert home.running("dryer").state is State.RUNNING  # reality has no limit


# -- the last possible start -------------------------------------------------------------------


@pytest.mark.parametrize(
    "evening, latest",
    [
        ("2027-03-27T21:00:00+01:00", "2027-03-28T01:30:00+01:00"),
        # 02:30 comes twice that night; four real hours before 06:30 it is the second one
        ("2026-10-24T21:00:00+02:00", "2026-10-25T02:30:00+01:00"),
    ],
)
def test_latest_start_counts_real_hours_over_a_clock_change(tmp_path, evening, latest):
    text = """
timezone: Europe/Berlin
devices:
  - id: washer
    programs: [{energy_wh: 1000, duration_min: 240}]
"""
    home = Home(tmp_path, now=datetime.fromisoformat(evening), text=text)
    need = home.announce("washer", ready_by="06:30")
    assert berlin(need.latest_start) == latest
    assert need.ready_by - need.latest_start == timedelta(hours=4)


def test_a_time_the_clock_skips_is_refused_and_a_repeated_one_found():
    evening = datetime(2026, 3, 28, 21, 0, tzinfo=TZ)
    with pytest.raises(NoSuchTime, match="02:30 does not exist on 2026-03-29"):
        next_local("02:30", evening, TZ)
    after = datetime(2026, 3, 29, 4, 0, tzinfo=TZ)
    assert berlin(next_local("02:30", after, TZ)) == "2026-03-30T02:30:00+02:00"
    first_pass = datetime(2026, 10, 25, 2, 45, tzinfo=TZ, fold=0)
    assert berlin(next_local("02:30", first_pass, TZ)) == "2026-10-25T02:30:00+01:00"


def test_quiet_window_over_midnight(home):
    need = home.at(18).announce("dryer", ready_by="07:30")
    assert berlin(need.latest_start) == "2026-07-06T20:00:00+02:00"
    home.devices.cancel("dryer", now=home.now)
    need = home.announce("dryer", ready_by="08:30")
    assert berlin(need.latest_start) == "2026-07-07T06:30:00+02:00"
    home.devices.cancel("dryer", now=home.now)
    with pytest.raises(ValueError, match="outside the quiet windows"):
        home.announce("dryer", not_before="21:00", ready_by="07:30")


def test_quiet_blocks_cover_both_readings_of_a_changed_hour():
    since = datetime(2026, 10, 24, 20, 0, tzinfo=TZ).astimezone(timezone.utc)
    (block,) = quiet_blocks(["22:00-02:30"], TZ, since, since + timedelta(hours=10))
    assert block[1] - block[0] == timedelta(hours=5, minutes=30)
    start = latest_start(since + timedelta(hours=10), timedelta(hours=9), [block])
    assert start == block[0] - timedelta(hours=9)


@pytest.mark.parametrize("window", ["22:00-02:30", "02:15-03:00"])
def test_quiet_window_that_ends_in_the_skipped_hour(window):
    since = datetime(2026, 3, 28, 20, 0, tzinfo=TZ).astimezone(timezone.utc)
    (block,) = quiet_blocks([window], TZ, since, since + timedelta(hours=10))
    assert block[0] < block[1]
    # quiet until the clock shows 02:30 or later: after the jump that is 03:30
    if window == "22:00-02:30":
        assert berlin(block[1]) == "2026-03-29T03:30:00+02:00"


def test_rules_around_bracket_edges():
    def at(day, hour, minute=0):
        return datetime(2026, 3, day, hour, minute, tzinfo=TZ)

    def times(bracket, not_before, finish, now):
        rule = DeadlineRule(
            if_started_between=bracket, not_before=not_before, finish_by=finish
        )
        opens, ends = rule_times(rule, now, TZ)
        return opens and berlin(opens)[:16], berlin(ends)[:16]

    evening = ("20:00-06:00", "21:30", "06:30")
    assert times(*evening, at(10, 21)) == ("2026-03-10T21:30", "2026-03-11T06:30")
    assert times(*evening, at(10, 22)) == (None, "2026-03-11T06:30")
    assert times(*evening, at(11, 1)) == (None, "2026-03-11T06:30")
    # the bracket begins in the hour the clock skips that night
    morning = ("02:30-06:00", "04:00", "06:30")
    assert times(*morning, at(29, 3, 15)) == ("2026-03-29T04:00", "2026-03-29T06:30")
    with pytest.raises(RuleConflict):
        times("20:00-06:00", "07:00", "06:30", at(10, 21))


# -- the life of a need ------------------------------------------------------------------------


def test_missed_between_two_cycles_and_while_flexd_is_down(home):
    home.announce(ready_by="15:00")  # two hours: 13:00 is the last start
    assert home.at(13).view()["state"] == "open"
    home.now += timedelta(minutes=1, seconds=1)
    view = home.view()  # no cycle, no EMHASS
    assert view["state"] == "missed" and view["start_at"] is None
    assert "started now it would be ready at 2026-07-06T15:01:01" in view["reason"]
    home.at(8)
    assert home.view()["state"] == "open"  # reading wrote nothing down
    home.at(14).restart()
    assert home.view()["state"] == "missed"


def test_too_late_when_announced(home):
    """05:00 for 06:30 with a two hour program: said at once, and said once."""
    need = home.at(5).announce(ready_by="06:30")
    assert need.state is State.MISSED
    assert home.announce(ready_by="06:30").id == need.id
    assert home.running().id == need.id  # started anyway
    assert home.view()["misses_ready_by"] is True


def test_a_report_after_missed_wins(home):
    need = home.announce()
    run = home.at(14).running()
    assert run.id == need.id and run.state is State.RUNNING
    view = home.view()
    assert view["ready_at"] == "2026-07-06T16:00:00+02:00"
    assert view["misses_ready_by"] is True and "after" in view["reason"]


def test_set_keeps_its_place_and_says_that_nobody_reported(home):
    home.announce()
    home.devices.set("dishwasher", start="10:00", now=home.now)
    view = home.view()
    assert (view["state"], view["start_at"]) == ("set", "2026-07-06T10:00:00+02:00")
    assert view["ready_at"] == "2026-07-06T12:00:00+02:00"
    view = home.at(10, 30).view()
    assert (view["state"], view["execution_unknown"]) == ("set", True)
    view = home.at(12).view()
    assert (view["state"], view["execution_unknown"]) == ("unconfirmed", True)
    # it had started, twenty minutes late: the report still finds its run
    run = home.at(12, 5).running(started_at="2026-07-06T10:20:00+02:00")
    assert run.state is State.RUNNING and not run.execution_unknown
    assert berlin(run.chosen_start) == "2026-07-06T10:00:00+02:00"
    assert berlin(run.end) == "2026-07-06T12:20:00+02:00"


def test_running_is_accepted_in_every_state_and_only_once(home):
    first = home.running()  # nobody announced it
    assert first.state is State.RUNNING and first.chosen_start == first.actual_start
    home.now += timedelta(minutes=10)
    assert home.running() == first
    home.devices.cancel("dishwasher", now=home.now)
    second = home.running()
    assert second.id != first.id
    home.at(23)
    assert (
        home.view()["state"] == "probably-done"
    )  # the duration is the longest it takes
    third = home.running()
    assert third.id != second.id


def test_the_same_report_again_is_the_same_run(home):
    """A client that repeats itself, also after the program's time is up."""
    began = "2026-07-06T07:00:00+02:00"
    first = home.running(started_at=began)
    home.at(9, 1)
    assert home.running(started_at=began).id == first.id
    assert home.running(first.id, started_at=began).id == first.id
    assert home.running().id == first.id  # the plain call has no time to compare
    assert home.view()["state"] == "running"  # it takes longer than its program
    home.at(10, 20)
    assert home.running().id != first.id


def test_after_done_a_report_is_a_new_run(home):
    first = home.running()
    home.devices.done(first.id, now=home.now + timedelta(minutes=50))
    home.now += timedelta(minutes=55)
    assert home.running(first.id).id != first.id


def test_a_report_from_an_earlier_run_does_not_end_this_one(home):
    home.at(20).announce()
    home.running()
    with pytest.raises(ValueError, match="earlier run"):
        home.running(started_at="2026-07-06T08:00:00+02:00")
    assert home.view()["state"] == "running"


def test_a_device_never_has_two_live_needs(home):
    old = home.announce(ready_by="15:00")
    home.at(16)
    new = home.announce()
    assert old.id != new.id
    with pytest.raises(Conflict, match=f"{new.id} is the one to set"):
        home.devices.set(old.id, start="22:00", now=home.now)
    assert home.running(old.id).id == new.id  # the machine has one run
    assert len(home.needs()) == 1


def test_missed_does_not_block_a_need_that_fits(home):
    home.at(14)
    missed = home.announce(ready_by="15:00")
    assert missed.state is State.MISSED
    assert home.announce(ready_by="15:00").id == missed.id
    need = home.announce(program="quick", ready_by="20:00")
    assert need.state is State.OPEN and need.not_before is None


def test_ids_of_runs_devices_and_demands_do_not_meet(tmp_path):
    text = "devices:\n"
    for name in ("washer", "washer-1", "washer-2"):
        text += f"  - {{id: {name}, programs: [{{energy_wh: 1, duration_min: 60}}]}}\n"
    home = Home(tmp_path, text=text)
    home.registry.upsert(make_demand(id="washer-3"), now=MONDAY)
    need = home.announce("washer", ready_by="20:00")
    assert need.id not in ("washer-1", "washer-2", "washer-3")
    with pytest.raises(OwnershipError):
        home.registry.upsert(make_demand(id=need.id), now=MONDAY)


def test_report_on_a_run_from_last_week(home):
    need = home.announce()
    home.devices.set(need.id, start="10:00", now=home.now)
    home.now += timedelta(days=8)
    home.restart()
    assert home.needs(ended=True) == []
    with pytest.raises(Unknown):
        home.running(need.id)
    assert home.running().id != need.id


def test_running_without_a_rule_for_ready_by(home):
    run = home.running("machine-0")
    assert run.ready_by == run.end and not run.misses_ready_by


def test_what_has_ended_stays_ended(home):
    need = home.announce()
    done = home.devices.done(need.id, now=home.now)
    assert home.devices.done(need.id, now=home.now + timedelta(hours=1)) == done
    for action in (
        lambda: home.devices.cancel(need.id, now=home.now),
        lambda: home.devices.set(need.id, start="10:00", now=home.now),
    ):
        with pytest.raises(Conflict):
            action()
    with pytest.raises(Unknown):
        home.devices.done("dryer", now=home.now)
    with pytest.raises(Unknown):
        home.devices.done("nobody", now=home.now)


@pytest.mark.parametrize(
    "start, words",
    [("2026-07-06T06:30:00+02:00", "has passed"), ("2026-09-06T06:30:00Z", "7 days")],
)
def test_starts_that_cannot_be_set(home, start, words):
    home.announce()
    with pytest.raises(ValueError, match=words):
        home.devices.set("dishwasher", start=start, now=home.now)
    with pytest.raises(ValueError, match="future"):
        home.running(started_at="2026-07-06T09:00:00+02:00")


def test_eight_devices_in_all_states_before_and_after_a_restart(home):
    later = "2026-07-06T20:00:00+02:00"
    ids = ["dishwasher", "dryer", *(f"machine-{n}" for n in range(6))]
    for device in ids:
        soon = "2026-07-06T09:30:00+02:00" if device == "machine-0" else later
        home.announce(device, ready_by=soon)
    home.devices.set("dryer", start="13:00", now=home.now)
    home.devices.set("machine-1", start="08:00", now=home.now)
    home.running("machine-2")
    home.devices.done("machine-3", now=home.now)
    home.devices.cancel("machine-4", now=home.now)
    home.at(8, 10)
    want = ["open", "set", "missed", "set", "running", "done", "cancelled", "open"]
    for _ in range(2):
        views = [home.view(device) for device in ids]
        assert [v["state"] for v in views] == want
        assert [v["execution_unknown"] for v in views].index(True) == 3
        live = home.needs()
        assert {n["device"] for n in live} == {ids[i] for i in (0, 1, 3, 4, 7)}
        assert len(home.needs(ended=True)) == 8
        home.restart()


def test_ended_needs_are_forgotten_after_a_week(home):
    home.announce()
    home.devices.done("dishwasher", now=home.now)
    home.registry.sweep(now=home.now + timedelta(days=6))
    assert len(home.registry.program_needs(home.now)) == 1
    home.registry.sweep(now=home.now + timedelta(days=8))
    assert home.registry.program_needs(home.now) == []


# -- one registry ---------------------------------------------------------------------------------


def test_generation_is_new_whenever_something_else_can_be_planned(home):
    seen = [home.registry.snapshot(home.now).generation]

    def raised() -> bool:
        seen.append(home.registry.snapshot(home.now).generation)
        return seen[-1] > seen[-2]

    car = make_demand(
        id="car",
        deadline=MONDAY + timedelta(hours=9),
        expires_at=MONDAY + timedelta(hours=9),
    )
    revision = home.registry.upsert(car, now=MONDAY).revision
    assert raised()
    home.registry.refresh("car", source="loxone", now=MONDAY)
    home.registry.upsert(car, now=MONDAY)
    assert not raised()
    less = car.model_copy(update={"energy_target_wh": 500})
    assert home.registry.upsert(less, now=MONDAY).revision == revision
    assert raised()  # what `revision` cannot tell
    home.announce()
    assert raised()
    home.announce()
    assert not raised()
    home.devices.set("dishwasher", start="10:00", now=home.now)
    assert raised()
    home.at(10, 5)
    assert home.view()["execution_unknown"] is True
    assert not raised()  # its place is the same
    home.running()
    assert raised()
    home.running()
    assert not raised()
    # by the clock alone, seen by whoever looks first, without a cycle or a sweep
    home.at(12, 5)
    assert raised()
    home.devices.done("dishwasher", now=home.now)
    assert not raised()
    home.at(16)
    assert raised()  # the car's time is over
    home.registry.sweep(now=home.now)
    assert not raised()
    home.restart()
    assert raised()  # flexd cannot know what a solver had seen before


def test_one_answer_shows_one_moment(home):
    shot = home.registry.snapshot(home.now)
    home.announce()
    later = home.registry.snapshot(home.now)
    assert (len(shot.programs), len(later.programs)) == (0, 1)
    assert later.generation > shot.generation


def test_a_file_from_before_and_a_broken_entry(home):
    home.announce()
    car = make_demand(id="car", expires_at=datetime(2027, 1, 1, tzinfo=TZ))
    home.registry.upsert(car, now=MONDAY)
    path = home.path / "demands.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["program_needs"].append({"id": "x"})
    timeless = {**raw["program_needs"][0], "id": "dishwasher-99", "state": "set"}
    raw["program_needs"].append(timeless)
    path.write_text(json.dumps(raw), encoding="utf-8")
    home.restart()
    assert len(home.registry.program_needs(home.now)) == 1
    for key in ("program_needs", "generation"):
        del raw[key]
    path.write_text(json.dumps(raw), encoding="utf-8")
    home.restart()
    assert home.registry.program_needs(home.now) == []
    assert [d.id for d in home.registry.list_active(now=MONDAY)] == ["car"]


def test_a_skipped_time_is_over_once_the_clock_has_jumped():
    """At 03:05 the 02:30 that never was lies behind: tomorrow's is meant."""
    just_after = datetime(2027, 3, 28, 3, 5, tzinfo=TZ)
    found = next_local("02:30", just_after, TZ)
    assert found == datetime(2027, 3, 29, 2, 30, tzinfo=TZ)
    with pytest.raises(NoSuchTime):
        next_local("02:30", datetime(2027, 3, 28, 1, 59, tzinfo=TZ), TZ)


# -- REST and plain text ----------------------------------------------------------------------------


@pytest.fixture
def client(home):
    view = FakeView()
    app = create_app(
        registry=home.registry,
        view=view,
        scheduler=make_scheduler(home.registry, FakeDriver(), view),
        devices=home.devices,
        clock=lambda: home.now,
    )
    return TestClient(app)


def test_rest_from_loading_to_done(client, home):
    home.registry.upsert(
        make_demand(
            id="car",
            deadline=MONDAY + timedelta(hours=9),
            expires_at=MONDAY + timedelta(hours=9),
        ),
        now=MONDAY,
    )
    url = "/api/v1/devices/dishwasher/announce"
    first = client.post(url, json={"source": "agent"})
    again = client.post(url, json={"source": "agent"})
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json() == first.json() | {"announced": "unchanged"}
    need = f"/api/v1/needs/{first.json()['id']}"
    taken = client.post(f"{need}/set", json={"start": "10:00"}).json()
    assert taken["start_at"] == "2026-07-06T10:00:00+02:00"
    kinds = [n["requirement"]["kind"] for n in client.get("/api/v1/needs").json()]
    assert kinds == ["program", "energy"]
    body = {"source": "plug", "started_at": "2026-07-06T06:55:00+02:00"}
    run = client.post(f"{need}/running", json=body).json()
    assert run["ready_at"] == "2026-07-06T08:55:00+02:00"
    assert client.post(f"{need}/done").json()["state"] == "done"
    assert client.post(f"{need}/cancel").status_code == 409
    listed = client.get("/api/v1/devices").json()
    assert len(listed) == 8 and listed[0]["need"]["state"] == "done"
    assert listed[1]["need"] is None and listed[0]["programs"] == ["eco", "quick"]


@pytest.mark.parametrize(
    "path, body, status",
    [
        ("devices/toaster/announce", {"source": "a"}, 404),
        ("devices/machine-0/announce", {"source": "a"}, 422),
        ("devices/dishwasher/announce", {}, 422),
        ("devices/dishwasher/announce", {"source": "a", "redy_by": "06:30"}, 422),
        ("needs/dishwasher/set", {"start": "10:00"}, 404),
        ("needs/nobody/running", {"source": "a"}, 404),
    ],
)
def test_rest_refusals(client, path, body, status):
    assert client.post(f"/api/v1/{path}", json=body).status_code == status


def test_plain_text(client, home):
    base = "/simple/devices/dishwasher"
    get = lambda what: client.get(f"{base}/{what}").text  # noqa: E731
    assert (get("state"), get("latest_start"), get("start_at_in_min")) == (
        "none",
        "-",
        "-1",
    )
    announced = [client.post(f"{base}/announce?source=loxone") for _ in range(2)]
    assert [(a.status_code, a.text) for a in announced] == [(201, "1"), (200, "1")]
    assert get("latest_start") == "2026-07-06T13:00:00+02:00"
    assert (get("latest_start_in_min"), get("start_at")) == ("360", "-")
    assert client.post(f"{base}/set?start=10:00").text == "1"
    assert (get("state"), get("start_at_in_min")) == ("set", "180")
    home.at(14)
    assert client.post(f"{base}/running?source=loxone").text == "late"
    assert client.post(f"{base}/done").text == "1"
    assert get("state") == "done"
    assert client.get("/simple/devices/toaster/state").status_code == 404
    assert client.get(f"{base}/colour").status_code == 404


# -- config -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "program",
    [
        {},
        {"energy_wh": 1000},
        {"profile_w": [100, 200]},
        {"profile_w": [0, 0], "step_min": 15},
        {"profile_w": [100], "step_min": 15, "energy_wh": 25},
        {"energy_wh": 1000, "duration_min": 1500},
        {"profile_w": [100] * 100, "step_min": 15},
        {"energy_wh": 1000, "duration_min": 60, "peak_w": 900},
        {"profile_w": [float("inf")], "step_min": 15},
    ],
)
def test_program_needs_a_duration_and_one_form(program):
    with pytest.raises(ValidationError):
        Program(**program)


@pytest.mark.parametrize(
    "change, words",
    [
        ({"programs": []}, "at least one"),
        ({"default_program": "turbo"}, "none of"),
        ({"quiet": ["22-06"]}, "must look like"),
        ({"programs": [{"energy_wh": 1, "duration_min": 1}] * 2}, "must differ"),
        ({"profile": 1}, "Extra inputs"),
        (
            {
                "deadline_rules": [
                    {"if_started_between": "06:00-12:00", "finish_by": "15:00"}
                ]
                * 2
            },
            "overlap",
        ),
    ],
)
def test_device_mistakes_stop_flexd_at_start(change, words):
    base = {"id": "washer", "programs": [{"energy_wh": 1000, "duration_min": 60}]}
    with pytest.raises(ValidationError, match=words):
        DeviceDefinition(**{**base, **change})


def test_one_machine_is_not_configured_twice(tmp_path):
    twice = (
        YAML + "standing_demands:\n"
        "  - {id: dryer, nominal_power_w: 1, daily_hours: 1, window: 10:00-12:00}\n"
    )
    with pytest.raises(ValueError, match="planned twice"):
        Home(tmp_path, text=twice)


def test_without_devices_nothing_is_there(tmp_path):
    home = Home(tmp_path, text="{}")
    assert home.device_view.list_devices(home.now) == []


# -- the machines themselves, over REST ---------------------------------------------------------

DRYER = {"name": "Dryer", "programs": [{"energy_wh": 2000, "duration_min": 120}]}


def test_devices_are_saved_changed_and_removed(client, home):
    url = "/api/v1/devices/heat-dryer"
    assert client.put(url, json=DRYER).status_code == 201
    saved = client.put(url, json=DRYER | {"quiet": ["22:00-06:00"]})
    assert saved.status_code == 200
    assert saved.json()["origin"] == "saved"
    assert saved.json()["definition"]["quiet"] == ["22:00-06:00"]
    # the whole definition: what is left out is gone
    assert client.put(url, json=DRYER).json()["definition"]["quiet"] == []
    home.restart()
    listed = {d["id"]: d for d in home.device_view.list_devices(home.now)}
    assert listed["heat-dryer"]["name"] == "Dryer"
    assert listed["dishwasher"]["origin"] == "file"
    assert client.get("/api/v1/device-types").json()["dryer"]["quiet"]


def test_a_device_in_use_stays_and_a_removed_one_is_gone(client):
    url = "/api/v1/devices/heat-dryer"
    client.put(url, json=DRYER)
    body = {"source": "home", "ready_by": "18:00"}
    assert client.post(f"{url}/announce", json=body).status_code == 201
    refused = client.delete(url)
    assert refused.status_code == 409 and "cancel it first" in refused.json()["detail"]
    client.post("/api/v1/needs/heat-dryer/cancel")
    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 404


@pytest.mark.parametrize(
    "device, definition, status, words",
    [
        ("dishwasher", DRYER, 409, "flexd.yaml"),
        ("car", DRYER, 409, "id of a demand"),
        ("new", {}, 422, "programs: give at least one"),
        ("new", {"type": "toaster"}, 422, "type"),
        ("new", {"type": []}, 422, "type"),
        ("new", DRYER | {"id": "other"}, 422, "id cannot change"),
        ("New One", DRYER, 422, "id"),
    ],
)
def test_devices_that_cannot_be_saved(client, home, device, definition, status, words):
    home.registry.upsert(
        make_demand(
            id="car",
            deadline=MONDAY + timedelta(hours=9),
            expires_at=MONDAY + timedelta(hours=9),
        ),
        now=MONDAY,
    )
    answer = client.put(f"/api/v1/devices/{device}", json=definition)
    assert answer.status_code == status and words in answer.json()["detail"]


def test_the_file_counts_when_both_describe_a_device(tmp_path):
    saved = [{"id": "dishwasher", "name": "Old", "programs": DRYER["programs"]}]
    (tmp_path / "devices.json").write_text(json.dumps(saved), "utf-8")
    home = Home(tmp_path)
    (found,) = [
        d for d in home.device_view.list_devices(home.now) if d["id"] == "dishwasher"
    ]
    assert (found["name"], found["origin"]) == ("Dishwasher", "file")


def test_a_removed_machine_has_no_runs_that_come_back(client, home):
    url = "/api/v1/devices/heat-dryer"
    client.put(url, json=DRYER)
    late = client.post(f"{url}/announce", json={"source": "home", "ready_by": "08:00"})
    assert late.json()["state"] == "missed"
    client.delete(url)
    run = f"/api/v1/needs/{late.json()['id']}"
    assert client.post(f"{run}/set", json={"start": "now"}).status_code == 404
    assert client.post(f"{run}/running", json={"source": "home"}).status_code == 404


def test_one_id_is_one_thing(client, home):
    need = client.post(
        "/api/v1/devices/dishwasher/announce", json={"source": "home"}
    ).json()["id"]
    taken = client.put(f"/api/v1/devices/{need}", json=DRYER)
    assert taken.status_code == 409 and "a run" in taken.json()["detail"]
    client.put("/api/v1/devices/heat-dryer", json=DRYER)
    demand = {
        "id": "heat-dryer",
        "source": "home",
        "energy_target_wh": 1000,
        "nominal_power_w": 1000,
        "deadline": (MONDAY + timedelta(hours=5)).isoformat(),
        "expires_at": (MONDAY + timedelta(hours=6)).isoformat(),
    }
    refused = client.post("/api/v1/demands", json=demand)
    assert refused.status_code == 409 and "announce it" in refused.json()["detail"]


def test_ids_of_the_file_win_over_saved_ones(tmp_path):
    pool = "standing_demands: [{id: pool, nominal_power_w: 1, daily_hours: 1, "
    pool += "window: '10:00-12:00'}]\n"
    file = tmp_path / "flexd.yaml"
    file.write_text(pool, "utf-8")
    cfg = load_config(file)
    saved = [{"id": name, "programs": DRYER["programs"]} for name in ("pool", "own")]
    (tmp_path / "devices.json").write_text(json.dumps(saved), "utf-8")
    cfg.data_dir = tmp_path
    from flexd.main import Flexd

    devices = Flexd(cfg, FakeDriver()).actions
    assert [d["id"] for d in devices.list_devices()] == ["own"]
    with pytest.raises(Conflict):
        devices.save_device("pool", DRYER)


@pytest.mark.parametrize(
    "damaged, found",
    [
        ("{}", ["good"]),
        ("[", ["good"]),
        ('[{"id": "a"}, {"id": "b", "type": "dryer"}]', ["b"]),
        ('[{"type": "dryer"}, {"type": "dryer"}]', ["good"]),
    ],
)
def test_a_damaged_list_of_machines(tmp_path, damaged, found):
    good = [{"id": "good", "programs": DRYER["programs"]}]
    (tmp_path / "devices.json.bak").write_text(json.dumps(good), "utf-8")
    (tmp_path / "devices.json").write_text(damaged, "utf-8")
    listed = Home(tmp_path).device_view.list_devices(MONDAY)
    assert [d["id"] for d in listed if d["origin"] == "saved"] == found
