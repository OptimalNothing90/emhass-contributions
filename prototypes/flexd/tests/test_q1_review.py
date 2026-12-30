"""Q1: what a refactoring must not change, as the review found it."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from flexd import config, main, storage
from flexd.aggregator import PowerGroup, Sequence
from flexd.config import FlexdConfig, agree_with_emhass, settings
from flexd.plan_check import PlanStartMoved, check_solution
from flexd.registry import Registry
from tests.conftest import make_demand, read_crumb
from tests.house import ECO, House, device
from tests.parts import MqttBridge, actions
from tests.test_scheduler import PLAN, FakeDriver, FakeView, make_scheduler
from tests.test_start import EMHASS, Emhass, bare


class Broker:
    """What a broker keeps, and in which order things came."""

    def __init__(self, messages=()):
        self.log, self.kept, self.waiting = [], {}, list(messages)

    async def publish(self, topic, payload=None, retain=False, **kw):
        self.log.append(("publish", topic, payload))
        if retain:
            self.kept[topic] = payload

    async def subscribe(self, topic):
        self.log.append(("subscribe", topic, None))

    @property
    async def messages(self):
        for message in self.waiting:
            yield message
        await asyncio.sleep(60)


def parts(tmp_path, **kw):
    registry = Registry(tmp_path / "demands.json", save_debounce_s=60)
    scheduler = make_scheduler(registry, FakeDriver(result=PLAN), FakeView(), **kw)
    asked = []
    scheduler.notify_change = lambda: asked.append(1)
    scheduler.last_result = "ok"
    flexd = actions(registry=registry, view=FakeView(), scheduler=scheduler)
    return flexd, asked


# -- declared again ------------------------------------------------------------------------


def test_a_shorter_life_is_a_change_and_on_disk_at_once(tmp_path):
    flexd, asked = parts(tmp_path)
    first = make_demand()
    flexd.register(first)
    sooner = datetime.now(UTC) + timedelta(minutes=1)
    flexd.register(first.model_copy(update={"expires_at": sooner}))
    assert len(asked) == 2  # MQTT consumers learn the earlier end
    again = Registry(tmp_path / "demands.json")
    assert again.get(first.id).expires_at == sooner


def test_the_same_demand_after_a_failed_cycle_is_solved(tmp_path):
    flexd, asked = parts(tmp_path)
    first = make_demand()
    flexd.register(first)
    flexd.register(first)
    assert len(asked) == 1
    flexd.scheduler.last_result = "down"
    flexd.register(first)
    assert len(asked) == 2


# -- MQTT ----------------------------------------------------------------------------------


async def test_a_delete_leaves_no_retained_value(tmp_path):
    broker, off = Broker(), []
    registry = Registry(tmp_path / "demands.json")
    scheduler = make_scheduler(
        registry, FakeDriver(), FakeView(), on_demand_off=lambda i: off.append(i)
    )
    scheduler.notify_change = lambda: None
    bridge = MqttBridge(
        client=broker,
        base_topic="flexd",
        registry=registry,
        view=FakeView(),
        scheduler=scheduler,
    )
    scheduler._on_demand_off = bridge.publish_off
    registry.upsert(make_demand(id="pump", source="house"))
    await bridge.handle_message("flexd/demands/house/pump/delete", "")
    await asyncio.sleep(0.05)
    assert broker.kept["flexd/plan/demands/pump/on"] == ""


async def test_online_is_said_when_flexd_listens(tmp_path):
    from contextlib import asynccontextmanager

    from flexd.config import MqttConfig
    from flexd.transports.mqtt_bridge import SETTLE_S, MqttLink

    broker = Broker()

    @asynccontextmanager
    async def connect(*a, **kw):
        yield broker

    flexd, _ = parts(tmp_path)
    link = asyncio.create_task(
        MqttLink(MqttConfig(), flexd, client_factory=connect).run()
    )
    await asyncio.sleep(SETTLE_S + 0.1)
    online = broker.log.index(("publish", "flexd/availability", "online"))
    last = max(i for i, entry in enumerate(broker.log) if entry[0] == "subscribe")
    assert last < online
    link.cancel()
    await asyncio.gather(link, return_exceptions=True)
    assert broker.kept["flexd/availability"] == "offline"


# -- the cycle -----------------------------------------------------------------------------


async def test_a_file_for_faults_never_stops_the_delivery(tmp_path):
    delivered = []

    async def end(*cycle):
        delivered.append(cycle)

    registry = Registry(tmp_path / "demands.json")
    now = datetime(2026, 7, 5, 12, 0, tzinfo=UTC)
    times = {
        "deadline": now + timedelta(hours=4),
        "expires_at": now + timedelta(hours=5),
    }
    registry.upsert(make_demand(**times), now=now)
    scheduler = make_scheduler(
        registry,
        FakeDriver(result=PLAN),
        FakeView(),
        crumb_path=tmp_path / "last_cycle.json",
        extra_runtime_params={"custom": {1: 2, "key": 3}},
        on_cycle_end=end,
    )
    assert await scheduler.run_once(now=now) == "ok"
    assert len(delivered) == 1


async def test_the_file_names_the_time_of_the_solve_that_counted(tmp_path):
    clock = [datetime(2026, 7, 5, 11, 59, 59, tzinfo=UTC)]

    class Late(FakeDriver):
        async def run_cycle(self, payload):
            if clock[0].minute == 59:
                clock[0] += timedelta(seconds=3)
                raise PlanStartMoved("a step later")
            return PLAN

    registry = Registry(tmp_path / "demands.json")
    later = clock[0] + timedelta(hours=4)
    registry.upsert(make_demand(deadline=later, expires_at=later), now=clock[0])
    scheduler = make_scheduler(
        registry,
        Late(),
        FakeView(),
        crumb_path=tmp_path / "last_cycle.json",
        clock=lambda: clock[0],
    )
    assert await scheduler.run_once() == "ok"
    assert read_crumb(tmp_path)["at"] == clock[0].isoformat()


@pytest.mark.parametrize(
    "status, result", [(302, "down"), (400, "rejected"), (502, "down")]
)
async def test_only_a_refusal_is_one(tmp_path, status, result):
    flexd, _ = parts(tmp_path)
    flexd.registry.upsert(make_demand())
    answer = httpx.Response(status, request=httpx.Request("POST", "http://emhass"))

    class Answers(FakeDriver):
        async def run_cycle(self, payload):
            answer.raise_for_status()

    flexd.scheduler._driver = Answers()
    assert await flexd.solve() == result


# -- limits and checks ---------------------------------------------------------------------


def test_a_fixed_load_with_a_pause_is_whole():
    now = datetime(2026, 7, 6, 5, 0, tzinfo=UTC)
    step = timedelta(minutes=15)
    fixed, program = [500, 0, 500, 0], [0, 0, 900, 0]
    records = [
        {
            "timestamp": (now + i * step).isoformat(),
            "optim_status": "Optimal (Relaxed)",
            "P_deferrable0": float(fixed[i]),
            "P_deferrable1": float(program[i]),
        }
        for i in range(4)
    ]
    payload = {
        "number_of_deferrable_loads": 2,
        "prediction_horizon": 4,
        "nominal_power_of_deferrable_loads": [[500, 0, 500], [900]],
        "treat_deferrable_load_as_semi_cont": [True, True],
    }
    found = check_solution(
        records, payload, {}, [Sequence("dryer", (900.0,), (2,))], [], step, now
    )
    assert found == {"dryer": 2}


def test_a_limit_missed_by_a_hair_is_raised_too(tmp_path):
    group = {"id": "cellar", "max_power_w": 3000, "members": ["a"]}
    machine = device("a", [2990], step_min=15)
    house = House(tmp_path, [machine], power_groups=[group])
    drawn = Sequence("a", (3002.0,), (0,))
    (limit,) = house.planner._limits([drawn])
    assert limit.with_floor([drawn]).max_power_w[0] >= max(drawn.sent)
    assert isinstance(limit, PowerGroup)


# -- settings ------------------------------------------------------------------------------


def test_settings_show_no_secret_wherever_it_hides(tmp_path):
    cfg = bare(
        tmp_path,
        """
