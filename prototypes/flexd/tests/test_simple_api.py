from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from flexd.plan_view import DemandView
from tests.conftest import FakeStandingRegistry, make_demand
from tests.parts import create_app, fake_parts
from tests.test_scheduler import FakeView


def _register(client, **params):
    params = {"source": "loxone", **params}
    return client.post("/simple/demands/register", params=params)


def _register_pool(client):
    _register(client, id="pool", power_w=750, hours=4, deadline_in_h=10)


def test_simple_register_and_setpoint(client):
    r = _register(
        client, id="spuelmaschine", energy_wh=1200, power_w=2000, deadline_in_h=8
    )
    assert r.status_code == 201
    assert r.text == "1"
    # no plan adopted yet -> setpoint 0, plain text
    r = client.get("/simple/demands/spuelmaschine/setpoint")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert r.text == "0"
    assert client.get("/simple/demands/spuelmaschine/on").text == "0"


def test_simple_hours_only(client):
    r = _register(client, id="pool", power_w=750, hours=4, deadline_in_h=10)
    assert r.status_code == 201


def test_simple_energy_wins_over_hours(client, registry):
    _register(client, id="pool", power_w=750, hours=4, energy_wh=1500, deadline_in_h=10)
    assert registry.get("pool").energy_target_wh == 1500


def test_simple_done_and_refresh(client):
    _register_pool(client)
    for verb in ("refresh", "done"):
        url = f"/simple/demands/pool/{verb}"
        assert client.post(url, params={"source": "loxone"}).text == "1"
    r = client.get("/simple/demands/pool/setpoint")
    assert r.status_code == 200
    assert r.text == "0"


def test_simple_status(client):
    assert client.get("/simple/status").text in {"ok", "stale", "no-run", "down"}


@pytest.mark.parametrize(
    "params",
    [
        pytest.param({"hours": 4}, id="no power"),
        pytest.param({"power_w": 500}, id="no energy and no hours"),
    ],
)
def test_simple_register_incomplete_400(client, params):
    assert _register(client, id="x", **params).status_code == 400


def test_simple_squat_guard_409(client):
    r = _register(client, id="waterheater", power_w=3000, hours=2, deadline_in_h=4)
    assert r.status_code == 409


def test_simple_wrong_source_conflict(client):
    _register_pool(client)
    for verb in ("done", "refresh"):
        r = client.post(f"/simple/demands/pool/{verb}", params={"source": "ha"})
        assert r.status_code == 409


def test_simple_setpoint_never_404(client):
    assert client.get("/simple/demands/ghost/setpoint").text == "0"
    assert client.get("/simple/demands/ghost/on").text == "0"


def test_simple_standing_done_routes_to_mark_done(client, standing_fake):
    url = "/simple/demands/waterheater/done"
    assert client.post(url, params={"source": "config"}).text == "1"
    assert standing_fake.done == ["waterheater"]


def test_simple_standing_done_foreign_source_409(client):
    url = "/simple/demands/waterheater/done"
    assert client.post(url, params={"source": "loxone"}).status_code == 409


@pytest.mark.parametrize("result", ["down", "stale_inputs"])
def test_simple_status_names_the_last_result(registry, result):
    parts = fake_parts(registry)
    parts["scheduler"].last_result = result
    assert TestClient(create_app(**parts)).get("/simple/status").text == result


@pytest.mark.parametrize(
    "params",
    [
        pytest.param({"power_w": -100, "hours": 2}, id="negative power"),
        # #1 HIGH 3: query-string float coercion admits Infinity too
        pytest.param({"power_w": "Infinity"}, id="infinite power"),
        # timedelta(hours=inf) raises OverflowError inside the handler without the guard
        pytest.param({"deadline_in_h": "Infinity"}, id="infinite deadline"),
        # Codex review 2026-10-16 finding 6: finite-but-absurd horizons overflowed
        pytest.param({"deadline_in_h": "1e308"}, id="huge deadline"),
        pytest.param({"window_start_in_h": "1e300"}, id="huge window start"),
    ],
)
def test_simple_absurd_number_422_not_500(client, registry, params):
    params = {"power_w": 2000, "energy_wh": 1000, **params}
    assert _register(client, id="absurd", **params).status_code == 422
    assert registry.get("absurd") is None


# -- Codex review 2026-10-16 finding 3: reads are gated by the registry, not the last plan --
class OnView(FakeView):
    """Adopted plan says 2000 W for every known id; the registry must be the gate."""

    def demand_view(self, demand_id, now):
        return DemandView(setpoint_w=2000.0, on=True, clamped=False)


def on_view_parts(registry):
    return fake_parts(registry, view=OnView(), standing=FakeStandingRegistry())


def _client_with_on_view(registry):
    return TestClient(create_app(**on_view_parts(registry)))


def test_withdrawn_demand_reads_off_before_next_solve(registry):
    c = _client_with_on_view(registry)
    registry.upsert(make_demand(id="dishwasher"))
    assert c.get("/simple/demands/dishwasher/setpoint").text == "2000"
    assert c.get("/simple/demands/dishwasher/on").text == "1"
    assert c.post("/simple/demands/dishwasher/done?source=loxone").status_code == 200
    assert c.get("/simple/demands/dishwasher/setpoint").text == "0"
    assert c.get("/simple/demands/dishwasher/on").text == "0"


def test_expired_demand_reads_off_before_sweep(registry):
    c = _client_with_on_view(registry)
    now = datetime.now(timezone.utc)
    registry.upsert(
        make_demand(
            id="dishwasher",
            deadline=now - timedelta(hours=2),
            expires_at=now - timedelta(hours=1),
        )
    )
    assert c.get("/simple/demands/dishwasher/on").text == "0"
    assert c.get("/simple/demands/dishwasher/setpoint").text == "0"


def test_unknown_demand_reads_off(registry):
    c = _client_with_on_view(registry)
    assert c.get("/simple/demands/ghost/on").text == "0"


@pytest.mark.parametrize(
    "demand_id, source", [("dishwasher", "loxone"), ("waterheater", "config")]
)
def test_simple_done_triggers_notify_off(registry, monkeypatch, demand_id, source):
    parts = on_view_parts(registry)
    calls = []
    monkeypatch.setattr(parts["scheduler"], "notify_off", calls.append)
    registry.upsert(make_demand())
    c = TestClient(create_app(**parts))
    r = c.post(f"/simple/demands/{demand_id}/done?source={source}")
    assert r.status_code == 200
    assert calls == [demand_id]


def test_simple_register_modulating_query(client, registry):
    common = dict(energy_wh=1500, deadline_in_h=4)
    r = _register(client, id="heater", power_w=3000, modulating="1", **common)
    assert r.status_code == 201
    assert registry.get("heater").modulating is True
    r = _register(client, id="pump", power_w=750, **common)
    assert r.status_code == 201
    assert registry.get("pump").modulating is False
