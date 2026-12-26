"""F6: a consumer never acts on a wrong or outdated plan, whatever transport it uses."""

import asyncio
from itertools import groupby
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from flexd.aggregator import build_runtimeparams, grid_anchor
from flexd.emhass_driver import PlanRejected
from flexd.plan_view import PlanView
from flexd.runtime_params import StaleInputs
from flexd.transports import mqtt_bridge
from tests.parts import create_evcc_router
from tests.parts import MqttBridge
from tests.parts import create_app
from tests.conftest import (
    PROVIDER_FIRST_STEP,
    PROVIDER_GENERATED_AT,
    file_provider,
    make_demand,
    write_provider_doc,
)
from tests.test_mqtt_bridge import FakePublisher
from tests.test_scheduler import FakeDriver, FakeView, make_scheduler, plan_from

T0 = datetime(2026, 7, 5, 12, 0, tzinfo=timezone.utc)
STEP = timedelta(minutes=15)
CFG = dict(timestep_min=30, horizon_steps=48)


# -- one decision for every transport ----------------------------------------------------


class House:
    """One car planned for the whole hour, read through all four transports."""

    def __init__(self, registry, tmp_path, monkeypatch):
        self.now = T0
        monkeypatch.setattr(mqtt_bridge, "utcnow", self.clock)
        self.registry = registry
        self.view = PlanView(
            tmp_path / "plan.json", stale_after=2 * STEP, timestep=STEP
        )
        self.driver = FakeDriver(
            result=lambda: plan_from(
                grid_anchor(self.now, 15, "nearest"), watts=[4000] * 8, step_min=15
            )
        )
        self.scheduler = make_scheduler(
            registry, self.driver, self.view, timestep_min=15, clock=self.clock
        )
        app: FastAPI = create_app(
            registry=registry,
            view=self.view,
            scheduler=self.scheduler,
            driver=self.driver,
            clock=self.clock,
        )
        app.include_router(
            create_evcc_router(
                registry=registry,
                view=self.view,
                scheduler=self.scheduler,
                horizon=48 * STEP,
                clock=self.clock,
            )
        )
        self.client = TestClient(app)
        self.publisher = FakePublisher()
        self.bridge = MqttBridge(
            client=self.publisher,
            base_topic="flexd",
            registry=registry,
            view=self.view,
            scheduler=self.scheduler,
        )

    def clock(self):
        return self.now

    def ask_evcc(self):
        """The same car and the same goal at 14:00 with every call, as evcc sends it."""
        gone = (self.now - T0) // STEP
        slots = 8 - gone
        first = 900 - int((self.now - T0 - gone * STEP).total_seconds())
        car = {"s_min": 0, "s_max": 60000, "s_initial": 0, "c_min": 1400}
        car |= {"c_max": 4000, "d_max": 0, "s_goal": [0] * (slots - 1) + [7600]}
        series = {
            "dt": [first] + [900] * (slots - 1),
            "gt": [100] * slots,
            "ft": [0] * slots,
        }
        series |= {"p_N": [0.0003] * slots, "p_E": [0.0001] * slots}
        body = {"batteries": [car], "time_series": series}
        return self.client.post("/optimize/charge-schedule", json=body)

    def answers(self) -> dict[str, tuple[bool, str | None]]:
        """transport -> (may the car charge now, state word)"""
        rest = self.client.get("/api/v1/plan/demands/evcc-0").json()
        whole = self.client.get("/api/v1/plan").json()["flexd_meta"]["state"]
        assert whole == rest["state"]
        get = lambda path: self.client.get(f"/simple/{path}").text  # noqa: E731
        self.publisher.published.clear()
        asyncio.run(self.bridge.publish_plan(now=self.now))
        mqtt = {topic: value for topic, value, _ in self.publisher.published}
        simple = (get("demands/evcc-0/on") == "1", get("status"))
        evcc = self.ask_evcc()  # last: it may solve
        charging = evcc.status_code == 200 and (
            evcc.json()["batteries"][0]["charging_power"][0] > 0
        )
        return {
            "rest": (rest["on"], rest["state"]),
            "simple": simple,
            "mqtt": (
                mqtt["flexd/plan/demands/evcc-0/on"] == "1",
                json.loads(mqtt["flexd/plan/state"])["state"],
            ),
            "evcc": (charging, rest["state"]),  # evcc's contract has no state word
        }


