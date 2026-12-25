"""Replays requests recorded from evcc and checks the answers against evcc-io/optimizer's
published openapi.yaml (tests/fixtures/evcc/README.md)."""

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openapi_schema_validator import OAS30Validator

from flexd.aggregator import reachable_wh
from flexd.config import FlexdConfig
from flexd.emhass_driver import PlanRejected
from flexd.plan_view import PlanView
from flexd.transports.evcc_optimizer import PlanSeries
from tests.parts import create_evcc_router
from tests.test_scheduler import make_scheduler

FIXTURES = Path(__file__).parent / "fixtures" / "evcc"
SPEC = yaml.safe_load((FIXTURES / "openapi.yaml").read_text(encoding="utf-8"))
RECORDED = sorted(p.stem for p in FIXTURES.glob("*.json"))
WITH_TASK = [
    n for n in RECORDED if n.startswith(("plan-", "mode-now", "soc-unknown-e"))
]
STEP = timedelta(minutes=15)
HORIZON = 48


def validate(schema: str, doc) -> None:
    root = {
        "$ref": f"#/components/schemas/{schema}",
        "components": SPEC["components"],
    }
    OAS30Validator(root).validate(doc)


def load(name: str) -> tuple[dict, datetime]:
    doc = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return doc["request"], datetime.fromisoformat(doc["received_at"])


class Emhass:
    """Runs every load at nominal power from its start step; the house battery gives
    1000 W for the first four steps."""

    def __init__(self, clock):
        self.clock, self.calls, self.error, self.battery = clock, [], None, True

    async def run_cycle(self, payload, last_generated_at=None):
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
        for i in range(payload["prediction_horizon"]):
            at = datetime.fromtimestamp(first + i * 900, timezone.utc)
            rec = {"timestamp": at.isoformat(), "optim_status": "Optimal"}
            for k, (nominal, hours, start) in enumerate(loads):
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
            records.append(rec | {"P_grid": draw})
        self.calls_plan = records
        return {
            "status": "ok",
            "generated_at": self.clock().isoformat(),
            "emhass_schema_version": "1.1",
            "plan": records,
        }


class World:
    def __init__(self, registry, tmp_path):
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


@pytest.mark.parametrize("name", WITH_TASK)
def test_task_reaches_emhass_as_a_modulating_load_with_minimum_power(world, name):
    world.replay(name)
    (call,) = world.emhass.calls
    assert call["number_of_deferrable_loads"] == 1
    assert call["treat_deferrable_load_as_semi_cont"] == [False]
    assert call["minimum_power_of_deferrable_loads"] == [4140]
    assert call["nominal_power_of_deferrable_loads"] == [pytest.approx(11040, rel=0.1)]


@pytest.mark.parametrize("name", sorted(set(RECORDED) - set(WITH_TASK)))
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
    assert world.registry.list_active(now=world.now + timedelta(minutes=16)) == []


@pytest.mark.parametrize("result", ["stale_inputs", "down", "rejected"])
def test_failed_cycle_is_repeated_and_the_plan_kept_for_its_time(world, result):
    """The last cycle failed: solve again. When that fails too, the plan before counts for
    as long as it does on every other transport (PlanView.usable), then evcc is told."""
    body, _ = world.replay("plan-0700")
    world.scheduler.last_result = result
    world.now += timedelta(seconds=1)
    world.emhass.error = PlanRejected("still failing")
    assert world.post(body).status_code == 200
    assert len(world.emhass.calls) == 2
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
