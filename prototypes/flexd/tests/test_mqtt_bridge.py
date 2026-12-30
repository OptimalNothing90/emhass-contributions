import json
from datetime import datetime, timedelta, timezone

import pytest

from flexd.plan_view import PlanView
from flexd.registry import Registry
from tests.conftest import FakeStandingRegistry, demand_fields, make_demand
from tests.parts import MqttBridge, fake_parts
from tests.test_scheduler import PLAN

NOW_REAL = datetime.now(timezone.utc)


class FakePublisher:
    def __init__(self):
        self.published = []  # (topic, payload, retain)

    async def publish(self, topic, payload=None, retain=False, **kw):
        self.published.append((topic, payload, retain))


def bridge_on(registry, base_topic="flexd", **parts):
    pub = FakePublisher()
    b = MqttBridge(client=pub, base_topic=base_topic, **fake_parts(registry, **parts))
    return b, pub, registry


@pytest.fixture
def bridge(registry):
    return bridge_on(registry, standing=FakeStandingRegistry())


def demand_json(**kw):
    d = demand_fields()
    del d["id"], d["source"]  # the topic says who and what
    d["deadline"] = d["deadline"].isoformat()
    d["expires_at"] = d["expires_at"].isoformat()
    d.update(kw)
    return json.dumps(d)


def _error_topics(pub):
    return [t for t, _, _ in pub.published if t.endswith("/error")]


def _state(pub):
    return json.loads(next(p for t, p, _ in pub.published if t == "flexd/plan/state"))


async def test_intake_set(bridge):
    b, pub, registry = bridge
    await b.handle_message("flexd/demands/loxone/dishwasher/set", demand_json())
    assert registry.get("dishwasher").source == "loxone"


@pytest.mark.parametrize(
    "payload, named",
    [
        pytest.param("{not json", "", id="not json"),
        pytest.param("[1,2,3]", "", id="no object"),
        # #1 HIGH 3: json.loads accepts the Infinity token; the model must reject it
        pytest.param(
            demand_json(nominal_power_w=float("inf")),
            "nominal_power_w",
            id="infinite power",
        ),
        # #1 Lows: an unknown key is an error event, not a silent drop
        pytest.param(demand_json(p_min_watt=500), "p_min_watt", id="unknown key"),
    ],
)
async def test_refused_set_publishes_error_and_registers_nothing(
    bridge, payload, named
):
    b, pub, registry = bridge
    await b.handle_message("flexd/demands/loxone/dishwasher/set", payload)
    assert _error_topics(pub) == ["flexd/demands/loxone/dishwasher/error"]
    assert named in next(p for t, p, _ in pub.published if t.endswith("/error"))
    assert registry.get("dishwasher") is None


# -- Codex review 2026-10-16 finding 3 / plan review finding 1: explicit retained OFF --
async def test_delete_publishes_off_before_clearing(bridge):
    b, pub, registry = bridge
    await b.handle_message("flexd/demands/loxone/dishwasher/set", demand_json())
    pub.published.clear()
    await b.handle_message("flexd/demands/loxone/dishwasher/delete", "")
    assert registry.get("dishwasher") is None
    for name in ("on", "setpoint"):
        topic = f"flexd/plan/demands/dishwasher/{name}"
        msgs = [p for t, p, r in pub.published if t == topic and r]
        assert msgs[:1] == ["0"] and "" in msgs  # OFF first, then the empty clear


async def test_publish_plan_state(bridge):
    b, pub, registry = bridge
    registry.upsert(make_demand())
    await b.publish_plan(state="ok")
    topics = {t for t, _, _ in pub.published}
    assert "flexd/plan/state" in topics
    assert "flexd/plan/demands/dishwasher/setpoint" in topics
    assert "flexd/plan/demands/dishwasher/on" in topics
    assert all(r for _, _, r in pub.published)  # all retained
    assert _state(pub)["reason"] is None


async def test_publish_full_plan_when_present(bridge):
    b, pub, registry = bridge
    b._view.adopt(PLAN, {}, now=NOW_REAL)
    b._view.raw_plan = PLAN
    await b.publish_plan(state="ok")
    topics = {t for t, _, _ in pub.published}
    assert "flexd/plan/full" in topics


async def test_cross_source_ownership_error_event(bridge):
    b, pub, registry = bridge
    registry.upsert(make_demand())  # source loxone
    await b.handle_message("flexd/demands/homeassistant/dishwasher/set", demand_json())
    assert "flexd/demands/homeassistant/dishwasher/error" in _error_topics(pub)


async def test_standing_squat_error_event(bridge):
    b, pub, registry = bridge
    await b.handle_message("flexd/demands/loxone/waterheater/set", demand_json())
    assert "flexd/demands/loxone/waterheater/error" in _error_topics(pub)
    assert registry.get("waterheater") is None


