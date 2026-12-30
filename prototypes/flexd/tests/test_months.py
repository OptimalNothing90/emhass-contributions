"""Running for months: a broker that comes and goes, and a full disk."""

import asyncio
import contextlib
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import aiomqtt
import pytest
from fastapi.testclient import TestClient

from flexd import registry, storage
from flexd.aggregator import PowerGroup
from flexd.config import MqttConfig
from flexd.errors import NotKept
from flexd.joint import JointPlanner
from flexd.plan_check import can_draw
from flexd.registry import Registry
from flexd.transports import mqtt_bridge
from flexd.transports.mqtt_bridge import MqttBridge, MqttLink
from flexd.transports.rest_api import create_app
from tests.conftest import make_demand
from tests.house import ECO, House, device
from tests.parts import actions
from tests.test_scheduler import PLAN, FakeDriver, FakeView, make_scheduler

STEP = timedelta(minutes=30)
PUMP = {
    "id": "pump",
    "nominal_power_w": 500,
    "daily_hours": 2,
    "window": ["00:00", "23:59"],
}


class Broker:
    """One that forgets everything when it restarts, and can hang up on flexd."""

    def __init__(self):
        self.kept, self.events, self.commands = {}, [], []
        self.up = asyncio.Event()
        self.up.set()
        self.connections = 0
        self.fails = 0

    def __call__(self, *args, **options):
        broker = self

        class Client:
            async def __aenter__(self):
                await broker.up.wait()
                broker.connections += 1
                self.number = broker.connections
                return self

            async def __aexit__(self, *exc):
                return False

            @property
            def is_gone(self):
                return not broker.up.is_set() or self.number != broker.connections

            async def publish(self, topic, payload=None, retain=False, **kw):
                if self.is_gone or broker.fails:
                    broker.fails = max(0, broker.fails - 1)
                    raise aiomqtt.MqttError("The client is not currently connected.")
                if retain:
                    broker.kept[topic] = payload
                else:
                    broker.events.append((topic, payload))

            async def subscribe(self, topic):
                pass

            @property
            async def messages(self):
                for message in broker.commands:
                    yield message
                while not self.is_gone:
                    await asyncio.sleep(0.01)
                raise aiomqtt.MqttError("Disconnected during message iteration")

        return Client()

    def restarts(self):
        self.kept.clear()
        self.up.clear()


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(mqtt_bridge, "SETTLE_S", 0.01)
    monkeypatch.setattr(mqtt_bridge, "RETRY_S", 0.05)


@contextlib.asynccontextmanager
async def linked(flexd, broker):
    link = MqttLink(MqttConfig(discovery_prefix="homeassistant"), flexd)
    link._connect = broker
    running = asyncio.create_task(link.run())
    try:
        yield link
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


async def until(true):
    async with asyncio.timeout(5):
        while not true():
            await asyncio.sleep(0.01)


def is_online(broker):
    return lambda: broker.kept.get("flexd/availability") == "online"


async def test_a_broker_that_forgets_everything_gets_everything_again(tmp_path, quick):
    house = House(tmp_path, [device("dishwasher", ECO), device("washer", ECO)])
    house.announce("dishwasher")
    await house.scheduler.run_once()
    broker = Broker()
    async with linked(house.actions, broker):
        await until(is_online(broker))
        before = dict(broker.kept)
        assert before["flexd/plan/full"] and before["flexd/plan/messages"]
        assert "homeassistant/device/flexd_dishwasher/config" in before
        broker.restarts()
        await asyncio.sleep(0.05)
        broker.up.set()
        await until(is_online(broker))
        assert broker.kept == before


async def test_a_connection_that_is_gone_says_nothing_more(tmp_path, quick, caplog):
    """The house's broker hangs up every half an hour; the timer of the old connection
    failed at the next change of the plan, long after the new one had sent everything."""
    house = House(tmp_path, [device("dishwasher", ECO)])
    house.announce("dishwasher")
    await house.scheduler.run_once()
    broker = Broker()
    async with linked(house.actions, broker) as link:
        await until(is_online(broker))
        old = link.bridge
        old._wake_at(datetime.now(UTC) + timedelta(seconds=0.3))
        timer = old._timer
        broker.restarts()
        await asyncio.sleep(0.05)
        broker.up.set()
        await until(lambda: link.bridge not in (None, old))
        await asyncio.sleep(0.4)
        assert timer.cancelled()
        assert "at a change of the plan failed" not in caplog.text


