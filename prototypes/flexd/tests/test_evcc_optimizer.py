"""Replays requests recorded from evcc and checks the answers against evcc-io/optimizer's
published openapi.yaml (tests/fixtures/evcc/README.md)."""

import asyncio
import json
import math
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openapi_schema_validator import OAS30Validator

from flexd.aggregator import build_runtimeparams, reachable_wh
from flexd.config import FlexdConfig
from flexd.emhass_driver import NoSolution, PlanRejected
from flexd.needs import ProgramNeed
from flexd.plan_view import PlanView
from flexd.transports.evcc_optimizer import EvccState, PlanSeries
from tests.house import EVCC as FIXTURES
from tests.house import recorded as load
from tests.parts import ReadableEvcc, create_evcc_router
from tests.test_scheduler import make_scheduler

SPEC = yaml.safe_load((FIXTURES / "openapi.yaml").read_text(encoding="utf-8"))
RECORDED = sorted(p.stem for p in FIXTURES.glob("*.json"))
WITH_GOAL = ["plan-0700", "soc-unknown-energy-plan"]
FORCED = ["mode-now", "plan-0700-level-battery"]
STEP = timedelta(minutes=15)
HORIZON = 48


def validate(schema: str, doc) -> None:
    root = {
        "$ref": f"#/components/schemas/{schema}",
        "components": SPEC["components"],
    }
    OAS30Validator(root).validate(doc)


class Emhass:
    """Runs every load at nominal power from its start step; the house battery gives
    1000 W for the first four steps."""

    def __init__(self, clock):
        self.clock, self.calls, self.error, self.battery = clock, [], None, True
        self.meanwhile = None
        self.prices = {"unit_load_cost": 0.35, "unit_prod_price": 0.08}

    async def dry_run(self, payload, *, timeout_s):
        plan = await self.run_cycle(payload)
        return [rec | {"optim_status": "Optimal"} for rec in plan["plan"]]

    async def run_cycle(self, payload):
        now = self.clock()
        self.calls.append(payload)
        if self.error:
            raise self.error
        first = round(now.timestamp() / 900) * 900
        records = []
        loads = list(
            zip(
                payload["nominal_power_of_deferrable_loads"],
                payload["operating_hours_of_each_deferrable_load"],
                payload["start_timesteps_of_each_deferrable_load"],
            )
        )
        least = payload.get("minimum_power_of_deferrable_loads", [0] * len(loads))
        if self.meanwhile is not None:
            self.meanwhile()
        for i in range(payload["prediction_horizon"]):
            at = datetime.fromtimestamp(first + i * 900, timezone.utc)
            rec = {"timestamp": at.isoformat(), "optim_status": "Optimal"}
            for k, (nominal, hours, start) in enumerate(loads):
                if isinstance(nominal, list):  # a program, held in place
                    inside = start <= i < start + len(nominal)
                    rec[f"P_deferrable{k}"] = nominal[i - start] if inside else 0.0
                    continue
                # nominal power, and enough left for the last step's minimum power
                steps = math.ceil(hours / 0.25 - 1e-9)
                watts = [float(nominal)] * steps
                if steps:
                    rest = nominal * (hours / 0.25 - steps + 1)
                    watts[-1] = max(rest, least[k])
                if steps > 1:
                    watts[-2] -= watts[-1] - rest
                on = start <= i < start + steps
                rec[f"P_deferrable{k}"] = watts[i - start] if on else 0.0
            draw = 400 + sum(rec[f"P_deferrable{k}"] for k in range(len(loads)))
            if self.battery:
                rec["P_batt"] = 1000.0 if i < 4 else 0.0
                rec["SOC_opt"] = 0.5 - 0.025 * min(i + 1, 4)
                draw -= rec["P_batt"]
            records.append(rec | {"P_grid": draw} | self.prices)
        self.calls_plan = records
        return {
            "status": "ok",
            "generated_at": self.clock().isoformat(),
            "emhass_schema_version": "1.1",
            "plan": records,
        }


