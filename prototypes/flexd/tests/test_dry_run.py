"""The shared dry run, EMHASS's limits, and programs in the payload."""

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx

from flexd import emhass_driver
from flexd.aggregator import PowerGroup, Sequence, build_runtimeparams
from flexd.emhass_driver import (
    DEGRADED,
    SOUND,
    EmhassDriver,
    NoSolution,
    PlanRejected,
    solver_status,
)
from tests.conftest import make_demand

URL = "http://emhass:5000/api/v1/dry-run/naive-mpc-optim"
ROW = {"optim_status": "Optimal"}
OK = {"status": "ok", "errors": [], "schema_version": "1.4", "plan": [ROW]}
T0 = datetime(2026, 7, 6, 5, 0, tzinfo=timezone.utc)


def refused(status, *errors):
    return {"status": status, "errors": list(errors)}


@respx.mock
async def test_dry_run_sends_the_token_and_waits_once_when_busy(monkeypatch):
    waited = []

    async def sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(emhass_driver.asyncio, "sleep", sleep)
    busy = httpx.Response(429, json=refused("busy"), headers={"Retry-After": "2"})
    route = respx.post(URL).mock(side_effect=[busy, httpx.Response(200, json=OK)])
    driver = EmhassDriver("http://emhass:5000", token="t" * 16)
    assert await driver.dry_run({"a": 1}, timeout_s=5) == [ROW]
    assert waited == [2.0]
    assert route.calls.last.request.headers["authorization"] == "Bearer " + "t" * 16
    route.mock(side_effect=[busy, busy])
    with pytest.raises(PlanRejected, match="busy"):
        await driver.dry_run({}, timeout_s=5)


@respx.mock
@pytest.mark.parametrize(
    "status, body, error, words",
    [
        (400, refused("infeasible", "Infeasible"), NoSolution, "no plan .Infeasible"),
        (400, refused("invalid_request", "bad list"), PlanRejected, "bad list"),
        (404, {}, PlanRejected, "v0.18.7"),
        (401, {}, PlanRejected, "token"),
        (200, OK | {"schema_version": "2.0"}, PlanRejected, "schema"),
        (200, OK | {"plan": []}, PlanRejected, "no plan records"),
        (200, [], PlanRejected, "JSON object"),
        (502, {}, httpx.HTTPStatusError, "502"),
    ],
)
async def test_dry_run_refusals(status, body, error, words):
    respx.post(URL).respond(status, json=body)
    with pytest.raises(error, match=words) as raised:
        await EmhassDriver("http://emhass:5000").dry_run({}, timeout_s=5)
    # only "infeasible" says that nothing fits
    assert isinstance(raised.value, NoSolution) == (error is NoSolution)


@respx.mock
async def test_dry_run_keeps_to_its_time():
    async def slow(request):
        await asyncio.sleep(5)

    respx.post(URL).mock(side_effect=slow)
    with pytest.raises(TimeoutError):
        await EmhassDriver("http://emhass:5000").dry_run({}, timeout_s=0.05)


def test_the_status_is_what_all_records_say():
    assert solver_status([ROW, ROW]) in SOUND
    assert solver_status([{"optim_status": "Optimal (Relaxed)"}]) in DEGRADED
    assert solver_status([]) == solver_status([{}]) == ""
    assert solver_status([ROW, {"optim_status": "Infeasible"}]) == ""


# -- the payload ---------------------------------------------------------------------------


def build(demands=(), extra=None, horizon=48, **kw):
    return build_runtimeparams(
        list(demands),
        now=T0,
        extra=extra or {},
        timestep_min=30,
        horizon_steps=horizon,
        **kw,
    )


def pump(i=0):
    return make_demand(
        id=f"pump-{i:03d}",
        deadline=T0 + timedelta(hours=8),
        expires_at=T0 + timedelta(hours=9),
    )


def test_more_than_emhass_takes_is_not_sent():
    build([pump(i) for i in range(100)])
    with pytest.raises(ValueError, match="101 loads over 48 steps"):
        build([pump(i) for i in range(101)])
    build([pump()], horizon=50_000)
    with pytest.raises(ValueError, match="100000 load and battery steps"):
        build([pump()], horizon=50_000, extra={"number_of_batteries": 2})


def test_no_payload_ever_names_operating_timesteps():
    """Its mere presence makes EMHASS set the hours of every load to zero."""
    key = "operating_timesteps_of_each_deferrable_load"
    for runs in ([], [Sequence("washer", (2000.0, 1.0), 0, 10)]):
        assert key not in build([pump()], {key: [4]}, sequences=runs)[0]


def test_programs_stand_behind_the_demands():
    payload, mapping = build(
        [pump()],
        sequences=[
            Sequence("washer", (2000.0, 1.0, 500.0), 0, 10, frozenset({4})),
            Sequence("dryer", (900.0, 900.0), 6, 8),
        ],
        groups=[
            PowerGroup("cellar", 2500, frozenset({"washer", "dryer", "pump-000"})),
            PowerGroup("garage", 4000, frozenset({"car"})),
        ],
    )
    assert mapping["pump-000"]["slot"] == 0 and len(mapping) == 1
    assert payload["number_of_deferrable_loads"] == 3
    assert payload["nominal_power_of_deferrable_loads"][1:] == [
        [2000.0, 1.0, 500.0],
        [900.0, 900.0],
    ]
    assert payload["start_timesteps_of_each_deferrable_load"][1:] == [0, 6]
    assert payload["end_timesteps_of_each_deferrable_load"][1:] == [10, 8]
    assert payload["deferrable_load_max_cost"] == [0, 0, 0]
    assert payload["set_deferrable_startup_penalty"] == [0, 0, 0]
    assert payload["def_availability"][0] is payload["def_availability"][2] is None
    assert [k for k, on in enumerate(payload["def_availability"][1]) if not on] == [4]
    names = ["deferrable0", "deferrable1", "deferrable2"]
    assert payload["deferrable_load_groups"] == [{"names": names, "max_power": 2500}]
    assert "lp_solver_mip_rel_gap" not in payload


def test_payload_without_programs_is_the_same_as_before():
    plain, _ = build([pump()], {"pv_power_forecast": [0] * 48})
    assert set(plain) == {
        "pv_power_forecast",
        "number_of_deferrable_loads",
        "nominal_power_of_deferrable_loads",
        "operating_hours_of_each_deferrable_load",
        "treat_deferrable_load_as_semi_cont",
        "start_timesteps_of_each_deferrable_load",
        "end_timesteps_of_each_deferrable_load",
        "def_current_power",
        "prediction_horizon",
    }
    other_groups = [PowerGroup("cellar", 2500, frozenset({"washer"}))]
    assert build([pump()], {"pv_power_forecast": [0] * 48}, groups=other_groups) == (
        plain,
        _,
    )
