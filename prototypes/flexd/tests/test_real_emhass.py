"""What EMHASS v0.21.0 itself makes of flexd's requests (see tests/real_emhass.py)."""

from datetime import timedelta

import pytest

from flexd.aggregator import PowerGroup, Sequence

real = pytest.importorskip("tests.real_emhass", exc_type=ImportError)
from tests.conftest import make_demand  # noqa: E402
from tests.house import ECO, House, Solver, device  # noqa: E402
from tests.test_dry_run import build  # noqa: E402
from tests.test_dry_run import pump as a_pump  # noqa: E402
from tests.test_joint import (  # noqa: E402
    EIGHT,
    best_starts,
    drawn,
    local,
    pump,
)

FORECASTS = {
    "pv_power_forecast": [0.0] * 48,
    "load_power_forecast": [300.0] * 48,
    "load_cost_forecast": [0.3] * 24 + [0.2] * 24,
    "prod_price_forecast": [0.08] * 48,
}
HEATER = {
    "nominal_power_of_deferrable_loads": [3000],
    "operating_hours_of_each_deferrable_load": [0],
    "treat_deferrable_load_as_semi_cont": [False],
    "set_deferrable_load_single_constant": [False],
    "start_timesteps_of_each_deferrable_load": [0],
    "end_timesteps_of_each_deferrable_load": [0],
    "def_load_config": [
        {
            "thermal_config": {
                "heating_rate": 5.0,
                "cooling_constant": 0.1,
                "start_temperature": 20,
                "min_temperatures": [19] * 48,
                "max_temperatures": [24] * 48,
                "sense": "heat",
            }
        }
    ],
}


def test_emhass_hands_flexds_lists_to_the_solver_as_they_are():
    """One thermal load, one demand, one program: treat_runtimeparams derives the number
    of loads from some lists and pads others; none of it may move or empty a slot."""
    outdoor = {"outdoor_temperature_forecast": [5.0] * 48}
    payload, _ = build(
        [a_pump()],
        FORECASTS | HEATER | outdoor,
        fixed_loads=1,
        sequences=[Sequence("washer", (2000.0, 0.0), (4, 7, 8, 9, 10))],
        groups=[PowerGroup("cellar", 3000, frozenset({"washer", "pump-000"}))],
    )
    data, _ = real.run_sync(payload, 30, solve=False)
    conf = data["opt"].optim_conf
    assert conf["number_of_deferrable_loads"] == 3
    for key in (
        "nominal_power_of_deferrable_loads",
        "operating_hours_of_each_deferrable_load",
        "treat_deferrable_load_as_semi_cont",
        "set_deferrable_load_single_constant",
        "start_timesteps_of_each_deferrable_load",
        "end_timesteps_of_each_deferrable_load",
        "deferrable_load_max_cost",
        "set_deferrable_startup_penalty",
        "deferrable_load_groups",
    ):
        assert list(conf[key]) == payload[key], key
    assert "thermal_config" in conf["def_load_config"][0]
    assert conf["def_load_config"][1:] == [{}, {}]


# -- the joint planner on EMHASS's own solver ------------------------------------------------


class Real(Solver):
    async def dry_run(self, payload, *, timeout_s):
        self.payloads.append(payload)
        emhass = real.RealEmhass(15)
        emhass.anchor = self.anchor()
        return await emhass.dry_run(payload, timeout_s=timeout_s)


def test_the_start_is_the_one_that_trying_every_start_finds(tmp_path):
    house = House(tmp_path, [device("washer", ECO)], solver=Real())
    house.announce("washer", ready_by="17:00")
    assert house.cycle() == "ok"
    assert house.start("washer") in best_starts(ECO, local(17))


def test_eight_machines_and_a_pump(tmp_path):
    names = [d["id"] for d in EIGHT]
    group = {"id": "cellar", "max_power_w": 3500, "members": names[:4]}
    house = House(tmp_path, EIGHT, solver=Real(), power_groups=[group])
    pump(house)
    house.announce(*names, ready_by="17:00")
    assert house.cycle() == "ok"
    runs = house.runs()
    assert set(runs) == set(names)
    assert all(end <= local(17) for _, end in runs.values())
    assert max(drawn(house, names[:4])) <= 3500
    house.at(8)
    house.report("set", names[0], start="09:07")
    house.report("running", names[1], source="home")
    house.report("cancel", names[2])
    assert house.cycle() == "ok"
    assert set(house.runs()) == set(names) - {names[2]}


def test_who_is_left_out_is_not_the_one_with_the_least_room(tmp_path):
    names = ["a", "b", "c"]
    flat = [device(n, [1000] * 4) for n in names]
    group = {"id": "cellar", "max_power_w": 1500, "members": names}
    house = House(tmp_path, flat, solver=Real(), power_groups=[group])
    for name, ready in zip(names, ("08:00", "09:00", "09:05"), strict=True):
        house.announce(name, ready_by=ready)
    house.cycle()
    assert set(house.runs()) == {"a", "b"}
    assert "does not fit together with a, b" in house.view_of("c")["reason"]