class World:
    def __init__(self, registry, tmp_path, evcc=None):
        self.now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        self.registry = registry
        self.emhass = Emhass(self.clock)
        self.view = PlanView(
            tmp_path / "plan.json", stale_after=2 * STEP, timestep=STEP
        )
        self.scheduler = make_scheduler(
            registry,
            self.emhass,
            self.view,
            timestep_min=15,
            horizon_steps=HORIZON,
            clock=self.clock,
        )
        app = FastAPI()
        app.include_router(
            create_evcc_router(
                registry=registry,
                view=self.view,
                scheduler=self.scheduler,
                horizon=HORIZON * STEP,
                clock=self.clock,
                evcc=evcc,
            )
        )
        self.client = TestClient(app)

    def clock(self):
        return self.now

    def post(self, body):
        return self.client.post("/optimize/charge-schedule", json=body)

    def replay(self, name, **changes):
        body, self.now = load(name)
        return body, self.post(body | changes)


@pytest.fixture
def world(registry, tmp_path):
    return World(registry, tmp_path)


@pytest.mark.parametrize("name", RECORDED)
def test_recorded_request_gets_a_contract_answer(world, name):
    body, resp = world.replay(name)
    validate("OptimizationInput", body)
    assert resp.status_code == 200, resp.text
    answer = resp.json()
    validate("OptimizationResult", answer)
    # what evcc checks before it uses a result (core/site_optimizer.go)
    assert answer["status"] in ("Optimal", "Feasible")
    assert len(answer["batteries"]) == len(body["batteries"])
    n = len(body["time_series"]["dt"])
    for b in answer["batteries"]:
        assert {len(v) for v in b.values()} == {n}
    assert len(answer["grid_import"]) == len(answer["grid_export"]) == n


@pytest.mark.parametrize("name", WITH_GOAL)
def test_task_reaches_emhass_as_a_modulating_load_with_minimum_power(world, name):
    world.replay(name)
    (call,) = world.emhass.calls
    assert call["number_of_deferrable_loads"] == 1
    assert call["treat_deferrable_load_as_semi_cont"] == [False]
    assert call["minimum_power_of_deferrable_loads"] == [4140]
    assert call["nominal_power_of_deferrable_loads"] == [pytest.approx(11040, rel=0.1)]


@pytest.mark.parametrize("name", sorted({*RECORDED} - {*WITH_GOAL, *FORCED}))
def test_without_a_task_nothing_is_solved_and_the_car_is_told_to_stop(world, name):
    body, resp = world.replay(name)
    assert world.emhass.calls == [] and world.registry.list_active() == []
    answer = resp.json()
    for sent, got in zip(body["batteries"], answer["batteries"]):
        assert not any(got["charging_power"])
        # idle at the state evcc reported, not at zero
        assert set(got["state_of_charge"]) == {sent["s_initial"]}


def test_goal_becomes_energy_by_the_goal_slot(world):
    body, resp = world.replay("plan-0700")
    (demand,) = world.registry.list_active(now=world.now)
    # 40 to 80 % of 60 kWh at evcc's efficiency of 0.9
    assert demand.energy_target_wh == pytest.approx(24000 / 0.9, rel=1e-4)
    assert demand.deadline == datetime(2026, 12, 23, 6, 0, tzinfo=timezone.utc)
    car = resp.json()["batteries"][0]
    # EMHASS's running step began before the call: that part of it is not delivered any
    # more. The next solve makes up for it.
    missing = 24000 / 0.9 - sum(car["charging_power"])
    assert 0 <= missing < 11040 / 4
    assert car["state_of_charge"][-1] == pytest.approx(48000 - missing * 0.9)


def test_efficiency_of_the_car_wins_over_the_request(world):
    """Field of evcc-io/optimizer#373, newer than the recorded requests."""
    body, world.now = load("plan-0700")
    car = body["batteries"][0] | {"eta_c": 0.8}
    world.post(body | {"batteries": [car, body["batteries"][1]]})
    (demand,) = world.registry.list_active(now=world.now)
    assert demand.energy_target_wh == pytest.approx(24000 / 0.8, rel=1e-4)


def test_short_first_slot_carries_its_share_of_the_step(world):
    body, resp = world.replay("plan-0700")
    dt = body["time_series"]["dt"]
    assert dt[0] < 900
    car = resp.json()["batteries"][0]
    assert car["charging_power"][0] == pytest.approx(11040 * dt[0] / 3600, rel=1e-6)
    assert car["charging_power"][1] == pytest.approx(11040 * 900 / 3600, rel=1e-6)


