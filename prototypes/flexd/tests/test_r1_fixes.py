"""Found when the fixes in test_r1_review.py were reviewed themselves."""

import pytest
import respx

from flexd import registry as registry_module
from flexd.config import RuntimeParamsProviderConfig
from flexd.errors import Invalid
from flexd.runtime_params import RuntimeParamsProvider, StaleInputs
from tests.conftest import make_demand
from tests.house import HORIZON, SEVEN, STEP, House
from tests.test_joint import HOUR, local, pump
from tests.test_r1_review import HOUR_LONG, boiler, cheap_first, readings


def full(*_, **__):
    raise OSError("no space left on device")


@pytest.mark.parametrize("modulating", [False, True])
def test_a_delay_leaves_another_load_its_place(tmp_path, modulating):
    group = {"id": "cellar", "max_power_w": 2200, "members": ["a", "pump"]}
    house = House(tmp_path, HOUR_LONG, power_groups=[group])
    cheap_first(house)
    demand = make_demand(
        id="pump",
        energy_target_wh=500,
        nominal_power_w=2000,
        modulating=modulating,
        deadline=SEVEN + STEP,
        expires_at=SEVEN + HOUR,
    )
    house.registry.upsert(demand, now=house.now)
    house.announce("a", ready_by="20:00")
    house.cycle()
    assert house.start("a") == local(7, 15)
    assert house.actions.need("a", delay_step_min=60)["delay_min"] == 60


def test_a_setpoint_ends_where_a_new_quiet_window_begins(tmp_path):
    house = House(tmp_path, [])
    pump(house, energy_target_wh=500, nominal_power_w=2000)
    cheap_first(house)
    house.cycle()
    quiet = (SEVEN + STEP / 3, SEVEN + 2 * STEP)
    pump(house, energy_target_wh=500, nominal_power_w=2000, quiet=[quiet])
    dv, why = house.actions.setpoint("pump")
    assert why == "ok" and dv.on and dv.valid_until == quiet[0]


def test_what_was_confirmed_survives_a_failure_after_it(tmp_path, monkeypatch):
    house = House(tmp_path, [])
    keep = house.registry

    def until(hours):
        times = {"deadline": SEVEN + 2 * HOUR, "expires_at": SEVEN + hours * HOUR}
        return make_demand(id="car", source="car", **times)

    keep.upsert(until(7), now=SEVEN)
    keep.upsert(until(8), now=SEVEN)  # written a little later
    with monkeypatch.context() as patch:
        patch.setattr(registry_module, "write_json", full)
        with pytest.raises(OSError):
            keep.delete("car", source="car")
        assert keep.get("car").expires_at == SEVEN + 8 * HOUR
        keep._last_save = -1e9  # not a moment ago: written at once
        later = keep.refresh("car", source="car", now=SEVEN + 8 * HOUR - STEP)
        with pytest.raises(OSError):  # takes back itself, and not the refresh
            keep.delete("car", source="car")
    assert keep.get("car").expires_at == later.expires_at
    keep.flush()
    house.restart()
    assert house.registry.get("car").expires_at == later.expires_at


@respx.mock
@pytest.mark.parametrize("query", ["key=abc%2Bdef", "key=first-one&key=abc%2Bdef"])
async def test_a_key_is_hidden_as_it_was_sent(query):
    url = f"http://relay.lan/path?{query}"
    respx.get(url).respond(500, text=f"unknown /path?{query}")
    provider = RuntimeParamsProvider(
        RuntimeParamsProviderConfig(url=url), horizon_steps=HORIZON
    )
    with pytest.raises(StaleInputs) as exc:
        await provider.fetch(now=SEVEN, first_step_start=SEVEN)
    assert "abc" not in str(exc.value) and "first-one" not in str(exc.value)


def test_a_block_is_checked_when_emhass_says_no_status(tmp_path):
    house = House(tmp_path, [])
    pump(house, energy_target_wh=1000, nominal_power_w=2000, interruptible=False)

    solve = house.solver.dry_run

    async def in_two_parts(payload, *, timeout_s):
        records = await solve(payload, timeout_s=timeout_s)
        for k, rec in enumerate(records):
            del rec["optim_status"]
            rec["P_deferrable0"] = 2000.0 if k in (0, 4) else 0.0
        return records

    house.solver.dry_run = in_two_parts
    assert house.cycle() == "rejected"


