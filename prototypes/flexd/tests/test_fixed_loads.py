"""Loads EMHASS plans without flexd keep the first slots; flexd appends its demands."""

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from flexd.aggregator import build_runtimeparams
from tests.parts import load_config
from flexd.plan_check import (
    PlanStartMoved,
    PlanStructureError,
    verify_plan_structure,
)
from flexd.plan_view import PlanView
from flexd.runtime_params import RuntimeParamsProvider, StaleInputs
from flexd.config import RuntimeParamsProviderConfig
from tests.conftest import (
    PROVIDER_FIRST_STEP,
    PROVIDER_GENERATED_AT,
    PROVIDER_HORIZON_STEPS,
    make_demand,
    read_crumb,
    write_provider_doc,
)
from tests.test_scheduler import FakeDriver, FakeView, make_scheduler

NOW = datetime(2026, 7, 5, 12, 0, tzinfo=timezone.utc)
CFG = dict(timestep_min=30, horizon_steps=48)
THERMAL = {"thermal_config": {"heating_rate": 5.0, "start_temperature": 20.0}}
# one thermal load, as a user copies it from an EMHASS setup
ONE = {
    "nominal_power_of_deferrable_loads": [3000],
    "operating_hours_of_each_deferrable_load": [0],
    "treat_deferrable_load_as_semi_cont": [False],
    "start_timesteps_of_each_deferrable_load": [0],
    "end_timesteps_of_each_deferrable_load": [0],
    "def_load_config": [THERMAL],
}
TWO = {
    "nominal_power_of_deferrable_loads": [3000, 1500],
    "operating_hours_of_each_deferrable_load": [0, 3],
    "treat_deferrable_load_as_semi_cont": [False, True],
    "start_timesteps_of_each_deferrable_load": [0, 4],
    "end_timesteps_of_each_deferrable_load": [0, 40],
    "def_load_config": [THERMAL, {}],
}


def demand(id="dishwasher", **kw):
    base = dict(deadline=NOW + timedelta(hours=4), expires_at=NOW + timedelta(hours=5))
    return make_demand(id=id, **{**base, **kw})


def build(demands, extra, **kw):
    return build_runtimeparams(demands, now=NOW, extra=extra, **{**CFG, **kw})


def plan_doc(columns, steps=2, value=2000.0):
    return {
        "status": "ok",
        "generated_at": "2026-07-05T12:00:05Z",
        "emhass_schema_version": "1.2",
        "plan": [
            {
                "timestamp": (NOW + i * timedelta(minutes=30)).isoformat(),
                **{c: value for c in columns},
            }
            for i in range(steps)
        ],
    }


# -- the problem ----------------------------------------------------------------


def test_without_the_setting_the_thermal_load_loses_its_slot():
    """What reaches EMHASS when nothing is configured: one load, and the thermal model
    sits on the dishwasher's slot. Kept as is; fixed_loads is the way out."""
    payload, mapping = build([demand()], ONE)
    assert payload["number_of_deferrable_loads"] == 1
    assert payload["nominal_power_of_deferrable_loads"] == [2000]
    assert payload["def_load_config"] == [THERMAL]
    assert mapping["dishwasher"]["slot"] == 0


def test_zero_fixed_loads_is_the_same_payload():
    extra = {"soc_init": 0.5, "set_deferrable_startup_penalty": [1.0]}
    demands = [demand(), demand("pump", modulating=True)]
    assert build(demands, extra) == build(demands, extra, fixed_loads=0)
    payload, _ = build(demands, extra)
    assert set(payload) == {
        "soc_init",
        "set_deferrable_startup_penalty",
        "number_of_deferrable_loads",
        "nominal_power_of_deferrable_loads",
        "operating_hours_of_each_deferrable_load",
        "treat_deferrable_load_as_semi_cont",
        "start_timesteps_of_each_deferrable_load",
        "end_timesteps_of_each_deferrable_load",
        "def_current_power",
        "prediction_horizon",
    }


# -- slots ----------------------------------------------------------------------