def test_house_battery_shows_the_emhass_plan(world):
    body, resp = world.replay("plan-0700")
    house = resp.json()["batteries"][1]
    assert house["discharging_power"][1] == pytest.approx(250)
    assert not any(house["charging_power"])
    assert house["state_of_charge"][-1] == pytest.approx(4000)  # SOC_opt 0.4 of 10 kWh
    # grid flow is EMHASS's: 400 W house, 11040 W car, 1000 W battery
    assert resp.json()["grid_import"][1] == pytest.approx((400 + 11040 - 1000) / 4)


def test_battery_evcc_cannot_see_counts_as_import(world):
    """evcc takes a charge without grid import as PV surplus. A house battery that feeds
    the car must therefore show up somewhere, or evcc would leave the car to its PV loop."""
    body, world.now = load("plan-0700")
    resp = world.post(body | {"batteries": body["batteries"][:1]})
    assert resp.json()["grid_import"][1] == pytest.approx((400 + 11040) / 4)


def test_second_call_is_answered_from_the_adopted_plan(world):
    body, _ = world.replay("plan-0700")
    world.now += timedelta(minutes=5)
    dt = list(body["time_series"]["dt"])
    # five minutes later in the next slot, with a car that took some energy
    dt[0] = 900 - (300 - dt[0])
    car = body["batteries"][0] | {"s_initial": 24500}
    car["s_goal"] = car["s_goal"][1:] + [0]
    resp = world.post(
        body
        | {
            "batteries": [car, body["batteries"][1]],
            "time_series": body["time_series"] | {"dt": dt},
        }
    )
    assert resp.status_code == 200
    assert len(world.emhass.calls) == 1


def test_changed_goal_solves_again(world):
    body, _ = world.replay("plan-0700")
    car = dict(body["batteries"][0])
    car["s_goal"] = car["s_goal"][4:] + [0] * 4
    world.now += timedelta(seconds=1)
    world.post(body | {"batteries": [car, body["batteries"][1]]})
    assert len(world.emhass.calls) == 2


@pytest.mark.parametrize("car", [{"s_initial": 10000}, {"s_initial": 40000}])
def test_other_car_in_the_same_place_solves_again(world, car):
    body, _ = world.replay("plan-0700")
    world.now += timedelta(minutes=1)
    world.post(body | {"batteries": [body["batteries"][0] | car, body["batteries"][1]]})
    assert len(world.emhass.calls) == 2


def test_higher_goal_at_the_same_time_solves_again(world):
    body, _ = world.replay("plan-0700")
    goal = [wh and 54000 for wh in body["batteries"][0]["s_goal"]]
    world.now += timedelta(seconds=1)
    car = body["batteries"][0] | {"s_goal": goal}
    world.post(body | {"batteries": [car, body["batteries"][1]]})
    assert len(world.emhass.calls) == 2


@pytest.mark.parametrize("goal_kwh", [48, 59.9])
def test_goal_after_the_horizon_leaves_the_rest_for_later(world, goal_kwh):
    """12 h horizon, goal in 23.7 h: everything still fits after the horizon."""
    body, world.now = load("plan-0700")
    n = len(body["time_series"]["dt"])
    car = body["batteries"][0] | {"s_goal": [0] * (n - 1) + [goal_kwh * 1000]}
    resp = world.post(body | {"batteries": [car, body["batteries"][1]]})
    assert resp.status_code == 200
    assert world.emhass.calls == []


def test_goal_after_the_horizon_asks_for_what_no_longer_fits(world):
    body, world.now = load("plan-0700")
    i = 48  # ends 13 min after the horizon
    car = dict(body["batteries"][0])
    car["s_goal"] = [0] * i + [48000] + [0] * (len(car["s_goal"]) - i - 1)
    world.post(body | {"batteries": [car, body["batteries"][1]]})
    (demand,) = world.registry.list_active(now=world.now)
    after_h = (body["time_series"]["dt"][0]) / 3600
    assert demand.energy_target_wh == pytest.approx(
        24000 / 0.9 - 11040 * after_h, abs=5
    )


def test_unplugged_car_is_withdrawn(world):
    world.replay("plan-0700")
    assert world.registry.list_active(now=world.now)
    body, _ = load("unplugged")
    world.post(body)
    assert world.registry.list_active(now=world.now) == []


