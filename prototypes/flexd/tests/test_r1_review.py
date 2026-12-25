"""Found in the review of all of flexd before 0.2.0 (docs/roadmap/R1-release-check.md)."""

import json
import logging
import tracemalloc
from datetime import datetime, timedelta

import pytest
import respx
from fastapi.testclient import TestClient

from flexd.errors import Invalid
from flexd.registry import MAX_ENDED
from flexd.runtime_params import StaleInputs
from flexd.transports.evcc_optimizer import Battery, goal_task
from tests.conftest import make_demand
from tests.house import HORIZON, SEVEN, House, device
from tests.test_joint import HOUR, local, pump

HOUR_LONG = [device(n, [1000] * 4) for n in ("a", "b", "c")]


def cheap_first(house):
    house.extra = {
        "pv_power_forecast": [0.0] * HORIZON,
        "load_cost_forecast": [0.1 + 0.001 * k for k in range(HORIZON)],
    }


def test_a_course_until_the_year_9999_costs_no_memory(tmp_path):
    house = House(tmp_path, [])
    far = datetime.fromisoformat("9999-01-01T00:00:00+00:00")
    demand = make_demand(
        window_start=SEVEN,
        deadline=far,
        expires_at=SEVEN + HOUR,
        course_w=[1000],
        nominal_power_w=1000,
        energy_target_wh=1000,
    )
    house.registry.upsert(demand, now=SEVEN)
    tracemalloc.start()
    assert house.cycle() == "ok"
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 50_000_000


# -- the delay to set is a start like every other ---------------------------------------------


def test_a_delay_leaves_the_washing_its_time(tmp_path):
    house = House(tmp_path, HOUR_LONG)
    cheap_first(house)
    house.announce("a", ready_by="20:00")
    house.announce("b", ready_by="20:00", after="a")
    house.cycle()
    assert house.start("b") == local(8, 15)
    assert house.actions.need("b", delay_step_min=60)["delay_min"] == 120
    assert house.actions.need("b", delay_step_min=15)["delay_min"] == 75
    # and the washer must not slip into the dryer's time
    assert house.actions.need("a", delay_step_min=60)["delay_min"] == 0


def test_a_delay_keeps_machines_apart(tmp_path):
    group = {"id": "tap", "one_at_a_time": True, "members": ["a", "b"]}
    house = House(tmp_path, HOUR_LONG, power_groups=[group])
    cheap_first(house)
    house.report("running", "a", source="home")
    house.at(7, 20)
    house.announce("b", ready_by="20:00")
    house.cycle()
    assert house.start("b") == local(8)
    assert house.actions.need("b", delay_step_min=30)["delay_min"] == 60


# -- a plan EMHASS had to bend ------------------------------------------------------------------


def test_a_pump_in_two_pieces_is_refused_without_a_machine_too(tmp_path):
    house = House(tmp_path, [])
    pump(house, interruptible=False, energy_target_wh=1000)
    house.solver.status = "Optimal (Relaxed)"

    def split(records):
        for k, rec in enumerate(records):
            rec["P_deferrable0"] = 2000.0 if k in (0, 4) else 0.0
        return records

    house.solver.spoil = split
    assert house.cycle() == "rejected"
    assert "one block" in house.scheduler.last_reason
    house.solver.spoil = lambda records: records
    assert house.cycle() == "ok"


def test_a_fixed_load_may_bend_as_emhass_likes(tmp_path):
    from tests.house import fixed_load

    house = House(tmp_path, [], **fixed_load())
    pump(house)
    house.solver.status = "Optimal (Relaxed)"

    def bend(records):
        records[20]["P_deferrable0"] = 700.0
        return records

    house.solver.spoil = bend
    assert house.cycle() == "ok"


# -- meters ----------------------------------------------------------------------------------


def readings(house, *pairs):
    for minute, watts in pairs:
        house.now = SEVEN + timedelta(minutes=minute)
        house.actions.reading("a", watts)


def test_a_run_that_is_over_at_once_was_one(tmp_path):
    house = House(tmp_path, HOUR_LONG)
    house.announce("a", ready_by="20:00")
    readings(house, (0, 0), (30, 1000), (31, 0), (52, 0))
    need = house.view_of("a")
    assert need["state"] == "done"
    assert need["actual_start"] == local(7, 30).isoformat()