FAILURES = {
    "rejected": PlanRejected("infeasible"),
    "down": httpx.ConnectError("gone"),
    "stale_inputs": StaleInputs("document too old"),
}


@pytest.fixture
def house(registry, tmp_path, monkeypatch):
    house = House(registry, tmp_path, monkeypatch)
    assert house.ask_evcc().status_code == 200
    return house


@pytest.mark.parametrize("result", ["ok", *FAILURES])
@pytest.mark.parametrize("age_min, may_act", [(0, True), (29, True), (30, False)])
def test_four_transports_one_answer(house, result, age_min, may_act):
    """A failed cycle leaves the plan in force until two steps after its adoption."""
    for minute in range(0, age_min, 10):  # evcc keeps calling
        house.now = T0 + timedelta(minutes=minute)
        assert house.ask_evcc().status_code == 200
    house.now = T0 + timedelta(minutes=age_min)
    if result != "ok":
        house.driver.error = FAILURES[result]
        assert asyncio.run(house.scheduler.run_once()) == result
    word = result if result != "ok" else ("ok" if may_act else "stale")
    answers = house.answers()
    if result == "ok" and not may_act:
        # evcc's own call solves again and gets a fresh plan: that is the one exception
        assert answers.pop("evcc")[0] is True
    assert answers == {name: (may_act, word) for name in answers}


def test_new_demand_after_a_failed_solve_is_pending_not_ok(house):
    """The adopted plan is good, the solve with the pump in it is not."""
    house.registry.upsert(
        make_demand(
            id="pump",
            deadline=T0 + timedelta(hours=2),
            expires_at=T0 + timedelta(hours=3),
        )
    )
    house.driver.error = FAILURES["rejected"]
    asyncio.run(house.scheduler.run_once())
    pump = house.client.get("/api/v1/plan/demands/pump").json()
    assert (pump["on"], pump["pending"], pump["state"]) == (False, True, "rejected")
    assert house.client.get("/simple/status").text == "rejected"
    assert house.client.get("/simple/demands/pump/on").text == "0"


def test_skipped_is_said_everywhere(registry, tmp_path, monkeypatch):
    house = House(registry, tmp_path, monkeypatch)
    asyncio.run(house.scheduler.run_once())
    assert house.client.get("/simple/status").text == "skipped"
    state = house.client.get("/api/v1/plan").json()["flexd_meta"]["state"]
    assert state == "skipped"


# -- every setpoint carries its end --------------------------------------------------------


def test_setpoint_ends_with_the_block_the_deadline_or_the_plan(
    registry, tmp_path, monkeypatch
):
    house = House(registry, tmp_path, monkeypatch)
    d = make_demand(
        deadline=T0 + timedelta(minutes=20), expires_at=T0 + timedelta(hours=3)
    )
    registry.upsert(d)
    house.driver.result = plan_from(T0, watts=[2000, 2000, 0, 0], step_min=15)
    asyncio.run(house.scheduler.run_once())
    url = "/api/v1/plan/demands/dishwasher"
    assert house.client.get(url).json()["valid_until"] == "2026-07-05T12:20:00+00:00"
    assert house.client.get("/simple/demands/dishwasher/valid_for_s").text == "1200"
    later = d.model_copy(update={"deadline": T0 + timedelta(hours=2)})
    registry.upsert(later, now=house.now)
    assert house.client.get(url).json()["valid_until"] == "2026-07-05T12:30:00+00:00"
    house.now = T0 + timedelta(minutes=30)
    assert house.client.get(url).json()["on"] is False
    assert house.client.get("/simple/demands/dishwasher/valid_for_s").text == "0"


class PropertyPublisher(FakePublisher):
    def __init__(self):
        super().__init__()
        self.expiry = {}

    async def publish(self, topic, payload=None, retain=False, properties=None):
        await super().publish(topic, payload, retain)
        self.expiry[topic] = getattr(properties, "MessageExpiryInterval", None)