def test_two_fixed_loads_and_two_demands():
    demands = [demand("zebra"), demand("alpha", nominal_power_w=1000)]
    payload, mapping = build(demands, {**TWO, "soc_init": 0.4}, fixed_loads=2)
    assert payload["number_of_deferrable_loads"] == 4
    assert payload["nominal_power_of_deferrable_loads"] == [3000, 1500, 1000, 2000]
    assert payload["operating_hours_of_each_deferrable_load"] == [0, 3, 1.5, 1.0]
    assert payload["treat_deferrable_load_as_semi_cont"] == [False, True, True, True]
    assert payload["start_timesteps_of_each_deferrable_load"] == [0, 4, 0, 0]
    assert payload["end_timesteps_of_each_deferrable_load"] == [0, 40, 8, 8]
    assert payload["def_current_power"] == [0, 0, 0, 0]
    assert payload["def_load_config"] == [THERMAL, {}, {}, {}]
    assert payload["soc_init"] == 0.4
    assert {k: v["slot"] for k, v in mapping.items()} == {"alpha": 2, "zebra": 3}
    assert TWO["def_load_config"] == [
        THERMAL,
        {},
    ]  # the caller's lists stay as they are


def test_other_per_load_lists_get_a_neutral_entry_per_demand():
    extra = {
        **ONE,
        "set_deferrable_startup_penalty": [0.5],
        "def_minimum_on_time": [4],
        "is_electric_load": [False],
        "cost_forecast_per_deferrable_load": [[0.1] * 48],
        "def_availability": [[1] * 48],
        "def_current_state": [True],
        "heater_start_temperatures": [21.5],
    }
    payload, _ = build([demand()], extra, fixed_loads=1)
    assert payload["set_deferrable_startup_penalty"] == [0.5, 0]
    assert payload["def_minimum_on_time"] == [4, 0]
    assert payload["is_electric_load"] == [False, True]
    assert payload["cost_forecast_per_deferrable_load"] == [[0.1] * 48, None]
    assert payload["def_availability"] == [[1] * 48, None]
    assert payload["def_current_state"] == [True, False]
    assert payload["heater_start_temperatures"] == [21.5]


def test_lists_nobody_gives_are_sent_as_defaults():
    """EMHASS's saved lists are numbered for its own loads and must not reach a demand."""
    given = {k: v for k, v in TWO.items() if k != "def_load_config"}
    payload, _ = build([demand()], given, fixed_loads=2)
    assert payload["def_load_config"] == [{}, {}, {}]
    assert payload["set_deferrable_load_single_constant"] == [False] * 3
    assert payload["def_minimum_on_time"] == [0] * 3
    assert payload.pop("deferrable_load_groups") == []
    lengths = {len(v) for v in payload.values() if isinstance(v, list)}
    assert lengths == {3}


def test_a_topology_saved_in_emhass_is_switched_off():
    assert build([demand()], TWO, fixed_loads=2)[0]["heat_topology"] == {}
    assert "heat_topology" not in build([demand()], {})[0]


def test_load_groups_may_name_fixed_loads_only():
    group = {"names": ["deferrable0", "deferrable1", "battery0"], "max_power": 4000}
    extra = {**TWO, "deferrable_load_groups": [group]}
    payload, _ = build([demand()], extra, fixed_loads=2)
    assert payload["deferrable_load_groups"] == [group]
    for name in ("deferrable2", "deferrable+2"):  # EMHASS reads both as load 2
        bad = {**extra, "deferrable_load_groups": [{"names": [name]}]}
        with pytest.raises(ValueError, match="is not a fixed load"):
            build([demand()], bad, fixed_loads=2)


def test_minimum_power_of_fixed_loads():
    extra = {**ONE, "minimum_power_of_deferrable_loads": [800]}
    car = demand("car", modulating=True, p_min_w=1400)
    payload, _ = build([car], extra, fixed_loads=1)
    assert payload["minimum_power_of_deferrable_loads"] == [800, 1400]
    payload, _ = build([demand()], extra, fixed_loads=1)
    assert payload["minimum_power_of_deferrable_loads"] == [800, 0]