def test_a_new_machine_does_not_get_the_run_of_the_one_before(tmp_path):
    house = House(tmp_path, [])
    client = house.actions
    client.save_device("a", {"type": "washing-machine"})
    readings(house, (0, 0), (30, 2000), (50, 2000), (60, 0))
    client.done("a")
    client.remove_device("a")
    client.save_device("a", {"type": "dryer"})
    house.now += 2 * HOUR
    client.tick()
    (a,) = client.list_devices()
    assert not a.get("learned")


# -- standing demands ------------------------------------------------------------------------

BOILER = {"id": "boiler", "nominal_power_w": 1000, "daily_hours": 4}


def boiler(tmp_path):
    window = {"window": "06:00-22:00"}
    house = House(tmp_path, HOUR_LONG, standing_demands=[BOILER | window])
    assert house.cycle() == "ok"
    return house


def test_an_absurd_reading_is_refused_and_an_old_one_stops_nobody(tmp_path):
    house = boiler(tmp_path)
    with pytest.raises(Invalid, match="out of range"):
        house.actions.correct("boiler", "config", remaining_wh=1.1e9, power_w=1000)
    ledger = tmp_path / "standing_ledger.json"
    text = json.loads(ledger.read_text("utf-8"))
    for entry in text.values():
        entry["day_target_override_h"] = 1.1e6
    ledger.write_text(json.dumps(text), "utf-8")
    house.restart()
    house.announce("a", ready_by="20:00")
    assert house.cycle() == "ok" and house.start("a")


def test_what_ran_before_the_reading_is_not_taken_off_twice(tmp_path):
    house = boiler(tmp_path)
    house.at(7, 10)
    house.actions.correct("boiler", "config", remaining_wh=1000, power_w=1000)
    house.cycle()
    left = house.registry.get("boiler").energy_target_wh
    # until the plan begins at 07:15 it goes on, and that is not asked for again
    assert left == pytest.approx(1000 - 1000 * 5 / 60, abs=1)


# -- what is confirmed is kept ------------------------------------------------------------------


def test_a_full_disk_confirms_nothing(tmp_path, monkeypatch):
    house = House(tmp_path, HOUR_LONG)

    def full(*_, **__):
        raise OSError("no space left on device")

    with monkeypatch.context() as patch:
        patch.setattr("flexd.registry.write_json", full)
        for _ in range(2):  # the second time it is not "known already"
            with pytest.raises(OSError):
                house.announce("a", ready_by="20:00")
    assert house.view_of("a") is None
    house.announce("a", ready_by="20:00")
    house.restart()
    assert house.view_of("a")["state"] == "open"


def test_a_demand_that_could_not_be_removed_keeps_its_topics(tmp_path, monkeypatch):
    house = House(tmp_path, [])
    house.registry.upsert(make_demand(id="car", source="car"), now=SEVEN)

    def full(*_, **__):
        raise OSError("no space left on device")

    with monkeypatch.context() as patch:
        patch.setattr("flexd.registry.write_json", full)
        with pytest.raises(OSError):
            house.registry.delete("car", source="car")
    assert house.registry.get("car") and not house.registry.pending_clear_ids()


def test_a_day_of_forced_charging_before_a_goal_is_one_closed_window():
    edges = [SEVEN + k * timedelta(minutes=15) for k in range(131)]
    car = Battery(
        s_min=0, s_max=60000, s_initial=0, c_min=1400, c_max=11000, d_max=0,
        p_demand=[2750.0] * 120 + [0.0] * 10, s_goal=[0.0] * 129 + [340000.0],
    )  # fmt: skip
    assert goal_task(car, edges, 1.0)["quiet"] == [(edges[0], edges[120])]


def test_a_plan_that_cannot_be_written_still_counts(tmp_path, monkeypatch, caplog):
    def full(*_, **__):
        raise OSError("no space left on device")

    house = House(tmp_path, HOUR_LONG)
    house.announce("a", ready_by="20:00")
    monkeypatch.setattr("flexd.plan_view.write_json", full)
    assert house.cycle() == "ok"
    assert house.start("a") and "cannot be kept" in caplog.text


def test_runs_that_are_over_do_not_pile_up(tmp_path):
    house = House(tmp_path, HOUR_LONG)
    for k in range(MAX_ENDED + 5):
        house.now = SEVEN + timedelta(seconds=k)
        house.report("running", "a", source="home")
        house.report("done", "a")
    # the one that ended last is there until the next change
    assert len(house.registry.program_needs(house.now)) == MAX_ENDED + 1