async def test_standing_delete_requires_config_source(bridge):
    b, pub, registry = bridge
    await b.handle_message("flexd/demands/loxone/waterheater/delete", "")
    assert "flexd/demands/loxone/waterheater/error" in _error_topics(pub)
    assert b._actions._standing.done == []


async def test_standing_delete_config_source_marks_done(bridge):
    b, pub, registry = bridge
    await b.handle_message("flexd/demands/config/waterheater/delete", "")
    assert b._actions._standing.done == ["waterheater"]


async def test_delete_unknown_is_idempotent_no_error(bridge):
    b, pub, registry = bridge
    await b.handle_message("flexd/demands/loxone/ghost/delete", "")
    assert _error_topics(pub) == []


async def test_intake_refresh_bumps_expiry(bridge, monkeypatch):
    b, pub, registry = bridge
    await b.handle_message("flexd/demands/loxone/dishwasher/set", demand_json())
    old = registry.get("dishwasher").expires_at
    later = datetime.now(timezone.utc) + timedelta(minutes=1)
    monkeypatch.setattr("flexd.registry.utcnow", lambda: later)
    await b.handle_message("flexd/demands/loxone/dishwasher/refresh", "")
    assert registry.get("dishwasher").expires_at > old


async def test_intake_refresh_foreign_source_error_event(bridge):
    b, pub, registry = bridge
    await b.handle_message("flexd/demands/loxone/dishwasher/set", demand_json())
    await b.handle_message("flexd/demands/homeassistant/dishwasher/refresh", "")
    assert "flexd/demands/homeassistant/dishwasher/error" in _error_topics(pub)


async def test_topic_wins_over_payload_identity(bridge):
    b, pub, registry = bridge
    await b.handle_message(
        "flexd/demands/loxone/dishwasher/set", demand_json(id="other", source="evil")
    )
    assert registry.get("dishwasher").source == "loxone"
    assert registry.get("other") is None


async def test_clear_expired_publishes_off_before_clearing_even_when_never_mapped(
    bridge,
):
    # #1 Medium 11 remainder: an id withdrawn before it was ever mapped gets no
    # mapped-but-inactive OFF from publish_plan; the clear itself must say OFF first
    b, pub, registry = bridge
    assert "never-mapped" not in b._view.mapped_ids()
    await b.clear_expired(["never-mapped"])
    seq = [
        (t.rsplit("/", 1)[1], p)
        for t, p, r in pub.published
        if t.startswith("flexd/plan/demands/never-mapped/") and r
    ]
    assert seq[:2] == [("setpoint", "0"), ("on", "0")]
    assert seq[-2:] == [("setpoint", ""), ("on", "")]


async def test_foreign_topic_ignored(bridge):
    b, pub, registry = bridge
    await b.handle_message("other/topic/entirely", "x")
    await b.handle_message("flexd/plan/state", "x")  # own publish topic, not intake
    assert pub.published == []


async def test_standing_set_config_source_is_correction(bridge):
    b, pub, registry = bridge
    await b.handle_message(
        "flexd/demands/config/waterheater/set",
        demand_json(energy_target_wh=3000, nominal_power_w=2000),
    )
    assert b._actions._standing.corrections == [("waterheater", 3000, 2000)]
    assert registry.get("waterheater") is None


async def test_standing_set_config_zero_power_error_event(bridge):
    b, pub, registry = bridge
    await b.handle_message(
        "flexd/demands/config/waterheater/set",
        demand_json(energy_target_wh=3000, nominal_power_w=0),
    )
    assert "flexd/demands/config/waterheater/error" in _error_topics(pub)
    assert b._actions._standing.corrections == []


async def test_set_with_infinity_publishes_error_and_registers_nothing(bridge):
    # #1 HIGH 3: json.loads accepts the Infinity token; the model must reject it
    b, pub, registry = bridge
    payload = (
        '{"energy_target_wh":1200,"nominal_power_w":Infinity,'
        f'"deadline":"{(NOW_REAL + timedelta(hours=8)).isoformat()}",'
        f'"expires_at":"{(NOW_REAL + timedelta(hours=9)).isoformat()}"}}'
    )
    await b.handle_message("flexd/demands/loxone/inf/set", payload)
    assert registry.get("inf") is None
    topics = [t for t, _, _ in pub.published]
    assert "flexd/demands/loxone/inf/error" in topics