def test_no_demand_leaves_the_fixed_loads_alone():
    payload, mapping = build([], TWO, fixed_loads=2)
    assert payload["number_of_deferrable_loads"] == 2
    assert payload["def_load_config"] == TWO["def_load_config"]
    assert mapping == {}


# -- loud failures ----------------------------------------------------------------


@pytest.mark.parametrize(
    "change, words",
    [
        ({"def_load_config": [THERMAL]}, "def_load_config has 1 entries.*fixed_loads"),
        ({"nominal_power_of_deferrable_loads": [1, 2, 3]}, "has 3 entries"),
        ({"set_deferrable_startup_penalty": 0.5}, "must be a list"),
        ({"heater_desired_temperatures": [[20] * 48]}, "has 1 entries"),
        ({"custom_deferrable_forecast_id": []}, "has 0 entries"),
        ({"heat_topology": {"sources": []}}, "heat_topology"),
        ({"def_total_hours": [0, 3]}, "operating_hours_of_each_deferrable_load"),
        (
            {"operating_timesteps_of_each_deferrable_load": [0, 6]},
            "use operating_hours",
        ),
    ],
)
def test_lists_that_do_not_fit(change, words):
    with pytest.raises(ValueError, match=words):
        build([demand()], {**TWO, **change}, fixed_loads=2)


def test_lists_flexd_sends_itself_need_the_fixed_values():
    extra = {k: v for k, v in TWO.items() if not k.startswith("end_")}
    with pytest.raises(ValueError, match="end_timesteps_of_each_deferrable_load"):
        build([demand()], extra, fixed_loads=2)


# -- provider document -------------------------------------------------------------


def provider(path, fixed_loads):
    return RuntimeParamsProvider(
        RuntimeParamsProviderConfig(path=path, max_age_s=600),
        horizon_steps=PROVIDER_HORIZON_STEPS,
        fixed_loads=fixed_loads,
    )


async def test_document_brings_the_fixed_lists(tmp_path):
    path = write_provider_doc(tmp_path, **TWO)
    params = await provider(path, 2).fetch(
        now=PROVIDER_GENERATED_AT, first_step_start=PROVIDER_FIRST_STEP
    )
    assert params["def_load_config"] == TWO["def_load_config"]
    with pytest.raises(StaleInputs, match="fixed_loads is 3"):
        await provider(path, 3).fetch(
            now=PROVIDER_GENERATED_AT, first_step_start=PROVIDER_FIRST_STEP
        )


async def test_document_wins_over_the_static_lists(registry, tmp_path):
    registry.upsert(demand())
    warm = {"thermal_config": {"heating_rate": 5.0, "start_temperature": 22.5}}
    path = write_provider_doc(tmp_path, def_load_config=[warm])
    driver, view = FakeDriver(result=plan_doc(["P_deferrable1"])), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        extra_runtime_params=ONE,
        runtime_params_provider=provider(path, 1),
        fixed_loads=1,
    )
    assert await s.run_once(now=NOW) == "ok"
    assert driver.calls[0]["def_load_config"] == [warm, {}]
    assert driver.calls[0]["number_of_deferrable_loads"] == 2


async def test_incomplete_document_skips_the_cycle_with_a_reason(registry, tmp_path):
    registry.upsert(demand())
    driver, view = FakeDriver(result=plan_doc(["P_deferrable1"])), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        runtime_params_provider=provider(write_provider_doc(tmp_path), 1),
        fixed_loads=1,
        crumb_path=tmp_path / "last_cycle.json",
    )
    assert await s.run_once(now=NOW) == "stale_inputs"
    assert driver.calls == []
    assert "nominal_power_of_deferrable_loads" in read_crumb(tmp_path)["reason"]


# -- plan --------------------------------------------------------------------------