async def test_a_change_that_could_not_be_sent_is_sent_a_little_later(tmp_path, quick):
    """The connection stands, only this once the broker did not answer."""
    house = House(tmp_path, [device("dishwasher", ECO)])
    await house.scheduler.run_once()
    broker = Broker()
    bridge = MqttBridge(client=broker(), base_topic="flexd", actions=house.actions)
    await bridge._client.__aenter__()
    broker.fails = 1
    bridge._wake_at(datetime.now(UTC))
    await until(lambda: "flexd/plan/devices/dishwasher/phase" in broker.kept)
    bridge.close()


async def test_a_start_that_is_over_is_taken_back_although_a_publish_failed(tmp_path):
    """ "1" for the washer went out, then the broker failed, then the washer ran: what
    was sent before is "0", but not what the broker has."""
    house = House(tmp_path, [device("washer", ECO)])
    broker = Broker()
    client = broker()
    await client.__aenter__()
    bridge = MqttBridge(client=client, base_topic="flexd", actions=house.actions)
    topic = "flexd/plan/devices/washer/start_now"
    await bridge.send_devices()
    known = list(bridge._devices)
    assert broker.kept[topic] == "0"
    bridge._devices[topic] = ("1", None)  # as if it had been due a moment ago
    bridge._devices[known[-1]] = ("other", None)
    broker.kept[topic] = "1"
    broker.fails = 1
    with pytest.raises(aiomqtt.MqttError):
        await bridge.send_devices()
    await bridge.send_devices()
    assert broker.kept[topic] == "0"


async def test_a_cycle_that_ends_while_the_broker_comes_back_is_told(tmp_path, quick):
    flexd = with_plan(tmp_path)
    broker = Broker()
    link = MqttLink(MqttConfig(), flexd, client_factory=broker)
    restore = MqttBridge.restore

    async def slow(self):
        await restore(self)
        flexd.scheduler.last_result = "rejected"
        await link.publish("rejected", [], "why")  # nobody to tell yet

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(MqttBridge, "restore", slow)
        running = asyncio.create_task(link.run())
        await until(is_online(broker))
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
    assert json.loads(broker.kept["flexd/plan/state"])["state"] == "rejected"


def with_plan(tmp_path):
    kept = Registry(tmp_path / "demands.json", save_debounce_s=60)
    view = FakeView()
    scheduler = make_scheduler(kept, FakeDriver(result=PLAN), view)
    return actions(registry=kept, view=view, scheduler=scheduler)


async def test_a_plan_that_is_none_any_more_goes_from_the_broker(tmp_path):
    broker = Broker()
    broker.kept["flexd/plan/full"] = '{"plan": []}'
    client = broker()
    await client.__aenter__()
    flexd = with_plan(tmp_path)
    await MqttBridge(client=client, base_topic="flexd", actions=flexd).restore()
    assert broker.kept["flexd/plan/full"] == ""


async def test_the_end_of_a_run_is_told_although_the_broker_was_away(tmp_path, quick):
    house = House(tmp_path, [device("dishwasher", ECO)])
    house.announce("dishwasher")
    await house.scheduler.run_once()
    house.report("running", "dishwasher", source="page")
    broker = Broker()
    async with linked(house.actions, broker):
        await until(is_online(broker))
        broker.restarts()
        await asyncio.sleep(0.05)
        house.report("done", "dishwasher")
        broker.up.set()
        await until(is_online(broker))
    told = [json.loads(p) for t, p in broker.events if t.endswith("/event")]
    assert [e["event"] for e in told] == ["done"]


@pytest.mark.parametrize("action", ["delete", "refresh"])
async def test_a_command_the_broker_has_kept_is_not_followed(tmp_path, action):
    flexd = with_plan(tmp_path)
    flexd.register(make_demand(source="ha"))
    calls = []
    flexd.withdraw = flexd.refresh = lambda *a, **kw: calls.append(a)
    broker = Broker()
    topic = f"flexd/demands/ha/{flexd.registry.list_active()[0].id}/{action}"
    for kept in (True, False):
        broker.commands = [SimpleNamespace(topic=topic, payload=b"", retain=kept)]
        client = broker()
        await client.__aenter__()
        listening = asyncio.create_task(
            MqttBridge(client=client, base_topic="flexd", actions=flexd).listen()
        )
        await asyncio.sleep(0.05)
        listening.cancel()
        assert len(calls) == (0 if kept else 1)