def test_demand_ages_out_when_evcc_goes_silent(world):
    world.replay("plan-0700")
    # with automatic control off evcc calls once per quarter hour
    assert world.registry.list_active(now=world.now + timedelta(minutes=16))
    assert world.registry.list_active(now=world.now + timedelta(minutes=21)) == []


@pytest.mark.parametrize("result", ["stale_inputs", "down", "rejected"])
def test_failed_cycle_is_repeated_and_the_plan_kept_for_its_time(world, result):
    """The last cycle failed: solve again. When that fails too, the plan before counts for
    as long as it does on every other transport (PlanView.usable), then evcc is told."""
    body, _ = world.replay("plan-0700")
    world.scheduler.last_result = result
    world.now += timedelta(seconds=1)
    world.emhass.error = PlanRejected("still failing")
    assert world.post(body).status_code == 200
    assert len(world.emhass.calls) == 3  # as announced, then freely
    world.now += 2 * STEP
    assert world.post(body).status_code == 500


def test_a_step_counts_for_its_own_time_only():
    at = datetime(2026, 12, 23, 6, 0, tzinfo=timezone.utc)
    series = PlanSeries([{"timestamp": at.isoformat(), "P": 4000}], STEP)
    assert series.wh("P", at - 4 * STEP, at + STEP) == pytest.approx(1000)


def test_rejected_plan_is_an_error_and_frees_the_house(world):
    world.emhass.error = PlanRejected("infeasible")
    _, resp = world.replay("plan-0700")
    assert resp.status_code == 500
    validate("Error", resp.json())
    assert world.registry.list_active(now=world.now) == []


def test_battery_that_evcc_can_command_is_refused(world):
    body, world.now = load("plan-0700")
    house = body["batteries"][1] | {"charge_from_grid": True}
    resp = world.post(body | {"batteries": [body["batteries"][0], house]})
    assert resp.status_code == 500
    assert "only controller" in resp.json()["message"]
    assert world.emhass.calls == []


@pytest.mark.parametrize("body", [b"nope", b"[]", b'{"batteries": []}'])
def test_bad_body_is_the_contracts_400(world, body):
    resp = world.client.post("/optimize/charge-schedule", content=body)
    assert resp.status_code == 400
    validate("Error", resp.json())


def test_length_mismatch_is_400(world):
    body, world.now = load("plan-0700")
    ts = body["time_series"] | {"gt": body["time_series"]["gt"][1:]}
    assert world.post(body | {"time_series": ts}).status_code == 400


# -- what evcc charges anyway -----------------------------------------------------------------


def forced(world, watts, goal_wh=None, at=None, **car):
    """A request with this course of p_demand, in watts per full slot."""
    body, now = load("mode-now")
    world.now = at or world.now
    n = len(body["time_series"]["dt"])
    left = 900 - world.now.timestamp() % 900
    dt = [left] + [900] * (n - 1)
    course = [w * d / 3600 for w, d in zip([*watts, *[0] * n][:n], dt)]
    entry = body["batteries"][0] | {"p_demand": course, "s_initial": 24000} | car
    if goal_wh is not None:
        slot, wh = goal_wh
        entry["s_goal"] = [wh if i == slot else 0 for i in range(n)]
    ts = body["time_series"] | {"dt": dt}
    return world.post(
        body | {"batteries": [entry, *body["batteries"][1:]], "time_series": ts}
    )


def ids(world):
    return [d.id for d in world.registry.list_active(now=world.now)]


def programs(call):
    """(first step, watts) of the sequences EMHASS got."""
    rows = zip(
        call["start_timesteps_of_each_deferrable_load"],
        call["nominal_power_of_deferrable_loads"],
    )
    return [
        (k, [round(w) for w in watts]) for k, watts in rows if isinstance(watts, list)
    ]


def test_forced_charging_is_planned_at_its_own_steps(world):
    """Mode now for half an hour, a gap, and another quarter: the gap stays one."""
    resp = forced(world, [11040, 11040, 0, 5000])
    (call,) = world.emhass.calls
    assert programs(call) == [(0, [11040, 11040, 0, 5000])]
    car = resp.json()["batteries"][0]
    assert car["charging_power"][:5] == [2760, 2760, 0, 1250, 0]
    assert ids(world) == ["evcc-0-forced"]


