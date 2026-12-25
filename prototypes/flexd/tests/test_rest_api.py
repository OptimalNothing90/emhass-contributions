from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from tests.conftest import _payload, make_demand
from tests.house import ECO, House, device
from tests.test_simple_api import _app_with_on_view, _client_with_on_view


def test_crud_roundtrip(client):
    assert client.post("/api/v1/demands", json=_payload()).status_code == 201
    assert client.get("/api/v1/demands").json()[0]["id"] == "dishwasher"
    r = client.put("/api/v1/demands/dishwasher", json=_payload(energy_target_wh=900))
    assert r.status_code == 200
    assert r.json()["energy_target_wh"] == 900
    assert client.delete("/api/v1/demands/dishwasher?source=loxone").status_code == 204


def test_cross_source_conflict_409(client):
    client.post("/api/v1/demands", json=_payload())
    r = client.post("/api/v1/demands", json=_payload(source="homeassistant"))
    assert r.status_code == 409


def test_invalid_demand_422(client):
    r = client.post("/api/v1/demands", json={"id": "x"})
    assert r.status_code == 422  # pydantic detail passthrough


def test_delete_wrong_source_409(client):
    client.post("/api/v1/demands", json=_payload())
    assert client.delete("/api/v1/demands/dishwasher?source=ha").status_code == 409


def test_delete_unknown_404(client):
    assert client.delete("/api/v1/demands/ghost?source=loxone").status_code == 404


def test_put_id_mismatch_400(client):
    r = client.put("/api/v1/demands/other", json=_payload())
    assert r.status_code == 400


def test_standing_id_squat_409(client):
    r = client.post("/api/v1/demands", json=_payload(id="waterheater"))
    assert r.status_code == 409
    assert "standing" in r.json()["detail"]


def test_standing_id_post_config_source_409(client):
    r = client.post("/api/v1/demands", json=_payload(id="waterheater", source="config"))
    assert r.status_code == 409
    assert "PUT" in r.json()["detail"]


def test_plan_no_run(client):
    r = client.get("/api/v1/plan")
    assert r.status_code == 200
    assert r.json()["flexd_meta"]["state"] == "no-run"


def test_plan_demand_unknown_404(client):
    assert client.get("/api/v1/plan/demands/ghost").status_code == 404


def test_plan_demand_pending_200(client):
    client.post("/api/v1/demands", json=_payload())
    r = client.get("/api/v1/plan/demands/dishwasher")
    assert r.status_code == 200
    body = r.json()
    assert body["pending"] is True
    assert body["setpoint_w"] == 0
    assert body["on"] is False


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_manual_cycle(client):
    r = client.post("/api/v1/cycle")
    assert r.status_code == 200
    assert r.json()["result"] in {"ok", "skipped", "rejected", "down"}


def test_openapi_served(client):
    assert client.get("/openapi.json").status_code == 200


def test_refresh_bumps_expiry(client):
    client.post("/api/v1/demands", json=_payload())
    before = client.get("/api/v1/demands").json()[0]["expires_at"]
    r = client.post("/api/v1/demands/dishwasher/refresh?source=loxone")
    assert r.status_code == 200
    assert r.json()["expires_at"] > before
    assert (
        client.post("/api/v1/demands/dishwasher/refresh?source=ha").status_code == 409
    )
    assert client.post("/api/v1/demands/ghost/refresh?source=loxone").status_code == 404


def test_template_start_rest(client_with_templates):
    r = client_with_templates.post(
        "/api/v1/templates/dishwasher/start", json={"source": "ha"}
    )
    assert r.status_code == 201
    assert r.json()["id"] == "dishwasher"
    assert (
        client_with_templates.post(
            "/api/v1/templates/ghost/start", json={"source": "ha"}
        ).status_code
        == 404
    )


def test_template_retrigger_foreign_source_409(client_with_templates):
    r = client_with_templates.post(
        "/api/v1/templates/dishwasher/start", json={"source": "ha"}
    )
    assert r.status_code == 201
    r = client_with_templates.post(
        "/api/v1/templates/dishwasher/start", json={"source": "loxone"}
    )
    assert r.status_code == 409


def test_standing_delete_routes_to_mark_done(client, standing_fake):
    r = client.delete("/api/v1/demands/waterheater?source=config")
    assert r.status_code == 204
    assert standing_fake.done == ["waterheater"]


def test_standing_delete_foreign_source_409(client):
    assert client.delete("/api/v1/demands/waterheater?source=loxone").status_code == 409