async def test_nothing_of_a_machine_stays_at_the_broker(tmp_path):
    """Its topics are listed for sending and for clearing."""
    house = House(tmp_path, [device("dishwasher", ECO)])
    house.announce("dishwasher")
    await house.scheduler.run_once()
    broker = Broker()
    client = broker()
    await client.__aenter__()
    bridge = MqttBridge(
        client=client,
        base_topic="flexd",
        actions=house.actions,
        discovery_prefix="homeassistant",
    )
    await bridge.restore()
    bridge._wake_at(None)
    its = {t for t in broker.kept if "dishwasher" in t}
    assert len(its) > 8
    await bridge._clear("dishwasher")
    assert {broker.kept[t] for t in its} == {""}


# -- the disk -----------------------------------------------------------------------------


@pytest.fixture
def disk(monkeypatch):
    """disk.is_full: nothing can be written."""
    state, make = SimpleNamespace(is_full=False), storage.tempfile.mkstemp

    def mkstemp(*args, **kwargs):
        if state.is_full:
            raise OSError(28, "No space left on device")
        return make(*args, **kwargs)

    monkeypatch.setattr(storage.tempfile, "mkstemp", mkstemp)
    return state


def test_a_full_disk_costs_no_plan(tmp_path, disk):
    """Nobody waits for the answer: what has ended, what is cleared, the house's own."""
    house = House(tmp_path, [device("dishwasher", ECO)], standing_demands=[PUMP])
    soon = {"deadline": house.now + 3 * STEP, "expires_at": house.now + STEP}
    house.registry.upsert(make_demand(source="ha", **soon), now=house.now)
    house.registry.upsert(make_demand(id="gone", source="ha", **soon), now=house.now)
    house.registry.delete("gone", "ha")
    house.announce("dishwasher")
    disk.is_full = True
    house.now += 2 * STEP
    assert house.cycle() == "ok"
    assert {d.id for d in house.registry.list_active(house.now)} == {"pump"}
    assert house.start("dishwasher")
    disk.is_full = False
    house.registry.close()
    assert Registry(tmp_path / "demands.json").get("pump")


def test_a_refresh_counts_and_is_written_when_there_is_room(
    tmp_path, disk, monkeypatch
):
    monkeypatch.setattr(registry, "WRITE_AGAIN_S", 0.05)
    kept = Registry(tmp_path / "demands.json", save_debounce_s=0)
    demand = kept.upsert(make_demand(ttl_s=60))
    disk.is_full = True
    later = kept.refresh(
        demand.id, demand.source, demand.expires_at - timedelta(seconds=30)
    )
    disk.is_full = False
    kept._flush_timer.join(5)
    known = Registry(tmp_path / "demands.json").get(demand.id)
    assert known.expires_at == later.expires_at > demand.expires_at


def test_a_flexd_that_has_ended_writes_nothing_more(tmp_path, disk, monkeypatch):
    """It starts again with EMHASS's new settings, in the same process."""
    monkeypatch.setattr(registry, "WRITE_AGAIN_S", 0.05)
    old = Registry(tmp_path / "demands.json", save_debounce_s=60)
    demand = old.upsert(make_demand(ttl_s=60))
    old.refresh(demand.id, demand.source)
    disk.is_full = True
    old.close()
    disk.is_full = False
    new = Registry(tmp_path / "demands.json")
    new.upsert(make_demand(id="new"))
    old.sweep(demand.expires_at)  # a thread that was still at work
    time.sleep(0.2)
    assert Registry(tmp_path / "demands.json").get("new")


def test_a_start_its_meter_has_seen_is_said_again(tmp_path, disk):
    house = House(tmp_path, [device("dishwasher", ECO)])
    house.announce("dishwasher")
    house.actions.reading("dishwasher", 1.0)
    disk.is_full = True
    for minute in range(12):
        house.now += timedelta(minutes=1)
        house.actions.reading("dishwasher", 2000.0)
    assert house.view_of("dishwasher")["state"] != "running"
    disk.is_full = False
    house.now += timedelta(minutes=1)
    house.actions.reading("dishwasher", 2000.0)
    assert house.view_of("dishwasher")["state"] == "running"