# -- setpoints -------------------------------------------------------------------------------


def test_a_device_never_gets_a_power_it_does_not_have(tmp_path):
    house = House(tmp_path, [])
    pump(house)
    house.cycle()
    assert house.actions.setpoint("pump")[0].setpoint_w == 2000
    pump(house, nominal_power_w=3000)
    assert house.actions.setpoint("pump") == (None, "pending")


def test_a_quiet_window_counts_at_once(tmp_path):
    house = House(tmp_path, [])
    pump(house)
    house.cycle()
    pump(house, quiet=[(SEVEN, SEVEN + HOUR)])
    view, why = house.actions.setpoint("pump")
    assert view.setpoint_w == 0 and why == "outside-window"


def test_the_minute_of_the_start_is_zero(tmp_path):
    house = House(tmp_path, HOUR_LONG)
    cheap_first(house)
    house.announce("a", ready_by="20:00")
    house.cycle()
    web = TestClient(house.flexd.web_app(), base_url="http://localhost")
    asked = iter([SEVEN, *[SEVEN + timedelta(microseconds=80)] * 50])
    house.actions.clock = lambda: next(asked)
    assert web.get("/simple/devices/a/start_at_in_min").text == "0"


# -- who hears what --------------------------------------------------------------------------


@respx.mock
async def test_a_relays_answer_does_not_carry_its_key(tmp_path):
    from flexd.config import RuntimeParamsProviderConfig
    from flexd.runtime_params import RuntimeParamsProvider

    url = "http://relay.lan/forecast?key=s3cret-key"
    respx.get(url).respond(500, text=f"cannot read {url}: s3cret-key is not known")
    provider = RuntimeParamsProvider(
        RuntimeParamsProviderConfig(url=url), horizon_steps=HORIZON
    )
    with pytest.raises(StaleInputs) as exc:
        await provider.fetch(now=SEVEN, first_step_start=SEVEN)
    assert "s3cret" not in str(exc.value) and "relay.lan" in str(exc.value)


def test_a_mistyped_setting_is_named(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        House(tmp_path, [], api_tokn="x" * 20, mqtt={"enabeld": True})
    assert "no setting api_tokn, ignored; do you mean api_token?" in caplog.text
    assert "no setting mqtt.enabeld" in caplog.text


async def test_only_a_few_questions_wait(tmp_path):
    import asyncio

    from flexd.errors import NoAnswer
    from flexd.scheduler import MAX_QUESTIONS

    house = House(tmp_path, HOUR_LONG)
    demand = make_demand(deadline=SEVEN + 8 * HOUR, expires_at=SEVEN + 9 * HOUR)
    async with house.scheduler._cycle_lock:  # EMHASS is at work
        asked = [
            asyncio.create_task(house.actions.what_if(demand))
            for _ in range(MAX_QUESTIONS + 3)
        ]
        await asyncio.sleep(0.02)
    answers = await asyncio.gather(*asked, return_exceptions=True)
    assert sum(isinstance(a, NoAnswer) for a in answers) == 3


# -- evcc ------------------------------------------------------------------------------------


def test_a_goal_that_needs_every_slot_gets_every_slot(registry, tmp_path):
    from tests.test_evcc_optimizer import World, car

    world = World(registry, tmp_path)
    assert sum(car(world, 0, 3500, 2, demand=[500, 0])) == 3500
    demand = world.registry.get("evcc-0")
    assert demand.energy_target_wh == 3000 and demand.quiet == []


# -- the demo --------------------------------------------------------------------------------


def test_the_demo_knows_nothing_of_a_real_installation():
    from pathlib import Path

    import yaml

    text = (
        Path(__file__).parents[1].joinpath("docker-compose.demo.yml").read_text("utf-8")
    )
    demo = yaml.safe_load(text)
    assert demo["name"] == "flexd-demo"
    for name, service in demo["services"].items():
        assert not [v for v in service["environment"].values() if "${" in v], name
        assert all(p.startswith("127.0.0.1:") for p in service.get("ports", [])), name
    real = Path(__file__).parents[1].joinpath("docker-compose.yml").read_text("utf-8")
    assert demo["services"]["emhass"]["image"] in real