def test_standing_put_config_is_correction(client, standing_fake):
    payload = _payload(
        id="waterheater", source="config", energy_target_wh=3000, nominal_power_w=3000
    )
    r = client.put("/api/v1/demands/waterheater", json=payload)
    assert r.status_code == 200
    assert r.json()["corrected"] is True
    assert standing_fake.corrections == [("waterheater", 3000, 3000)]
    assert r.json()["remaining_hours"] == 1.0


def test_infinity_body_422_and_not_persisted(client, registry):
    # #1 HIGH 3: raw string body — json= would serialize inf as Infinity too, but be explicit
    body = (
        '{"id":"dishwasher","source":"loxone","energy_target_wh":1200,'
        '"nominal_power_w":Infinity,'
        '"deadline":"2099-01-01T00:00:00Z","expires_at":"2099-01-01T01:00:00Z"}'
    )
    r = client.post(
        "/api/v1/demands", content=body, headers={"content-type": "application/json"}
    )
    assert r.status_code == 422
    # stock FastAPI handler echoes input=inf and 500s in the serializer; the body
    # must still name the field and the reason
    assert r.json()["detail"][0]["loc"] == ["body", "nominal_power_w"]
    assert "finite" in r.json()["detail"][0]["msg"]
    assert registry.get("dishwasher") is None


# -- Codex review 2026-10-16 finding 6: the 422 body must not echo request input --
def test_422_body_does_not_echo_input(client):
    body = (
        '{"id":"dishwasher","source":"loxone","energy_target_wh":1200,'
        '"nominal_power_w":Infinity,"note":"do-not-echo-me",'
        '"deadline":"2099-01-01T00:00:00Z","expires_at":"2099-01-01T01:00:00Z"}'
    )
    r = client.post(
        "/api/v1/demands", content=body, headers={"content-type": "application/json"}
    )
    assert r.status_code == 422
    text = r.text
    assert "do-not-echo-me" not in text
    detail = r.json()["detail"]
    assert all(set(err) <= {"loc", "msg", "type"} for err in detail)
    assert ["body", "nominal_power_w"] in [err["loc"] for err in detail]


# -- Codex review 2026-10-16 finding 3: plan read-back gated by the registry --


def test_plan_demand_expired_is_off_not_on(registry):
    c = _client_with_on_view(registry)
    now = datetime.now(timezone.utc)
    registry.upsert(
        make_demand(
            deadline=now - timedelta(hours=2), expires_at=now - timedelta(hours=1)
        )
    )
    r = c.get("/api/v1/plan/demands/dishwasher")
    assert r.status_code == 200
    assert r.json()["on"] is False
    assert r.json()["setpoint_w"] == 0
    assert r.json()["expired"] is True


def test_plan_demand_withdrawn_is_404(registry):
    c = _client_with_on_view(registry)
    registry.upsert(make_demand())
    assert c.delete("/api/v1/demands/dishwasher?source=loxone").status_code == 204
    assert c.get("/api/v1/plan/demands/dishwasher").status_code == 404


def test_rest_withdraw_triggers_notify_off(registry, monkeypatch):
    c, scheduler = _app_with_on_view(registry)
    calls = []
    monkeypatch.setattr(scheduler, "notify_off", lambda i: calls.append(i))
    registry.upsert(make_demand())
    assert c.delete("/api/v1/demands/dishwasher?source=loxone").status_code == 204
    assert calls == ["dishwasher"]


def test_rest_standing_withdraw_triggers_notify_off(registry, monkeypatch):
    c, scheduler = _app_with_on_view(registry)
    calls = []
    monkeypatch.setattr(scheduler, "notify_off", lambda i: calls.append(i))
    assert c.delete("/api/v1/demands/waterheater?source=config").status_code == 204
    assert calls == ["waterheater"]


# -- #1 Medium 12: a client must not grow the registry and the MILP without limit --
def _client_with_capacity(tmp_path, max_demands):
    from fastapi.testclient import TestClient

    from flexd.registry import Registry
    from tests.parts import create_app
    from tests.test_scheduler import PLAN, FakeDriver, FakeView, make_scheduler

    registry = Registry(tmp_path / "demands.json", max_demands=max_demands)
    view = FakeView()
    scheduler = make_scheduler(registry, FakeDriver(result=PLAN), view)
    app = create_app(
        registry=registry,
        view=view,
        scheduler=scheduler,
        driver=FakeDriver(result=PLAN),
    )
    return TestClient(app), registry


def test_rest_register_beyond_max_demands_409(tmp_path):
    c, registry = _client_with_capacity(tmp_path, max_demands=1)
    assert c.post("/api/v1/demands", json=_payload(id="first")).status_code == 201
    r = c.post("/api/v1/demands", json=_payload(id="second"))
    assert r.status_code == 409
    assert "max_demands" in r.json()["detail"]
    assert registry.get("second") is None
    r = c.put("/api/v1/demands/second", json=_payload(id="second"))
    assert r.status_code == 409