@pytest.mark.parametrize("mqtt5", [True, False])
async def test_mqtt_value_expires_and_is_switched_off_at_its_end(
    registry, tmp_path, mqtt5
):
    """No cycle and no message in between: the bridge says OFF when the time is over."""
    now = datetime.now(timezone.utc)
    registry.upsert(
        make_demand(
            deadline=now + timedelta(seconds=0.4), expires_at=now + timedelta(hours=1)
        )
    )
    view = PlanView(tmp_path / "p.json", stale_after=timedelta(hours=1))
    mapping = {"dishwasher": {"slot": 0}}
    view.adopt(plan_from(now, watts=[2000, 2000]), mapping, now=now)
    pub = PropertyPublisher()
    bridge = MqttBridge(
        client=pub,
        base_topic="flexd",
        registry=registry,
        view=view,
        scheduler=make_scheduler(registry, FakeDriver(), view),
        message_expiry=mqtt5,
    )
    await bridge.publish_plan(state="ok")
    topic = "flexd/plan/demands/dishwasher/"
    last = {t: p for t, p, _ in pub.published}
    assert last[topic + "on"] == "1"
    end = datetime.fromisoformat(last[topic + "valid_until"])
    assert abs(end - now - timedelta(seconds=0.4)) < timedelta(milliseconds=1)
    assert pub.expiry[topic + "on"] == (1 if mqtt5 else None)
    await asyncio.sleep(0.6)
    last = {t: p for t, p, _ in pub.published}
    assert last[topic + "on"] == last[topic + "setpoint"] == "0"
    assert pub.expiry[topic + "on"] is None  # an OFF never expires


def bridge_for(registry, view, publisher, driver=None):
    return MqttBridge(
        client=publisher,
        base_topic="flexd",
        registry=registry,
        view=view,
        scheduler=make_scheduler(registry, driver or FakeDriver(), view),
    )


def soon(registry, tmp_path, watts, step_s=0.4, begin_s=0.0, **kw):
    """A plan with steps of a fraction of a second, to watch the bridge's timer."""
    now = datetime.now(timezone.utc)
    step = timedelta(seconds=step_s)
    registry.upsert(
        make_demand(
            deadline=now + timedelta(hours=1), expires_at=now + timedelta(hours=1), **kw
        )
    )
    view = PlanView(tmp_path / "p.json", stale_after=timedelta(hours=1), timestep=step)
    first = now + timedelta(seconds=begin_s)
    records = [
        {"timestamp": (first + i * step).isoformat(), "P_deferrable0": w}
        for i, w in enumerate(watts)
    ]
    plan = {"plan": records, "generated_at": now.isoformat()}
    view.adopt(plan, {"dishwasher": {"slot": 0, "revision": 1}}, now=now)
    return view


async def test_mqtt_follows_the_plan_between_cycles(registry, tmp_path):
    """Off until the plan begins, then a change of power, then the end."""
    view = soon(registry, tmp_path, [700, 2000, 0], begin_s=0.4, modulating=True)
    pub = FakePublisher()
    bridge = bridge_for(registry, view, pub)
    await bridge.publish_plan()
    await asyncio.sleep(1.5)
    topic = "flexd/plan/demands/dishwasher/setpoint"
    sent = [p for t, p, _ in pub.published if t == topic]
    # an off that is said twice, on a busy machine, does no harm
    assert [value for value, _ in groupby(sent)] == ["0", "700", "2000", "0"]


async def test_an_older_on_never_overtakes_an_off(registry, tmp_path):
    """The plan is being sent while the demand is withdrawn."""
    view = soon(registry, tmp_path, [2000, 2000], step_s=60)

    class Slow(FakePublisher):
        async def publish(self, topic, payload=None, retain=False, **kw):
            await asyncio.sleep(0.01)
            await super().publish(topic, payload, retain)

    pub = Slow()
    bridge = bridge_for(registry, view, pub)
    sending = asyncio.create_task(bridge.publish_plan())
    await asyncio.sleep(0.025)  # state and valid_until are out, `on` is not
    registry.delete("dishwasher", source="loxone")
    await bridge.publish_off("dishwasher")
    await sending
    sent = [p for t, p, _ in pub.published if t.endswith("dishwasher/on")]
    assert sent == ["1", "0"]


async def test_reconnect_puts_right_what_the_broker_kept(registry, tmp_path):
    view = soon(registry, tmp_path, [2000, 2000], step_s=60)
    registry.delete("dishwasher", source="loxone")  # while the broker was away
    pub = FakePublisher()
    bridge = bridge_for(registry, view, pub)
    bridge._actions.scheduler.last_result = "rejected"
    bridge._actions.scheduler.last_reason = "no plan"
    await bridge.restore()
    last = {t: p for t, p, _ in pub.published}
    assert json.loads(last["flexd/plan/state"])["state"] == "rejected"
    assert [p for t, p, _ in pub.published if t.endswith("dishwasher/on")][-2:] == [
        "0",
        "",
    ]
    assert registry.pending_clear_ids() == []