@pytest.mark.parametrize("name", FORCED)
def test_recorded_forced_charging(world, name):
    body, resp = world.replay(name)
    (call,) = world.emhass.calls
    ((_, watts),) = programs(call)
    sent = body["batteries"][0]["p_demand"]
    assert max(watts) == pytest.approx(max(sent[1:]) * 4, abs=1)
    assert resp.json()["batteries"][0]["charging_power"] == pytest.approx(sent)


def test_a_goal_gets_only_what_is_not_forced(world):
    """Always charge at 6 A until the goal: EMHASS decides about the rest, on top."""
    resp = forced(world, [4140] * 8, goal_wh=(7, 24000 + 13500))
    demand = world.registry.get("evcc-0")
    assert demand.energy_target_wh == pytest.approx(13500 / 0.9 - 8 * 1035)
    assert demand.nominal_power_w == pytest.approx(11040 - 4140)
    assert demand.p_min_w == 0  # it runs already, any power on top will do
    assert programs(world.emhass.calls[0]) == [(0, [4140] * 8)]
    car = resp.json()["batteries"][0]
    # EMHASS gets hours with two decimals
    assert sum(car["charging_power"]) == pytest.approx(13500 / 0.9, abs=0.005 * 6900)
    assert max(car["charging_power"]) <= 11040 / 4 + 1e-6


def test_a_goal_that_forced_charging_reaches_alone_is_no_demand(world):
    forced(world, [11040] * 8, goal_wh=(7, 30000))
    assert ids(world) == ["evcc-0-forced"]
    assert len(programs(world.emhass.calls[0])) == 1


def test_going_on_as_announced_is_no_new_task(world):
    forced(world, [11040] * 6)
    world.now += timedelta(minutes=5)
    resp = forced(world, [11040] * 6)
    assert resp.status_code == 200 and len(world.emhass.calls) == 1
    world.now += timedelta(minutes=10)  # the next slot; one less to go
    forced(world, [11040] * 5)
    assert len(world.emhass.calls) == 1
    forced(world, [4140] * 5)
    assert len(world.emhass.calls) == 2


def test_forced_charging_ends_with_the_call_that_does_not_name_it(world):
    forced(world, [11040] * 6)
    forced(world, [])
    assert ids(world) == []


def test_forced_charging_does_not_outlive_a_silent_evcc(world):
    forced(world, [11040] * 90)
    assert ids(world) == ["evcc-0-forced"]
    world.now += timedelta(minutes=21)
    assert ids(world) == []


def test_forced_charging_is_seen_like_every_other_need(world):
    """By id, with its power now and with its gaps."""
    forced(world, [11040, 0, 5000])
    view = world.view.demand_view("evcc-0-forced", world.now)
    assert view.setpoint_w == 11040
    watts = [w for _, _, w, _ in world.view.intervals("evcc-0-forced")]
    assert watts[:4] == [11040, 0, 5000, 0]


def test_a_change_in_the_house_costs_the_car_nothing(world):
    """A machine reported during the solve makes the result old, not the car impossible."""

    def machine():
        world.emhass.meanwhile = None
        world.registry.add_program_need(
            ProgramNeed(
                id="washer",
                device="washer",
                source="home",
                program={"energy_wh": 500, "duration_min": 60},
                ready_by=world.now + timedelta(hours=1),
                state="running",
                actual_start=world.now,
                announced_at=world.now,
            ),
            world.now,
        )

    world.emhass.meanwhile = machine
    _, resp = world.replay("plan-0700")
    assert resp.status_code == 200, resp.text
    assert len(world.registry.list_active(now=world.now)) == 1
    assert len(world.emhass.calls) == 2


# -- one controller, one tariff ---------------------------------------------------------------


def test_a_battery_evcc_controls_is_refused_by_its_state(registry, tmp_path):
    """The request does not show a battery that evcc can only hold."""
    evcc = ReadableEvcc(
        {"name": "read-only", "controllable": False},
        {"name": "byd", "controllable": True},
    )
    world = World(registry, tmp_path, evcc=evcc)
    _, resp = world.replay("plan-0700")
    assert resp.status_code == 500 and "byd" in resp.json()["message"]
    assert "read-only" not in resp.json()["message"]
    assert world.emhass.calls == []
    assert "byd" in world.client.get("/api/v1/evcc").json()["problem"]