def test_plan_is_checked_and_read_at_the_demands_slot(tmp_path):
    _, mapping = build([demand()], TWO, fixed_loads=2)
    step = timedelta(minutes=30)
    with pytest.raises(PlanStructureError, match="P_deferrable2"):
        verify_plan_structure(
            plan_doc(["P_deferrable0", "P_deferrable1"]), mapping, step
        )
    plan = plan_doc(["P_deferrable0", "P_deferrable1", "P_deferrable2"])
    for i, rec in enumerate(plan["plan"]):
        rec |= {"P_deferrable0": 3000.0, "P_deferrable2": 2000.0 * i}
    verify_plan_structure(plan, mapping, step)
    view = PlanView(tmp_path / "plan.json", stale_after=2 * step, timestep=step)
    view.adopt(plan, mapping, now=NOW)
    assert view.mapped_ids() == {"dishwasher"}  # what MQTT publishes setpoints for
    assert view.demand_view("dishwasher", now=NOW).setpoint_w == 0
    assert view.demand_view("dishwasher", now=NOW + step).setpoint_w == 2000


def test_plan_start_is_checked_without_demands():
    step = timedelta(minutes=30)
    plan = plan_doc(["P_deferrable0"])
    verify_plan_structure(plan, {}, step, anchor=NOW)
    with pytest.raises(PlanStartMoved, match="anchored at"):
        verify_plan_structure(plan, {}, step, anchor=NOW + step)


# -- zero demands --------------------------------------------------------------------


async def test_zero_demands_skip_by_default(registry):
    driver = FakeDriver(result=plan_doc(["P_deferrable0"]))
    s = make_scheduler(
        registry, driver, FakeView(), extra_runtime_params=ONE, fixed_loads=1
    )
    assert await s.run_once(now=NOW) == "skipped"
    assert driver.calls == []


async def test_zero_demands_solve_with_the_setting(registry):
    driver, view = FakeDriver(result=plan_doc(["P_deferrable0"])), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        extra_runtime_params=ONE,
        fixed_loads=1,
        solve_without_demands=True,
    )
    assert await s.run_once(now=NOW) == "ok"
    assert driver.calls[0]["number_of_deferrable_loads"] == 1
    assert view.adopted[0][1] == {}


async def test_zero_demands_and_only_a_battery(registry):
    driver = FakeDriver(result=plan_doc(["P_batt"]))
    s = make_scheduler(registry, driver, FakeView(), solve_without_demands=True)
    assert await s.run_once(now=NOW) == "ok"
    assert driver.calls[0]["number_of_deferrable_loads"] == 0


# -- config --------------------------------------------------------------------------


def write_config(tmp_path, text):
    path = tmp_path / "flexd.yaml"
    path.write_text(text, encoding="utf-8")
    return path


FIXED_YAML = """
fixed_loads: 1
extra_runtime_params:
  nominal_power_of_deferrable_loads: [3000]
  operating_hours_of_each_deferrable_load: [0]
  treat_deferrable_load_as_semi_cont: [false]
  start_timesteps_of_each_deferrable_load: [0]
"""


def test_config_defaults_are_off(tmp_path):
    cfg = load_config(write_config(tmp_path, "{}"))
    assert cfg.fixed_loads == 0
    assert cfg.solve_without_demands is False


def test_config_checks_the_static_lists_at_boot(tmp_path):
    complete = FIXED_YAML + "  end_timesteps_of_each_deferrable_load: [0]\n"
    assert load_config(write_config(tmp_path, complete)).fixed_loads == 1
    with pytest.raises(ValueError, match="end_timesteps_of_each_deferrable_load"):
        load_config(write_config(tmp_path, FIXED_YAML))
    with pytest.raises(ValueError, match="has 1 entries, fixed_loads is 2"):
        load_config(
            write_config(tmp_path, complete.replace("fixed_loads: 1", "fixed_loads: 2"))
        )
    with pytest.raises(ValidationError):
        load_config(write_config(tmp_path, "fixed_loads: -1"))


def test_config_leaves_missing_lists_to_the_document(tmp_path):
    text = FIXED_YAML + "runtime_params_provider:\n  path: doc.json\n"
    assert load_config(write_config(tmp_path, text)).fixed_loads == 1


def test_config_refuses_values_json_cannot_carry(tmp_path):
    """An unquoted date would otherwise crash every cycle instead of the start."""
    text = "extra_runtime_params:\n  some_day: 2026-12-25\n"
    with pytest.raises(ValueError, match="cannot be sent as JSON"):
        load_config(write_config(tmp_path, text))