emhass_url: http://user:hidden-1@emhass:5000
runtime_params_provider: {url: "https://relay.example/data?key=hidden-2"}
extra_runtime_params: {token: hidden-3, list: [hidden-4]}
""",
    )
    shown = json.dumps(settings(cfg))
    assert "hidden" not in shown
    assert "relay.example/data" in shown and "emhass:5000" in shown
    (extra,) = [s for s in settings(cfg) if s["name"] == "extra_runtime_params"]
    assert extra["value"] == ["list", "token"]


@pytest.mark.parametrize("step", ["15", 15.0])
def test_a_step_in_another_type_is_a_number(tmp_path, step):
    cfg = bare(tmp_path)
    agree_with_emhass(cfg, {"optimization_time_step": step})
    assert (cfg.timestep_min, cfg.horizon_steps) == (15, 96)
    assert isinstance(cfg.timestep_min, int)


def test_a_step_flexd_cannot_use_is_not_remembered(tmp_path):
    with pytest.raises(ValueError):
        asyncio.run(
            main.ask_emhass(bare(tmp_path), Emhass({"optimization_time_step": 45}))
        )
    assert not (tmp_path / "emhass.json").exists()


@pytest.mark.parametrize(
    "text",
    [
        "planning_budget_s: 7200",
        "stale_after_cycles: 0",
        "standing_demands: [{id: p, nominal_power_w: 1, daily_hours: 1, "
        'window: ["6:00", "22:00"]}]',
    ],
)
def test_settings_that_were_valid_still_are(tmp_path, text):
    cfg = bare(tmp_path, text + "\n")
    agree_with_emhass(cfg, EMHASS)
    if cfg.standing_demands:
        assert cfg.standing_demands[0].window == ("06:00", "22:00")


def test_no_rules_on_purpose_stay_none(tmp_path):
    machine = {"programs": [{"profile_w": ECO, "step_min": 15}]}
    house = House(
        tmp_path,
        [{"id": "own", "deadline_rules": [], **machine}, {"id": "house", **machine}],
    )
    with pytest.raises(ValueError, match="no deadline rule"):
        house.announce("own")
    house.announce("house")


async def goes_on(cfg, answer) -> bool:
    try:
        async with asyncio.timeout(0.2):
            await main.emhass_differs(cfg, Emhass(answer), lambda: cfg, pause_s=0.01)
    except TimeoutError:
        return True
    return False


async def test_settings_that_change_later_are_noticed_too(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "SETTINGS_PAUSE_S", 0)
    cfg = bare(tmp_path)
    agree_with_emhass(cfg, EMHASS)
    other = EMHASS | {"optimization_time_step": 30}
    refused = {"optimization_time_step": 45}  # for a moment, while somebody types
    async with asyncio.timeout(5):
        answers = Emhass(EMHASS, refused, None, other)
        await main.emhass_differs(cfg, answers, lambda: bare(tmp_path), pause_s=0)


async def test_settings_the_house_cannot_start_with_end_nothing(tmp_path, monkeypatch):
    """15 minutes at 2 kW fit into the group by a step of 30 minutes, not by one of 15."""
    monkeypatch.setattr(main, "SETTINGS_PAUSE_S", 0.01)
    text = (
        "devices: [{id: w, programs: [{profile_w: [2000], step_min: 15}]}]\n"
        "power_groups: [{id: g, max_power_w: 1500, members: [w]}]\n"
        "deadline_rules: [{if_started_between: ['00:00', '23:59'], finish_by: '06:00'}]\n"
    )
    cfg = bare(tmp_path, text)
    agree_with_emhass(cfg, EMHASS | {"optimization_time_step": 30})
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.3):
            await main.emhass_differs(
                cfg, Emhass(EMHASS), lambda: bare(tmp_path, text), pause_s=0
            )
    assert not (tmp_path / "emhass.json").exists()


async def test_a_full_disk_does_not_keep_flexd_from_starting(tmp_path, monkeypatch):
    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    cfg = bare(tmp_path)
    monkeypatch.setattr(storage.tempfile, "mkstemp", full)
    await main.ask_emhass(cfg, Emhass(EMHASS))
    assert cfg.timestep_min == 15


async def test_flexd_waits_for_a_clock_that_is_not_set_yet(monkeypatch):
    times = iter([datetime(1970, 1, 1, tzinfo=UTC)] * 2 + [datetime.now(UTC)] * 9)
    waited = []

    async def sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(main, "utcnow", lambda: next(times))
    monkeypatch.setattr(main.asyncio, "sleep", sleep)
    await main.wait_for_the_clock()
    assert len(waited) == 1  # each round reads the clock twice


async def test_flexd_starts_again_when_emhass_turns_out_to_differ(tmp_path):
    cfg = bare(tmp_path)
    agree_with_emhass(cfg, None)  # nobody answered at the start: 30 minutes
    await main.emhass_differs(
        cfg, Emhass(None, None, EMHASS), lambda: bare(tmp_path), pause_s=0
    )
    fresh = bare(tmp_path)
    await main.ask_emhass(fresh, Emhass(None))
    assert fresh.timestep_min == 15  # what the new start goes by
    same = {"optimization_time_step": 15, "method_ts_round": "first"}
    assert await goes_on(fresh, same)
    own = bare(tmp_path, "timestep_min: 30\nts_round: nearest\n")
    agree_with_emhass(own, None)
    assert await goes_on(own, EMHASS)


async def test_the_new_start_takes_the_place_of_the_old_one(tmp_path, monkeypatch):
    starts = []

    class Server:
        def __init__(self, cfg):
            self.should_exit = False

        async def serve(self):
            while not self.should_exit:
                await asyncio.sleep(0.01)

    class Driver(Emhass):
        def __init__(self, url, token=None):
            super().__init__(*({} if not starts else EMHASS, EMHASS))

        async def healthy(self):
            return True

    class Flexd(main.Flexd):
        def __init__(self, cfg, driver):
            starts.append(cfg.timestep_min)
            if len(starts) == 3:
                raise SystemExit("enough")
            super().__init__(cfg, driver)

    differs = main.emhass_differs
    bare(tmp_path)
    monkeypatch.setenv("FLEXD_CONFIG", str(tmp_path / "flexd.yaml"))
    monkeypatch.setattr(main.uvicorn, "Server", Server)
    monkeypatch.setattr(main, "EmhassDriver", Driver)
    monkeypatch.setattr(main, "Flexd", Flexd)
    monkeypatch.setattr(main, "emhass_differs", lambda *a: differs(*a, pause_s=0))
    running = asyncio.create_task(main.run())
    async with asyncio.timeout(20):
        while len(starts) < 2:
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.5)
    assert starts == [30, 15]  # and it stays
    assert not running.done()
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


async def test_flexd_ends_with_its_web_server(tmp_path, monkeypatch):
    """`docker stop`: the web server gets the signal, and nothing else does."""

    class Server:
        def __init__(self, cfg):
            self.should_exit = False

        async def serve(self):
            await asyncio.sleep(0.2)

    class Driver(Emhass):
        def __init__(self, url, token=None):
            super().__init__(EMHASS)

        async def healthy(self):
            return True

    bare(tmp_path)
    monkeypatch.setenv("FLEXD_CONFIG", str(tmp_path / "flexd.yaml"))
    monkeypatch.setattr(main.uvicorn, "Server", Server)
    monkeypatch.setattr(main, "EmhassDriver", Driver)

    async def says_goodbye(self):
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.1)
            said.append("goodbye")

    said = []
    monkeypatch.setattr(main.Flexd, "watch_meters", says_goodbye)
    async with asyncio.timeout(10):
        await main.run()
    assert said == ["goodbye"]


def test_every_environment_name_in_the_reference_is_read(tmp_path, monkeypatch):
    for entry in settings(FlexdConfig()):
        assert (entry["env"] in config._ENV_MAP) == (entry["env"] is not None)


# -- files ---------------------------------------------------------------------------------


def test_damaged_machines_do_not_cost_the_demands(tmp_path):
    file = tmp_path / "demands.json"
    registry = Registry(file)
    registry.upsert(make_demand())
    raw = json.loads(file.read_text("utf-8")) | {"program_needs": 42}
    file.write_text(json.dumps(raw), "utf-8")
    (tmp_path / "demands.json.bak").unlink(missing_ok=True)
    assert [d.id for d in Registry(file).list_active()] == ["dishwasher"]


def test_a_broken_file_never_takes_the_place_of_the_good_copy(tmp_path, monkeypatch):
    file = tmp_path / "x.json"
    storage.write_json(file, {"n": 1}, backup=True)
    storage.write_json(file, {"n": 2}, backup=True)
    file.write_text("{", "utf-8")
    assert storage.read_json(file, dict) == {"n": 1}
    real, calls = storage.os.replace, []

    def crash_before_the_last(a, b):
        calls.append(b)
        if b == file:
            raise OSError("power is gone")
        real(a, b)

    monkeypatch.setattr(storage.os, "replace", crash_before_the_last)
    with pytest.raises(OSError):
        storage.write_json(file, {"n": 3}, backup=True)
    assert storage.read_json(file, dict) == {"n": 1}