@respx.mock
def test_the_state_is_read_from_the_caller(registry, tmp_path):
    world = World(registry, tmp_path, evcc=EvccState(None))
    route = respx.get("http://testclient:7070/api/state").respond(
        json={"battery": {"devices": [{"name": "b", "controllable": False}]}}
    )
    _, resp = world.replay("plan-0700")
    assert resp.status_code == 200 and route.call_count == 1
    world.replay("plan-0700")
    assert route.call_count == 2  # a battery can be set up at any time


WATCHES = {
    "optimizerAutomatic": "off",
    "batteryMode": "unknown",
    "battery": {"devices": [{"name": "byd", "controllable": True}]},
}


def commanded(world):
    """A request of an evcc whose battery it could charge from the grid."""
    body, world.now = load("plan-0700")
    house = body["batteries"][1] | {"charge_from_grid": True}
    return world.post(body | {"batteries": [body["batteries"][0], house]})


@respx.mock
def test_an_evcc_that_only_watches_gets_its_answer(registry, tmp_path):
    state = respx.get("http://evcc.lan/api/state")
    state.respond(json=WATCHES)
    world = World(registry, tmp_path, evcc=EvccState("http://evcc.lan"))
    answer = commanded(world)
    assert answer.status_code == 200, answer.text
    said = world.client.get("/api/v1/evcc").json()
    assert said["only_watches"] is True and said["problem"] is None
    # somebody switches it on: the next request is refused
    state.respond(json=WATCHES | {"optimizerAutomatic": "battery"})
    answer = commanded(world)
    assert answer.status_code == 500 and "byd" in answer.json()["message"]
    assert "automatic control off" in answer.json()["message"]
    assert world.client.get("/api/v1/evcc").json()["only_watches"] is False


@respx.mock
@pytest.mark.parametrize(
    "change",
    [
        {"optimizerAutomatic": "battery"},
        {"optimizerAutomatic": "full"},
        {"optimizerAutomatic": None},  # one that does not know the switch
        {"batteryMode": "charge"},
        {"batteryMode": "holddischarge"},
        {"batteryMode": None},
        {"batteryGridChargeActive": True},
        {"batteryGridDischargeActive": True},
    ],
)
def test_an_evcc_that_does_more_than_watch_is_refused(registry, tmp_path, change):
    respx.get("http://evcc.lan/api/state").respond(json=WATCHES | change)
    world = World(registry, tmp_path, evcc=EvccState("http://evcc.lan"))
    assert commanded(world).status_code == 500 and world.emhass.calls == []


@respx.mock
def test_the_request_alone_does_not_say_that_it_watches(registry, tmp_path):
    respx.get("http://evcc.lan/api/state").mock(side_effect=httpx.ConnectError("no"))
    world = World(registry, tmp_path, evcc=EvccState("http://evcc.lan"))
    assert commanded(world).status_code == 500 and world.emhass.calls == []


@respx.mock
def test_a_state_without_the_battery_of_the_request_proves_nothing(registry, tmp_path):
    respx.get("http://testclient:7070/api/state").respond(json={})
    world = World(registry, tmp_path, evcc=EvccState(None))
    _, resp = world.replay("plan-0700")
    assert resp.status_code == 500 and "it names none" in resp.json()["message"]


@respx.mock
def test_an_evcc_that_cannot_be_read(registry, tmp_path):
    """No guess about a battery; without one there is nothing to protect."""
    respx.get("http://evcc.lan/api/state").mock(side_effect=httpx.ConnectError("no"))
    world = World(registry, tmp_path, evcc=EvccState("http://evcc.lan/"))
    body, resp = world.replay("plan-0700")
    assert resp.status_code == 500
    assert "http://evcc.lan/api/state" in resp.json()["message"]
    assert "evcc_optimizer.evcc_url" in resp.json()["message"]
    alone = world.post(body | {"batteries": body["batteries"][:1]})
    assert alone.status_code == 200