@pytest.mark.parametrize("said", ["done", "correct"])
def test_what_is_refused_has_not_happened(tmp_path, disk, said):
    house = House(tmp_path, [device("dishwasher", ECO)], standing_demands=[PUMP])
    house.cycle()
    before = house.registry.get("pump").energy_target_wh
    disk.is_full = True
    with pytest.raises(NotKept):
        if said == "done":
            house.scheduler._standing.mark_done("pump", house.now)
        else:
            house.scheduler._standing.correct("pump", now=house.now, remaining_wh=100)
    disk.is_full = False
    house.cycle()
    assert house.registry.get("pump").energy_target_wh == before


def test_a_client_that_calls_itself_config_is_told_the_truth(tmp_path, disk):
    kept = Registry(tmp_path / "demands.json")
    disk.is_full = True
    with pytest.raises(NotKept):
        kept.upsert(make_demand(source="config"))
    assert kept.list_active() == []


def test_a_short_file_that_fits_does_not_hide_a_full_disk(tmp_path, monkeypatch):
    def nearly_full(path, text, backup):
        if len(text) > 1000:
            raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "_replace", nearly_full)
        assert not storage.write_json(tmp_path / "plan.json", "x" * 2000, needed=False)
        assert storage.write_json(tmp_path / "last_cycle.json", "x")
        assert "plan.json" in storage.problem
    assert storage.write_json(tmp_path / "plan.json", "x" * 1900)
    assert storage.problem is None


def test_everybody_hears_why_nothing_was_saved(tmp_path, disk):
    house = House(tmp_path, [device("dishwasher", ECO)])
    disk.is_full = True
    client = TestClient(create_app(house.actions))
    answer = client.post("/api/v1/devices/dishwasher/announce", json={"source": "me"})
    assert answer.status_code == 507
    assert "No space left on device" in answer.json()["detail"]
    assert house.actions.list_needs() == []
    status = client.get("/api/v1/status").json()
    assert status["problem"]["code"] == "disk"
    assert "No space left" in status["problem"]["details"]
    disk.is_full = False
    client.post("/api/v1/devices/dishwasher/announce", json={"source": "me"})
    problem = client.get("/api/v1/status").json()["problem"]
    assert problem is None or problem["code"] != "disk"


@pytest.mark.parametrize(
    ("watts", "fits"),
    [(0, True), (1350, True), (1280, False), (11100, True), (11200, False)],
)
def test_what_is_adopted_is_also_given_out(watts, fits):
    """A car: 1.4 to 11 kW."""
    assert can_draw(watts, 11000, 1400) is fits


@pytest.mark.parametrize(
    ("second", "result"), [(1000.0, "ok"), (0.7, "ok"), (1500.0, "without")]
)
async def test_a_group_of_plain_demands_is_checked_too(tmp_path, second, result):
    """EMHASS says that all is well; the two may draw 2 kW together."""
    now = datetime(2026, 7, 5, 12, tzinfo=UTC)
    kept = Registry(tmp_path / "demands.json")
    for name in ("pump", "heater"):
        kept.upsert(
            make_demand(
                id=name,
                nominal_power_w=1500,
                energy_target_wh=750,
                deadline=now + 4 * STEP,
                expires_at=now + 5 * STEP,
                modulating=True,
            ),
            now=now,
        )
    rows = [
        {
            "timestamp": (now + k * STEP).isoformat(),
            "optim_status": "Optimal",
            "P_deferrable0": 1500.0 if second < 1 else 1000.0,
            "P_deferrable1": second,
        }
        for k in range(48)
    ]
    driver = FakeDriver(result=PLAN | {"plan": rows})
    group = PowerGroup(
        "cellar", 1500 if second < 1 else 2000, frozenset({"pump", "heater"})
    )
    planner = JointPlanner(driver=driver, step=STEP, horizon_steps=48, groups=(group,))
    scheduler = make_scheduler(kept, driver, FakeView(), joint=planner)
    assert await scheduler.run_once(now=now) == "ok"
    # EMHASS's answer is the same without the heater, and then nobody misses the limit
    assert {*scheduler.unmet.runs} == ({"pump"} if result == "without" else set())
    assert result != "without" or "cellar would draw" in scheduler.unmet.why