def test_a_limit_passed_by_the_household_and_a_pause_in_a_quiet_window(tmp_path):
    names = ["a", "b", "c"]
    flat = [device(n, [1000] * 4) for n in names]
    group = {"id": "cellar", "max_power_w": 1500, "members": names}
    pause = device("washer", [2000, 0, 0, 900], quiet=["10:30-13:30"])
    house = House(tmp_path, [*flat, pause], solver=Real(), power_groups=[group])
    house.report("running", "a", source="home")
    house.report("running", "b", source="home")
    house.announce("c", ready_by="12:00")
    house.announce("washer", ready_by="15:00")
    assert house.cycle() == "ok"
    assert house.start("c") >= local(8)
    begin, end = house.runs()["washer"]
    assert end <= local(10, 30) or begin >= local(13, 30)


def test_a_house_without_a_plan_blames_no_machine(tmp_path):
    house = House(tmp_path, [device("washer", ECO)], solver=Real())
    pump(house, energy_target_wh=30000, nominal_power_w=30000)  # the grid gives 17 kW
    house.announce("washer", ready_by="17:00")
    assert house.cycle() == "rejected"
    assert "even without the open machines" in house.view_of("washer")["reason"]


def test_a_fixed_course_stays_where_it_is_and_the_rest_moves_around_it(tmp_path):
    """A car that charges anyway, with a pause, already running for half a step. Beside it
    a machine that shares its power limit and only fits after it."""
    washer = device("washer", [2000] * 2)
    group = {"id": "house", "max_power_w": 12000, "members": ["car", "washer"]}
    house = House(tmp_path, [washer], solver=Real(), power_groups=[group])
    start, quarter = local(8), timedelta(minutes=15)
    house.at(8, 5)
    car = make_demand(
        id="car",
        window_start=start,
        deadline=start + 4 * quarter,
        expires_at=start + timedelta(hours=2),
        course_w=[11000, 11000, 0, 11000],
        nominal_power_w=11000,
        energy_target_wh=8250,
        modulating=True,
    )
    house.registry.upsert(car, now=house.now)
    house.announce("washer", ready_by="10:00")
    assert house.cycle() == "ok"
    watts = [w for *_, w, _ in house.view.intervals("car")]
    assert watts[:5] == pytest.approx([11000, 11000, 0, 11000, 0])
    assert house.start("washer") >= start + 4 * quarter


def test_the_reserve_of_a_car_gives_way_to_a_machine_that_runs(tmp_path):
    washer = device("washer", [2000] * 4)
    group = {"id": "house", "max_power_w": 11000, "members": ["car", "washer"]}
    house = House(tmp_path, [washer], solver=Real(), power_groups=[group])
    house.report("running", "washer", source="home")
    car = {"energy_wh": 16000, "max_w": 11000, "min_w": 4100, "ready_by": "15:00"}
    house.actions.plan_car("car", **car, reserve_wh=5000)
    assert house.cycle() == "ok"
    watts = [w for *_, w, _ in house.view.intervals("car-forced")]
    assert watts[:3] == pytest.approx([9000, 9000, 0], abs=5)
    assert house.actions.setpoint("car", house.now)[0].setpoint_w <= 9005


def test_a_demand_stays_out_of_its_quiet_windows(tmp_path):
    """A car whose goal gets the slots between those a price limit takes, at 6 A or more."""
    house = House(tmp_path, [], solver=Real())
    quarter = timedelta(minutes=15)
    start = house.now
    goal = make_demand(
        id="car",
        deadline=start + 5 * quarter,
        expires_at=start + timedelta(hours=2),
        quiet=[(start + k * quarter, start + (k + 1) * quarter) for k in (1, 3)],
        nominal_power_w=11000,
        p_min_w=4140,
        energy_target_wh=6000,
        modulating=True,
    )
    house.registry.upsert(goal, now=house.now)
    assert house.cycle() == "ok"
    watts = [w for *_, w, _ in house.view.intervals("car")]
    assert sum(watts) / 4 == pytest.approx(6000, abs=2)
    assert watts[1] == watts[3] == 0 and not any(watts[5:])
    assert all(w == 0 or w > 4100 for w in watts)


def test_washer_then_dryer_and_one_at_a_time(tmp_path):
    """The dryer waits, and a short machine that shares the plug never runs in the pause of
    the washer, whatever the hours cost."""
    machines = [
        device("washer", [2000, 0, 0, 900]),
        device("dryer", [2500] * 4),
        device("pump", [500]),
    ]
    alone = {"id": "plug", "one_at_a_time": True, "members": ["washer", "pump"]}
    house = House(tmp_path, machines, solver=Real(), power_groups=[alone])
    house.announce("washer", "pump", ready_by="10:00")
    house.announce("dryer", ready_by="10:15", after="washer")
    assert house.cycle() == "ok"
    runs = house.runs()
    assert set(runs) == {"washer", "dryer", "pump"}
    assert runs["dryer"][0] >= runs["washer"][1] + timedelta(minutes=15)
    assert runs["pump"][1] <= runs["washer"][0] or runs["pump"][0] >= runs["washer"][1]