def test_different_prices_are_reported(world, caplog):
    body, _ = world.replay("plan-0700")
    said = world.client.get("/api/v1/evcc").json()["tariff"]
    # the recorded night has cheap slots at 0.10, EMHASS here has 0.35 all along
    assert "0.100 in evcc, 0.350 in EMHASS" in said and "of 48 slots" in said
    assert caplog.text.count("different prices") == 1
    world.post(body)
    assert caplog.text.count("different prices") == 1
    flat = body["time_series"] | {"p_N": [0.00035] * len(body["time_series"]["dt"])}
    world.post(body | {"time_series": flat})
    status = world.client.get("/api/v1/evcc").json()
    assert status["tariff"] == "same" and status["problem"] is None
    assert status["cars"][0]["goal"]["energy_wh"] == 26667


def test_no_prices_is_not_the_same_prices(world):
    world.emhass.prices = {}
    world.replay("plan-0700")
    assert "names no prices" in world.client.get("/api/v1/evcc").json()["tariff"]


# -- found in review ---------------------------------------------------------------------------

TEN = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)


def car(world, minute, missing_wh, end, *, c_max=8000, demand=None, n=8, **more):
    """A request at 10:`minute` from one car without losses that needs `missing_wh` by the
    end of slot `end`. `demand`: Wh forced per slot."""
    world.now = TEN + timedelta(minutes=minute)
    body, _ = load("plan-0700")
    dt = [900 - minute % 15 * 60] + [900] * (n - 1)
    entry = {"s_min": 0, "s_max": 60000, "s_initial": 10000, "d_max": 0, "eta_c": 1}
    entry |= {"c_min": 1000, "c_max": c_max, "p_a": 0} | more
    if missing_wh:
        goal = 10000 + missing_wh
        entry["s_goal"] = [goal if i == end - 1 else 0 for i in range(n)]
    if demand:
        entry["p_demand"] = [*demand, *[0] * n][:n]
    series = {"gt": 100, "ft": 0, "p_N": 0.00035, "p_E": 0.00008}
    ts = {"dt": dt} | {k: [v] * n for k, v in series.items()}
    resp = world.post(body | {"batteries": [entry], "time_series": ts})
    if resp.status_code != 200:
        return resp
    return [round(wh) for wh in resp.json()["batteries"][0]["charging_power"]]


def test_a_smaller_charger_in_the_same_place_never_gets_the_old_power(world):
    car(world, 0, 2000, 4)
    # the new plan begins at 10:15; until then the one before is in force
    assert max(car(world, 10, 2000, 4, c_max=4000)[:1]) <= 4000 / 12


def test_a_fixed_course_is_never_moved_by_calm(world):
    wanted = [0, 2000, 0, 2000]
    assert car(world, 0, 0, 0, demand=wanted)[:4] == wanted
    world.scheduler.last_result = "down"  # solve again
    assert car(world, 1, 0, 0, demand=wanted)[:4] == wanted
    assert programs(world.emhass.calls[-1]) == [(0, [0, 8000, 0, 8000])]


def test_a_price_limit_at_times_leaves_the_goal_the_other_slots(world):
    """Full power in two slots, 6 kWh by the end of the fourth."""
    car(world, 0, 6000, 4, demand=[0, 2000, 0, 2000])
    (call,) = world.emhass.calls
    k = call["nominal_power_of_deferrable_loads"].index(8000)
    assert call["def_availability"][k][:5] == [1, 0, 1, 0, 1]
    assert call["operating_hours_of_each_deferrable_load"][k] == 0.25
    assert world.registry.get("evcc-0").energy_target_wh == 2000


def test_always_charge_with_a_price_limit(world):
    car(world, 0, 5000, 4, demand=[500, 2000, 500, 500])
    demand = world.registry.get("evcc-0")
    assert (demand.nominal_power_w, demand.p_min_w) == (6000, 0)
    assert demand.energy_target_wh == 1500
    assert demand.quiet == [(TEN + STEP, TEN + 2 * STEP)]


def test_what_the_past_part_of_a_step_did_not_deliver_comes_in_the_next(world):
    """At 10:05 EMHASS plans the whole step; the third that is over is still missing at
    10:15, and flexd plans it then, also when evcc has not asked again."""
    assert car(world, 5, 2000, 2)[:2] == [1333, 0]
    world.now = TEN + timedelta(minutes=10)
    assert car(world, 10, 1333, 2)[0] == 667
    world.now = TEN + timedelta(minutes=15, seconds=10)
    asyncio.run(world.scheduler.run_once())
    steps = world.view.intervals("evcc-0")
    assert sum(w for a, b, w, _ in steps if a <= world.now < b) >= 667 * 4