def test_simple_register_beyond_max_demands_409(tmp_path):
    c, registry = _client_with_capacity(tmp_path, max_demands=1)
    params = dict(source="loxone", power_w=2000, energy_wh=1000)
    first = c.post("/simple/demands/register", params={**params, "id": "a"})
    assert first.status_code == 201
    r = c.post("/simple/demands/register", params={**params, "id": "b"})
    assert r.status_code == 409
    assert registry.get("b") is None


# -- #1 Lows: typo'd field is a 422, oversized or length-less bodies are refused --
def test_unknown_field_422(client, registry):
    r = client.post("/api/v1/demands", json=_payload(p_min_watt=500))
    assert r.status_code == 422
    assert ["body", "p_min_watt"] in [err["loc"] for err in r.json()["detail"]]
    assert registry.get("dishwasher") is None


def test_body_above_64kib_is_413(client, registry):
    body = _payload()
    body["note"] = "x" * (64 * 1024)
    r = client.post("/api/v1/demands", json=body)
    assert r.status_code == 413
    assert registry.get("dishwasher") is None


def test_body_within_limit_still_registers(client):
    assert client.post("/api/v1/demands", json=_payload()).status_code == 201


def test_chunked_body_without_length_is_411(client, registry):
    import json as _json

    def chunks():
        yield _json.dumps(_payload()).encode()

    r = client.post(
        "/api/v1/demands",
        content=chunks(),
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 411
    assert registry.get("dishwasher") is None


# -- #1 Lows: withdraw racing a template re-trigger ---------------------------------
def _client_with_templates_over(registry):
    from fastapi.testclient import TestClient

    from tests.parts import TemplateManager
    from tests.parts import create_app
    from tests.conftest import FakeStandingRegistry
    from tests.test_scheduler import PLAN, FakeDriver, FakeView, make_scheduler
    from tests.test_templates import TPL

    view = FakeView()
    scheduler = make_scheduler(registry, FakeDriver(result=PLAN), view)
    templates = TemplateManager([TPL], tz="UTC", registry=registry, default_ttl_s=3600)
    app = create_app(
        registry=registry,
        view=view,
        scheduler=scheduler,
        driver=FakeDriver(result=PLAN),
        standing=FakeStandingRegistry(),
        templates=templates,
    )
    return TestClient(app)


def test_template_retrigger_racing_withdraw_is_409_not_404(tmp_path):
    from tests.test_templates import WithdrawnMidRefresh

    client = _client_with_templates_over(WithdrawnMidRefresh(tmp_path / "d.json"))
    assert (
        client.post(
            "/api/v1/templates/dishwasher/start", json={"source": "ha"}
        ).status_code
        == 201
    )
    r = client.post("/api/v1/templates/dishwasher/start", json={"source": "ha"})
    assert r.status_code == 409
    assert "withdrawn" in r.json()["detail"]
    # a truly unknown template stays 404
    assert (
        client.post("/api/v1/templates/ghost/start", json={"source": "ha"}).status_code
        == 404
    )


# -- #1 Lows: corrections mis-scaled when the client's nominal_power_w differs ------
def test_rest_correction_energy_is_scaled_at_the_definition_power(tmp_path, caplog):
    import json
    import logging

    from fastapi.testclient import TestClient

    from flexd.config import StandingDefinition
    from flexd.registry import Registry
    from flexd.standing import StandingManager
    from tests.parts import create_app
    from tests.test_scheduler import PLAN, FakeDriver, FakeView, make_scheduler

    reg = Registry(tmp_path / "d.json")
    mgr = StandingManager(
        [
            StandingDefinition(
                id="waterheater",
                nominal_power_w=3000,
                daily_hours=5,
                window="06:00-22:00",
            )
        ],
        ledger_path=tmp_path / "ledger.json",
        tz="UTC",
        registry=reg,
        timestep_min=30,
    )
    view = FakeView()
    client = TestClient(
        create_app(
            registry=reg,
            view=view,
            scheduler=make_scheduler(reg, FakeDriver(result=PLAN), view),
            driver=FakeDriver(result=PLAN),
            standing=mgr,
        )
    )
    with caplog.at_level(logging.WARNING, logger="flexd.standing"):
        r = client.put(
            "/api/v1/demands/waterheater",
            json=_payload(
                id="waterheater",
                source="config",
                energy_target_wh=3000,
                nominal_power_w=2000,
            ),
        )
    assert r.status_code == 200
    assert r.json()["remaining_hours"] == 1.0  # 3000 Wh at the definition's 3000 W
    ledger = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    (entry,) = ledger.values()
    assert entry["day_target_override_h"] == 1.0
    assert any("2000" in r.message and "3000" in r.message for r in caplog.records)


def test_the_same_demand_again_costs_no_solve_and_no_write(tmp_path):
    from flexd.registry import Registry
    from tests.parts import actions
    from tests.test_scheduler import FakeDriver, FakeView, make_scheduler

    registry = Registry(tmp_path / "demands.json")
    asked, writes = [], []
    scheduler = make_scheduler(registry, FakeDriver(), FakeView())
    scheduler.notify_change = lambda: asked.append(1)
    scheduler.last_result = "ok"
    flexd = actions(registry=registry, view=FakeView(), scheduler=scheduler)
    first = make_demand()
    flexd.register(first)
    registry._save = lambda: writes.append(1)
    longer = first.expires_at + timedelta(hours=1)
    flexd.register(first.model_copy(update={"expires_at": longer}))
    assert (len(asked), len(writes)) == (1, 0)
    assert registry.get(first.id).expires_at == longer
    flexd.register(first.model_copy(update={"energy_target_wh": 900}))
    assert (len(asked), len(writes)) == (2, 1)


def test_announce_can_wait_for_the_start(tmp_path):
    house = House(tmp_path, [device("washer", ECO) | {"name": "Washer"}])
    with TestClient(house.flexd.web_app()) as web:
        url = "/api/v1/devices/washer/announce"
        need = web.post(url, json={"source": "ha", "wait_s": 5})
        assert need.status_code == 201 and need.json()["start_at"]
        assert need.json()["name"] == "Washer"
        again = web.post(url, json={"source": "ha", "wait_s": 5})
        same = need.json() | {"announced": "unchanged"}
        assert (again.status_code, again.json()) == (200, same)
        assert web.post(url, json={"source": "ha", "wait_s": 999}).status_code == 422


@pytest.mark.parametrize(
    "ready_by, step, delay",
    [
        ("18:00", 60, 4 * 60),  # the best start is at 10:45, in 3 h 45 min
        ("18:00", 15, 3 * 60 + 45),
        ("18:00", 1, 3 * 60 + 45),
        ("09:50", 60, 0),  # one hour would be ten minutes too late
        ("09:50", 45, 45),
    ],
)
def test_the_delay_to_set_on_a_machine(tmp_path, ready_by, step, delay):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer", ready_by=ready_by)
    house.cycle()
    web = TestClient(house.flexd.web_app())
    need = web.get(f"/api/v1/needs/washer?delay_step_min={step}").json()
    assert need["delay_min"] == delay, need["start_at"]
    assert "delay_min" not in web.get("/api/v1/needs/washer").json()
    taken = web.post("/api/v1/needs/washer/set", json={"in_min": need["delay_min"]})
    assert taken.json()["misses_ready_by"] is False
    assert house.start("washer") == house.now + timedelta(minutes=delay)


def test_a_rounded_delay_keeps_the_rules(tmp_path):
    house = House(tmp_path, [device("dryer", ECO, quiet=["22:00-07:20"])])
    web = TestClient(house.flexd.web_app())
    need = "/api/v1/needs/dryer?delay_step_min="
    house.announce("dryer", ready_by="09:30")
    house.cycle()
    assert house.start("dryer") == house.now + timedelta(minutes=30)
    assert web.get(need + "15").json()["delay_min"] == 30
    # now is too early, one hour too late
    assert web.get(need + "60").json()["delay_min"] is None


def test_waiting_for_one_machine_does_not_wait_for_others(tmp_path):
    house = House(tmp_path, [device("washer", ECO), device("dryer", ECO)])
    house.announce("washer")
    house.cycle()
    house.report("set", "washer", start="11:00")
    house.announce("dryer")
    with TestClient(house.flexd.web_app()) as web:
        before = len(house.driver.live)
        url = "/api/v1/devices/washer/announce"
        again = web.post(url, json={"source": "ha", "wait_s": 60})
        assert again.json()["state"] == "set" and len(house.driver.live) == before


def test_a_start_or_a_delay(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer")
    web = TestClient(house.flexd.web_app())
    for body in ({}, {"start": "now", "in_min": 5}, {"in_min": -1}):
        assert web.post("/api/v1/needs/washer/set", json=body).status_code == 422
    refused = web.post("/api/v1/needs/washer/set", json={"start": "suggested"})
    assert refused.status_code == 409 and "planning" in refused.json()["detail"]
    assert web.get("/api/v1/needs/dryer").status_code == 404