async def test_publish_plan_sends_off_for_mapped_but_expired_demand(bridge):
    b, pub, registry = bridge
    now = datetime.now(timezone.utc)
    registry.upsert(
        make_demand(
            deadline=now - timedelta(hours=2), expires_at=now - timedelta(hours=1)
        )
    )
    b._view.adopt(
        PLAN,
        {"dishwasher": {"slot": 0, "clamped": False, "nominal_power_w": 2000}},
        now=now,
    )
    await b.publish_plan(state="ok")
    assert ("flexd/plan/demands/dishwasher/on", "0", True) in pub.published
    assert ("flexd/plan/demands/dishwasher/setpoint", "0", True) in pub.published


async def test_publish_plan_sends_zero_for_a_demand_re_registered_after_the_solve(
    registry, tmp_path
):
    # #1 Lows: the adopted slot belongs to the withdrawn run, not to the new one
    view = PlanView(tmp_path / "adopted_plan.json", stale_after=timedelta(hours=2))
    b, pub, _ = bridge_on(registry, view=view)
    now = datetime(2026, 7, 5, 12, 0, tzinfo=timezone.utc)  # PLAN's first record
    saved = registry.upsert(
        make_demand(
            deadline=now + timedelta(hours=4),
            expires_at=now + timedelta(hours=5),
        )
    )
    view.adopt(
        PLAN,
        {
            "dishwasher": {
                "slot": 0,
                "clamped": False,
                "nominal_power_w": 2000,
                "revision": saved.revision - 1,  # solved for the withdrawn run
            }
        },
        now=now,
    )
    await b.publish_plan(state="ok", now=now + timedelta(minutes=2))
    assert ("flexd/plan/demands/dishwasher/on", "0", True) in pub.published
    assert ("flexd/plan/demands/dishwasher/setpoint", "0", True) in pub.published
    assert ("flexd/plan/demands/dishwasher/setpoint", "2000", True) not in pub.published


# -- #1 Medium 10: a multi-segment base_topic silently dropped every message --
@pytest.fixture
def nested_bridge(registry):
    return bridge_on(registry, "home/flexd", standing=FakeStandingRegistry())


async def test_nested_base_demand_set_delete(nested_bridge):
    b, pub, registry = nested_bridge
    await b.handle_message("home/flexd/demands/loxone/dishwasher/set", demand_json())
    assert registry.get("dishwasher").source == "loxone"
    await b.handle_message("home/flexd/demands/loxone/dishwasher/delete", "")
    assert registry.get("dishwasher") is None
    assert ("home/flexd/plan/demands/dishwasher/on", "0", True) in pub.published


async def test_nested_base_error(nested_bridge):
    b, pub, _ = nested_bridge
    await b.handle_message("home/flexd/demands/ha/ghost/set", "{")
    assert "home/flexd/demands/ha/ghost/error" in [t for t, _, _ in pub.published]


async def test_nested_base_ignores_partial_prefix_and_own_topics(nested_bridge):
    b, pub, registry = nested_bridge
    await b.handle_message("flexd/demands/loxone/dishwasher/set", demand_json())
    await b.handle_message("home/flexd/plan/state", "x")
    await b.handle_message("home/flexdx/demands/loxone/dishwasher/set", demand_json())
    assert registry.get("dishwasher") is None
    assert pub.published == []


# -- #1 Medium 12: registry capacity surfaces as an error event --
async def test_set_beyond_max_demands_publishes_error(tmp_path):
    registry = Registry(tmp_path / "demands.json", max_demands=1)
    b, pub, _ = bridge_on(registry)
    await b.handle_message("flexd/demands/loxone/first/set", demand_json())
    await b.handle_message("flexd/demands/loxone/second/set", demand_json())
    assert registry.get("second") is None
    errors = [(t, p) for t, p, _ in pub.published if t.endswith("/error")]
    assert errors and errors[0][0] == "flexd/demands/loxone/second/error"
    assert "max_demands" in errors[0][1]


async def test_publish_plan_state_stale_inputs(bridge):
    b, pub, _ = bridge
    await b.publish_plan(state="stale_inputs", reason="relay: HTTP 503: restarting")
    assert _state(pub) == {
        "state": "stale_inputs",
        "generated_at": None,
        "reason": "relay: HTTP 503: restarting",
    }


async def test_a_demand_withdrawn_while_emhass_plans_leaves_nothing_behind(bridge):
    b, pub, registry = bridge
    mapped = {"dishwasher": {"slot": 0, "clamped": False, "nominal_power_w": 2000}}
    b._view.adopt(PLAN, mapped, now=datetime.now(timezone.utc))
    await b.clear_expired(["dishwasher"])  # its end, and then the plan that has it
    await b.publish_plan(state="ok")
    last = {topic: payload for topic, payload, _ in pub.published}
    assert last["flexd/plan/demands/dishwasher/on"] == ""
    assert last["flexd/plan/demands/dishwasher/setpoint"] == ""