def test_more_than_the_grid_gives_keeps_the_house_and_one_car(world):
    """Two cars at 11 kW behind 12 kW: evcc hears of it, the plan holds what fits."""

    def limit():
        loads = world.emhass.calls[-1]["nominal_power_of_deferrable_loads"]
        if sum(max(n) for n in loads if isinstance(n, list)) > 12000:
            raise NoSolution("Infeasible")

    world.emhass.meanwhile = limit
    body, _ = load("mode-now")
    first = body["batteries"][0]
    resp = world.post(body | {"batteries": [first, first]})
    assert resp.status_code == 500 and "Infeasible" in resp.json()["message"]
    assert len(ids(world)) == 1 and world.scheduler.last_result == "ok"


def test_a_car_withdrawn_while_emhass_plans_gets_no_old_answer(world):
    def gone():
        world.registry.delete("evcc-0", source="evcc")

    world.emhass.meanwhile = gone
    resp = car(world, 0, 2000, 2)
    assert resp.status_code == 500 and "withdrew" in resp.json()["message"]


def test_a_car_that_comes_back_after_its_task_has_ended(world):
    car(world, 0, 2000, 8)
    world.registry.sweep(now=TEN + timedelta(minutes=30))
    assert sum(car(world, 30, 4000, 8)) == 4000


def test_a_course_without_power_is_no_load(world):
    from tests.conftest import make_demand

    ahead = TEN + HORIZON * STEP
    for start, watts in ((TEN, [0, 0]), (TEN + STEP, [0] * HORIZON + [8000])):
        end = start + len(watts) * STEP
        demand = make_demand(
            window_start=start,
            deadline=end,
            expires_at=ahead + 9 * STEP,
            nominal_power_w=8000,
            course_w=watts,
        )
        payload, _ = build_runtimeparams(
            [demand], now=TEN, extra={}, timestep_min=15, horizon_steps=HORIZON
        )
        assert payload["operating_hours_of_each_deferrable_load"] == [0]


def test_a_jump_in_power_is_another_course(world):
    car(world, 0, 0, 0, demand=[2000, 2000, 2000], c_max=11000)
    car(world, 1, 0, 0, demand=[2333, 2000, 2000], c_max=11000)
    assert programs(world.emhass.calls[-1])[0][1][0] == pytest.approx(10000, abs=2)


def test_half_a_request_is_not_kept(world):
    world.registry._max_demands = 1
    resp = car(world, 0, 5000, 4, demand=[500, 500, 500, 500])
    assert resp.status_code == 500 and ids(world) == []


def test_a_file_without_the_new_fields_stays_readable_for_the_version_before(world):
    from tests.conftest import make_demand

    world.registry.upsert(make_demand(), now=world.now)
    (saved,) = json.loads(world.registry._path.read_text("utf-8"))["demands"]
    assert not {"course_w", "quiet", "steady"} & saved.keys()


def test_steps_longer_than_evccs_are_refused(registry, tmp_path):
    world = World(registry, tmp_path)
    world.view._timestep = 2 * STEP
    _, resp = world.replay("plan-0700")
    assert resp.status_code == 500
    assert "optimization_time_step" in resp.json()["message"]


# -- minimum power in the aggregator -------------------------------------------


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        (50, 1035),  # a rest still takes one step at 6 A
        (1035, 1035),
        (5000, 5000),
        (99999, 4 * 2760),  # no more than the window holds
    ],
)
def test_reachable_energy(wanted, expected):
    assert reachable_wh(wanted, 4140, 11040, 0.25, 4) == pytest.approx(expected)


def test_reachable_energy_between_step_counts():
    # 10 to 12 kW: one step holds up to 3000 Wh, two steps at least 5000 Wh
    assert reachable_wh(2900, 10000, 12000, 0.25, 8) == pytest.approx(2900)
    assert reachable_wh(4200, 10000, 12000, 0.25, 8) == pytest.approx(5000)


def test_endpoint_is_off_by_default(client):
    assert FlexdConfig().evcc_optimizer.enabled is False
    assert client.post("/optimize/charge-schedule", json={}).status_code == 404