async def test_mqtt_state_ages_without_a_cycle(registry, tmp_path):
    now = datetime.now(timezone.utc)
    view = PlanView(tmp_path / "p.json", stale_after=timedelta(seconds=0.3))
    view.adopt(plan_from(now), {}, now=now)
    pub = FakePublisher()
    await bridge_for(registry, view, pub).publish_plan()
    await asyncio.sleep(0.5)
    words = [
        json.loads(p)["state"] for t, p, _ in pub.published if t == "flexd/plan/state"
    ]
    assert words == ["ok", "stale"]


# -- plans that are no answer for the device ---------------------------------------------


@pytest.mark.parametrize(
    "fields, watts, fits",
    [
        ({}, 1200, False),  # EMHASS relaxed the on/off rule: 1200 W + 800 W
        ({}, 2000.004, True),
        ({"modulating": True}, 1200, True),
        ({"modulating": True, "p_min_w": 1400}, 1200, False),
        ({"modulating": True}, 2300, False),
    ],
)
async def test_plan_the_device_cannot_follow_is_rejected(registry, fields, watts, fits):
    registry.upsert(
        make_demand(
            deadline=T0 + timedelta(hours=4),
            expires_at=T0 + timedelta(hours=5),
            **fields,
        ),
        now=T0,
    )
    s = make_scheduler(
        registry, FakeDriver(result=plan_from(T0, [watts, 0])), FakeView()
    )
    assert await s.run_once(now=T0) == ("ok" if fits else "rejected")
    if not fits:
        assert "can only run at" in s.last_reason


def test_demand_with_a_lower_limit_waits_for_its_own_plan(house):
    """Declared again at 500 W while the plan still says 4000 W."""
    old = house.registry.get("evcc-0")
    house.registry.upsert(
        old.model_copy(update={"nominal_power_w": 500, "p_min_w": 0}), now=T0
    )
    got = house.client.get("/api/v1/plan/demands/evcc-0").json()
    assert (got["on"], got["pending"]) == (False, True)


def test_a_file_from_an_earlier_version_is_checked_before_use(tmp_path):
    view = PlanView(tmp_path / "p.json", stale_after=timedelta(hours=1))
    mapping = {"dishwasher": {"slot": 0, "anchor": T0.isoformat()}}
    view.adopt(plan_from(T0 + timedelta(minutes=30)), mapping, now=T0)
    again = PlanView(tmp_path / "p.json", stale_after=timedelta(hours=1))
    assert again.state(now=T0) == "no-run"


def test_the_plan_before_ends_with_its_own_time_and_run(tmp_path):
    half = timedelta(minutes=30)
    old = {"dishwasher": {"slot": 0, "revision": 1}}
    at = T0 + timedelta(minutes=20)
    for revision, on in ((1, True), (2, False)):
        view = PlanView(
            tmp_path / f"{revision}.json", stale_after=timedelta(minutes=22)
        )
        view.adopt(plan_from(T0), old, now=T0)
        new = {"dishwasher": {"slot": 0, "revision": revision}}
        view.adopt(plan_from(T0 + half), new, now=at)
        assert view.demand_view("dishwasher", now=at).on is on
        late = T0 + timedelta(minutes=22)
        assert view.demand_view("dishwasher", now=late).on is False
        hours = view.on_hours_elapsed("dishwasher", at, T0 + half)
        assert hours == pytest.approx(2 / 60 if on else 0)


# -- no field is stored and ignored -----------------------------------------------------


def payload_of(**kw):
    base = dict(deadline=T0 + timedelta(hours=4), expires_at=T0 + timedelta(hours=5))
    demand = make_demand(**{**base, **kw})
    return build_runtimeparams([demand], now=T0, extra={}, **CFG)[0]


def test_minimum_power_reaches_emhass():
    payload = payload_of(modulating=True, p_min_w=700, energy_target_wh=100)
    assert payload["minimum_power_of_deferrable_loads"] == [700]
    # at least one step at minimum power, or the energy could not be met
    assert payload["operating_hours_of_each_deferrable_load"] == [350 / 2000]
    assert "minimum_power_of_deferrable_loads" not in payload_of(modulating=True)


def test_not_interruptible_is_one_block():
    key = "set_deferrable_load_single_constant"
    assert payload_of(interruptible=False)[key] == [True]
    assert key not in payload_of()