def test_a_long_history_forgets_no_washing_a_dryer_waits_for(tmp_path, monkeypatch):
    monkeypatch.setattr(registry_module, "MAX_ENDED", 2)
    house = House(tmp_path, HOUR_LONG)
    house.announce("a", ready_by="20:00")
    house.announce("b", ready_by="20:00", after="a")
    for k in range(4):
        house.at(7, 0, second=10 * k)
        house.report("running", "c", source="home")
        house.report("done", "c")
    house.report("cancel", "a")
    assert house.view_of("a")["state"] == "cancelled"
    for k in range(4):
        house.at(7, 1, second=10 * k)
        house.report("running", "c", source="home")
        house.report("done", "c")
    house.cycle()
    b = house.view_of("b")
    assert b["start_at"] is None and "cancelled" in b["reason"]


def test_a_run_reported_late_is_confirmed_with_a_full_history(tmp_path, monkeypatch):
    monkeypatch.setattr(registry_module, "MAX_ENDED", 2)
    house = House(tmp_path, HOUR_LONG)
    for k in range(3):
        house.at(7, 0, second=10 * k)
        house.report("running", "c", source="home")
        house.report("done", "c")
    house.report("running", "a", source="home", started_at=local(5))
    assert house.view_of("a")["state"] == "probably-done"


def test_a_plan_at_part_power_is_refused_for_a_small_load_too(tmp_path):
    house = House(tmp_path, [])
    pump(house, energy_target_wh=12.5, nominal_power_w=50)

    async def relaxed(payload, *, timeout_s):
        records = await solve(payload, timeout_s=timeout_s)
        for rec, w in zip(records, (49.1, 0.9, *[0.0] * HORIZON)):
            rec |= {"optim_status": "Optimal (Relaxed)", "P_deferrable0": w}
        return records

    solve, house.solver.dry_run = house.solver.dry_run, relaxed
    assert house.cycle() == "rejected"


def test_a_reading_that_comes_twice_hides_no_run(tmp_path):
    house = House(tmp_path, HOUR_LONG)
    house.announce("a", ready_by="20:00")
    readings(house, (0, 0), (30, 1000), (31, 0))
    house.at(7, 44)
    house.actions.reading("a", 1000, at=local(7, 30).isoformat())
    house.at(7, 52)
    house.actions.tick()
    assert house.view_of("a")["state"] == "done"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, None])
def test_a_reading_that_is_no_number_is_refused(tmp_path, bad):
    house = boiler(tmp_path)
    for given in ((bad, 1000), (1000, bad)):
        with pytest.raises(Invalid):
            house.actions.correct(
                "boiler", "config", remaining_wh=given[0], power_w=given[1]
            )


def test_a_cheaper_start_is_not_called_as_dear(tmp_path):
    house = House(tmp_path, HOUR_LONG)
    prices = [0.5] * 4 + [0.1] * (HORIZON - 4)
    house.extra = {
        "pv_power_forecast": [0.0] * HORIZON,
        "load_cost_forecast": prices,
    }
    house.announce("a", ready_by="20:00")
    house.cycle()
    house.actions.set_start("a", "07:00")
    house.cycle()
    answer = house.actions.explain("a")
    assert answer["costs"]["planned"]["cost"] == 0.5
    assert "same_cost" not in answer["costs"]


def test_a_reading_on_its_way_for_long_hides_no_run(tmp_path):
    house = House(tmp_path, HOUR_LONG)
    house.announce("a", ready_by="20:00")
    readings(house, (0, 0), (30, 1000))
    for sent, watts, got in ((30, 1000, 44), (31, 0, 45)):
        house.at(7, got, second=30)
        house.actions.reading("a", watts, at=(local(7, sent) + STEP / 30).isoformat())
    house.at(7, 52)
    house.actions.tick()
    assert house.view_of("a")["state"] == "done"