def test_current_power_counts_inside_the_window_only():
    now = dict(current_power_w=1000)
    assert payload_of(**now)["def_current_power"] == [1000]
    later = payload_of(**now, window_start=T0 + timedelta(minutes=30))
    assert later["def_current_power"] == [0]
    # a measured value a little above nominal has no solution as it is
    assert payload_of(current_power_w=2040)["def_current_power"] == [2000]
    low = payload_of(current_power_w=300, modulating=True, p_min_w=700)
    assert low["def_current_power"] == [0]


@pytest.mark.parametrize(
    "energy, now_w, pin",
    [
        (100, 2000, 0),  # 350 Wh planned, the first step alone would take 1000
        (1100, 1500, 1500),  # 350 Wh left over, one step at minimum power
        (1050, 1500, 0),  # 300 Wh left over, less than such a step
        (1099, 1500, 1498),  # only rounding is in the way
        (1002, 2000, 2000),  # what is left is nothing
        (1000, 2000, 2000),
        (1700, 2000, 2000),
    ],
)
def test_current_power_never_makes_the_energy_unreachable(energy, now_w, pin):
    payload = payload_of(
        current_power_w=now_w, modulating=True, p_min_w=700, energy_target_wh=energy
    )
    assert payload["def_current_power"] == [pin]


def test_a_running_block_is_told_to_emhass_by_its_state():
    payload = payload_of(interruptible=False, current_power_w=2000)
    assert payload["def_current_state"] == [True]
    assert "def_current_state" not in payload_of(interruptible=False)


@pytest.mark.parametrize(
    "field, words",
    [
        ({"priority": 3}, "priority is not supported"),
        ({"flexibility": "committed"}, "flexibility is not supported"),
        ({"interruptible": False, "modulating": True}, "needs modulating=false"),
    ],
)
def test_what_emhass_cannot_express_is_refused(field, words):
    with pytest.raises(ValidationError, match=words):
        make_demand(**field)
    doc = {**make_demand().model_dump(mode="json"), **field}
    restored = type(make_demand()).model_validate(doc, context={"persisted": True})
    assert restored.id == "dishwasher"  # an update never throws registered demands away


def test_shortened_first_step_is_not_passed_on():
    extra = {"first_time_step_effective_time": "2026-07-05T12:05:00Z", "soc_init": 0.5}
    payload, _ = build_runtimeparams([], now=T0, extra=extra, **CFG)
    assert "first_time_step_effective_time" not in payload


# -- provider documents --------------------------------------------------------------------

TWO = {"number_of_batteries": 2}
ONES = [1] * 48


async def fetch(tmp_path, **doc):
    provider = file_provider(write_provider_doc(tmp_path, **doc))
    return await provider.fetch(
        now=PROVIDER_GENERATED_AT, first_step_start=PROVIDER_FIRST_STEP
    )


@pytest.mark.parametrize(
    "doc",
    [
        {**TWO, "battery_availability": [None, ONES]},
        {"battery_availability": [None, ONES], "soc_init": [0.4, 0.6]},
        {"battery_availability": ONES},
        {**TWO, "soc_init": [0.4, 0.6]},
        {"capacity_charge_current_interval_history": [1200, 900]},
        {"deferrable_load_groups": [{"names": ["battery0", "deferrable0"]}]},
    ],
)
async def test_lists_with_the_right_shape_pass(tmp_path, doc):
    params = await fetch(tmp_path, **doc)
    assert all(params[k] == v for k, v in doc.items())


@pytest.mark.parametrize(
    "doc, words",
    [
        ({**TWO, "battery_availability": [None, [1] * 47]}, r"\[1\] has 47 entries"),
        ({**TWO, "soc_init": [0.4]}, "soc_init has 1 entries"),
        ({"soc_init": [0.4, 0.6], "soc_final": [0.5]}, "soc_final has 1 entries"),
        ({"first_step_start": None}, "first_step_start missing"),
        ({"load_cost_forecast": [0.3] * 47}, "prediction_horizon is 48"),
        ({"load_cost_forecast": str([0.3] * 48)}, "a text that holds a list"),
        ({**TWO, "battery_availability": ONES}, "says 2 batteries"),
    ],
)
async def test_lists_with_the_wrong_shape_are_stale(tmp_path, doc, words):
    with pytest.raises(StaleInputs, match=words):
        await fetch(tmp_path, **doc)
