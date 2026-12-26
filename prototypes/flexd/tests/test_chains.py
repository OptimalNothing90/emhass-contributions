"""A5: one machine after another, and one at a time."""

import asyncio
import json
import random
from datetime import timedelta
from types import SimpleNamespace

import pytest

from flexd.errors import Invalid, Unknown
from flexd.joint import MAX_TRIES
from flexd.needs import linked
from tests.conftest import make_demand
from tests.house import HORIZON, SEVEN, STEP, House, bill, device
from tests.test_joint import local, pump
from tests.test_mqtt_bridge import FakePublisher

LAUNDRY = [device("washer", [2000] * 4), device("dryer", [2500] * 4)]
WAIT = timedelta(minutes=15)


def priced(tmp_path, prices, machines=LAUNDRY):
    """No sun, 0.40 at every hour but these."""
    house = House(tmp_path, machines)
    hours = [(SEVEN + k * STEP).hour for k in range(HORIZON)]
    house.extra = {
        "pv_power_forecast": [0.0] * HORIZON,
        "load_cost_forecast": [prices.get(h, 0.40) for h in hours],
    }
    return house


@pytest.fixture
def laundry(tmp_path):
    house = House(tmp_path, LAUNDRY)
    house.announce("washer", ready_by="20:00")
    house.announce("dryer", ready_by="22:00", after="washer")
    return house


def in_order(house, wait=WAIT):
    runs = house.runs()
    return runs["dryer"][0] >= runs["washer"][1] + wait


# -- the order -------------------------------------------------------------------------------


def test_the_cheapest_hour_of_the_washer_must_not_cost_the_dryer(tmp_path):
    """The package's case: 08:00 or 09:00, 09:00 is cheaper, the dryer is due at 10:15."""
    house = priced(tmp_path, {8: 0.30, 9: 0.20})
    house.announce("washer", ready_by="10:15")
    house.announce("dryer", ready_by="10:15", after="washer")
    assert house.cycle() == "ok"
    assert in_order(house)
    assert house.runs()["dryer"][1] <= local(10, 15)
    assert house.start("washer") <= local(8)


def bill_of(prices, sun, runs):
    grid = [300.0 - w for w in sun]
    for start, watts in runs:
        for k, w in enumerate(watts, start=start):
            grid[k] += w
    return bill(grid, prices)


@pytest.mark.parametrize("seed", range(6))
def test_the_order_found_is_the_cheapest_one(tmp_path, seed):
    """Against every pair of starts, on days without a pattern."""
    draw = random.Random(seed)
    washer, dryer = ([draw.choice([2000, 100, 700]) for _ in range(n)] for n in (6, 5))
    house = House(tmp_path, [device("washer", washer), device("dryer", dryer)])
    prices = [round(draw.uniform(0.1, 0.5), 2) for _ in range(HORIZON)]
    sun = [draw.uniform(0, 3000) for _ in range(HORIZON)]
    house.extra = {
        "load_power_forecast": [300.0] * HORIZON,
        "pv_power_forecast": sun,
        "load_cost_forecast": prices,
    }
    house.announce("washer", ready_by="17:00")
    house.announce("dryer", ready_by="17:00", after="washer")
    assert house.cycle() == "ok" and in_order(house)

    def paid(w, d):
        return bill_of(prices, sun, [(w, washer), (d, dryer)])

    pairs = [(w, d) for w in range(35) for d in range(w + 7, 36)]
    found = [(house.start(n) - SEVEN) // STEP for n in ("washer", "dryer")]
    # what counts as the same elsewhere is good enough here (min_saving)
    assert paid(*found) <= min(paid(*p) for p in pairs) + 0.021
    assert len(house.solver.payloads) <= MAX_TRIES


def test_a_chain_beside_three_others(tmp_path):
    others = [device(f"other-{i}", [1500, 200, 900]) for i in range(3)]
    house = House(tmp_path, [*LAUNDRY, *others])
    house.announce("washer", "other-0", "other-1", "other-2", ready_by="17:00")
    house.announce("dryer", ready_by="17:00", after="washer")
    assert house.cycle() == "ok"
    assert len(house.runs()) == 5 and in_order(house)
    assert all(end <= local(17) for _, end in house.runs().values())


def test_three_in_a_row(tmp_path):
    house = House(tmp_path, [*LAUNDRY, device("iron", [1000] * 2)])
    house.announce("washer", ready_by="12:00")
    house.announce("dryer", ready_by="12:00", after="washer")
    house.announce("iron", ready_by="12:00", after="dryer", transfer_min=30)
    assert house.cycle() == "ok"
    runs = house.runs()
    assert in_order(house)
    assert runs["iron"][0] >= runs["dryer"][1] + 2 * WAIT


def test_without_room_for_both_the_washer_runs(tmp_path):
    house = House(tmp_path, LAUNDRY)
    house.announce("washer", ready_by="12:00")
    house.announce("dryer", ready_by="09:00", after="washer")  # 2 h 15 min at least
    assert house.cycle() == "ok"
    assert set(house.runs()) == {"washer"}
    assert "washer" in house.view_of("dryer")["reason"]


def test_a_limit_can_make_the_order_the_problem(tmp_path):
    """Only one of three hours is free for the washer, and it is the last."""
    house = priced(tmp_path, {})
    house.announce("washer", ready_by="12:00", not_before="10:30")
    house.announce("dryer", ready_by="12:00", after="washer")
    house.cycle()
    assert set(house.runs()) == {"washer"}


# -- what the washer does moves the dryer ----------------------------------------------------


def test_a_washer_that_ends_late_moves_the_dryer(laundry):
    laundry.report("running", "washer", source="home")
    laundry.cycle()
    assert laundry.view_of("dryer")["waits_for"] == "washer"
    laundry.at(8, 5)  # its time was up at 08:00, but nobody has said so
    dryer = laundry.view_of("dryer")
    assert dryer["waits_for"] == "washer"
    laundry.at(9)
    laundry.report("done", "washer")
    laundry.cycle()
    assert laundry.start("dryer") >= local(9, 15)
    assert laundry.view_of("dryer")["waits_for"] is None


def test_a_washer_that_is_done_early_frees_the_dryer(laundry):
    laundry.report("running", "washer", source="home")
    laundry.at(7, 30)
    laundry.report("done", "washer")
    need = laundry.registry.program_needs(laundry.now)[1]
    assert need.opens == local(7, 45)


def test_a_washer_set_later_moves_the_dryer(laundry):
    laundry.cycle()
    laundry.report("set", "washer", start="18:00")
    assert laundry.start("dryer") is None  # until the next plan
    laundry.cycle()
    assert laundry.start("dryer") >= local(19, 15)


@pytest.mark.parametrize("what", ["cancel", "missed"])
def test_a_dryer_without_its_washing_has_no_time(laundry, what):
    if what == "cancel":
        laundry.report("cancel", "washer")
    else:
        laundry.at(19, 30)
    laundry.cycle()
    dryer = laundry.view_of("dryer")
    assert dryer["start_at"] is None and "it waits for washer" in dryer["reason"]


def test_a_washer_too_late_for_the_dryer(laundry):
    laundry.report("set", "washer", start="20:30")
    laundry.cycle()
    assert "too late" in laundry.view_of("dryer")["reason"]


def test_the_household_may_set_the_dryer_whatever_the_order(laundry):
    laundry.report("set", "dryer", start="08:00")
    assert laundry.cycle() == "ok"
    assert set(laundry.runs()) == {"washer", "dryer"}


def test_the_last_washers_suggestion_goes_and_so_does_the_dryers(laundry):
    """EMHASS is down and the washer's step has passed: the dryer's time followed from
    it."""
    laundry.cycle()
    laundry.now = laundry.start("washer") + STEP
    assert laundry.start("washer") is None and laundry.start("dryer") is None


def test_the_last_start_of_the_washer_leaves_the_dryer_its_time(laundry):
    """Shown, because a person acts on it. It is no limit: too late for the dryer is not
    too late for the washing."""
    (washer, _) = laundry.registry.program_needs(laundry.now)
    assert washer.latest_start == local(19)
    assert laundry.view_of("washer")["latest_start"] == local(19).isoformat()
    laundry.report("cancel", "dryer")
    laundry.announce("dryer", ready_by="12:00", after="washer")
    # 12:00 less an hour of drying, a quarter to move it and an hour of washing
    assert laundry.view_of("washer")["latest_start"] == local(9, 45).isoformat()
    laundry.at(10)
    assert laundry.view_of("washer")["latest_start"] == local(19).isoformat()


# -- announcing ------------------------------------------------------------------------------


def test_nothing_waits_for_itself(laundry):
    with pytest.raises(Invalid, match="would wait for itself"):
        laundry.announce("washer", ready_by="22:00", after="dryer")
    with pytest.raises(Invalid, match="would wait for itself"):
        laundry.announce("washer", ready_by="22:00", after="washer")


def test_a_second_load_may_follow_the_first(laundry):
    laundry.report("done", "washer")
    laundry.announce("washer", ready_by="23:30", after="dryer")
    assert laundry.view_of("washer")["after"] == laundry.view_of("dryer")["id"]


def test_unknown_or_missing_predecessors_are_refused(tmp_path):
    house = House(tmp_path, LAUNDRY)
    with pytest.raises(Unknown):
        house.announce("dryer", ready_by="22:00", after="boiler")
    with pytest.raises(Unknown, match="announced nothing"):
        house.announce("dryer", ready_by="22:00", after="washer")
    house.announce("washer", ready_by="20:00")
    house.report("cancel", "washer")
    with pytest.raises(Invalid, match="cancelled"):
        house.announce("dryer", ready_by="22:00", after="washer")
    with pytest.raises(Invalid, match="transfer_min"):
        house.announce("washer", ready_by="22:00", transfer_min=-1)


def test_the_order_outlives_a_restart_and_nothing_derived_is_stored(laundry):
    laundry.report("running", "washer", source="home")
    text = laundry.registry._path.read_text("utf-8")
    assert '"after"' in text and "waits_for" not in text and "opens" not in text
    laundry.restart()
    (_, dryer) = laundry.registry.program_needs(laundry.now)
    assert dryer.opens == local(8, 15)


def test_one_new_deadline_per_load_even_when_the_dryer_was_entered_first(laundry):
    registry, now = laundry.registry, laundry.now
    washer, dryer = registry.program_needs(now)
    late = {"ready_by": now, "has_waited": True}
    registry._programs = {n.id: n.model_copy(update=late) for n in (dryer, washer)}
    seen = []

    def next_turn(need, first, at):
        seen.append((need.device, first and first.ready_by))
        return need.model_copy(update={"ready_by": at + 8 * STEP})

    registry.at_its_turn = next_turn
    assert [n.id for n in registry.snapshot(now).live] == [washer.id, dryer.id]
    assert seen == [("washer", None), ("dryer", now + 8 * STEP)]
    # Reading a plan neither reorders nor redates the stored announcements.
    assert list(registry._programs) == [dryer.id, washer.id]
    assert registry._programs[washer.id].ready_by == now


def test_linked_leaves_a_need_alone_whose_first_is_forgotten(laundry):
    (_, dryer) = laundry.registry.program_needs(laundry.now)
    (alone,) = linked([dryer.model_copy(update={"opens": None, "waits_for": None})])
    assert alone.opens is None and alone.blocked is None


# -- one at a time ---------------------------------------------------------------------------

PAUSE = [device("a", [2000, 0, 0, 2000]), device("b", [500])]
ALONE = {"id": "hands", "one_at_a_time": True, "members": ["a", "b"]}


def test_a_pause_without_power_counts(tmp_path):
    """The only cheap quarter lies in the pause of the other machine."""
    house = House(tmp_path, PAUSE, power_groups=[ALONE])
    house.announce("a", ready_by="12:00")
    house.report("set", "a", start="07:15")
    house.announce("b", ready_by="08:30")
    assert house.cycle() == "ok"
    assert house.start("b") in (local(7), local(8, 15))


def test_two_open_ones_never_overlap(tmp_path):
    house = House(tmp_path, PAUSE, power_groups=[ALONE])
    house.announce("a", "b", ready_by="08:30")
    assert house.cycle() == "ok"
    (a, a_end), (b, b_end) = house.runs()["a"], house.runs()["b"]
    assert b_end <= a or a_end <= b


def test_a_solution_with_two_at_a_time_is_refused(tmp_path):
    house = House(tmp_path, PAUSE, power_groups=[ALONE])
    house.announce("a", "b", ready_by="08:15")
    ignored = house.solver.solve
    house.solver.solve = lambda p: ignored(p | {"deferrable_load_groups": []})
    assert house.cycle() == "rejected"
    assert house.runs() == {}


def test_a_household_that_runs_two_itself_still_has_a_plan(tmp_path):
    house = House(tmp_path, [*PAUSE, device("c", [100])], power_groups=[ALONE])
    house.report("running", "a", source="home")
    house.report("running", "b", source="home")
    house.announce("c", ready_by="12:00")
    assert house.cycle() == "ok" and house.start("c")


def test_a_group_says_something(tmp_path):
    with pytest.raises(ValueError, match="max_power_w or one_at_a_time"):
        House(tmp_path, PAUSE, power_groups=[{"id": "x", "members": ["a"]}])


# -- MQTT ------------------------------------------------------------------------------------


@pytest.fixture
async def broker(tmp_path):
    """(house, bridge, what was published)."""
    from flexd.transports.mqtt_bridge import MqttBridge

    house, client = House(tmp_path, LAUNDRY), FakePublisher()
    yield (
        house,
        MqttBridge(client=client, base_topic="flexd", actions=house.actions),
        client.published,
    )


def last(published):
    return {topic.removeprefix("flexd/"): value for topic, value, _ in published}


async def test_a_machine_over_mqtt(broker):
    house, bridge, published = broker

    async def say(topic, payload=""):
        await bridge.handle_message(f"flexd/devices/ha/{topic}", payload)

    await say("washer/announce", '{"ready_by": "20:00"}')
    await say("dryer/announce", '{"ready_by": "22:00", "after": "washer"}')
    assert last(published)["plan/devices/dryer/phase"] == "planning"
    assert (
        json.loads(last(published)["plan/devices/dryer/need"])["waits_for"] == "washer"
    )
    await house.scheduler.run_once()
    await bridge.publish_plan()
    assert (
        last(published)["plan/devices/washer/start_at"]
        == house.view_of("washer")["start_at"]
    )
    await say("washer/set", "13:00")
    assert last(published)["plan/devices/washer/phase"] == "set"
    await say("washer/running")
    assert house.view_of("washer")["source"] == "ha"
    await say("washer/done")
    await say("dryer/cancel")
    assert last(published)["plan/devices/dryer/phase"] == "cancelled"
    assert not [t for t in last(published) if t.endswith("/error")]


@pytest.mark.parametrize(
    ("topic", "payload", "said"),
    [
        ("boiler/announce", "", "unknown device"),
        ("washer/announce", '{"finish": "20:00"}', "finish"),
        ("washer/announce", "[]", "JSON object"),
        ("washer/set", "13:00", "announced nothing"),
        ("washer/running", '{"started_at": 5}', "started_at"),
    ],
)
async def test_a_refusal_over_mqtt_says_why(broker, topic, payload, said):
    _, bridge, published = broker
    await bridge.handle_message(f"flexd/devices/ha/{topic}", payload)
    name = topic.split("/")[0]
    assert said in json.loads(last(published)[f"devices/ha/{name}/error"])["error"]


async def test_only_what_is_new_is_sent_and_a_removed_machine_is_cleared(broker):
    house, bridge, published = broker
    house.devices.save_device("iron", {"type": "dryer"}, now=house.now)
    await bridge.publish_plan()
    assert last(published)["plan/devices/iron/phase"] == "none"
    published.clear()
    await bridge.publish_plan()
    assert not [t for t in last(published) if t.startswith("plan/devices")]
    house.devices.remove_device("iron", now=house.now)
    await bridge.publish_plan()
    assert last(published)["plan/devices/iron/phase"] == ""


# -- found in review -------------------------------------------------------------------------

HOURS = [device(n, [1000] * 4) for n in ("washer", "dryer", "x", "iron")]
ONE = {"id": "tap", "one_at_a_time": True, "members": ["washer", "x"]}


def tight(tmp_path):
    house = House(tmp_path, HOURS[:2])
    house.announce("washer", ready_by="09:00")
    house.announce("dryer", ready_by="12:00", after="washer")
    house.extra = {  # the sooner the cheaper
        "pv_power_forecast": [0.0] * HORIZON,
        "load_cost_forecast": [0.1 + 0.01 * k for k in range(HORIZON)],
    }
    house.cycle()
    assert house.start("dryer") == local(8, 15)
    return house


def test_a_washer_a_few_minutes_late_takes_nothing_from_the_transfer(tmp_path):
    house = tight(tmp_path)
    house.at(7, 5)
    assert house.start("washer") == local(7, 5)
    assert house.start("dryer") == local(8, 20)
    house.solver.errors = [TimeoutError()] * 9
    house.cycle()
    runs = house.runs()
    assert "dryer" not in runs or in_order(house)


@pytest.mark.parametrize("how", ["cancel", "missed"])
def test_the_dryers_time_goes_at_once_when_the_washing_does(tmp_path, how):
    house = tight(tmp_path)
    if how == "cancel":
        house.report("cancel", "washer")
    else:
        house.at(8, 2)
    dryer = house.view_of("dryer")
    assert dryer["start_at"] is None and "it waits for washer" in dryer["reason"]


@pytest.mark.parametrize("ironing", [False, True])
def test_more_machines_count_more_than_another_one_alone(tmp_path, ironing):
    house = House(tmp_path, HOURS, power_groups=[ONE])
    house.extra = {
        "pv_power_forecast": [0.0] * HORIZON,
        "load_cost_forecast": [0.3] * HORIZON,
    }
    house.announce("washer", ready_by="08:15")
    house.announce("dryer", ready_by="09:30", after="washer")
    house.announce("x", ready_by="08:00")
    if ironing:
        house.announce("iron", ready_by="10:45", after="dryer")
    assert house.cycle() == "ok"
    chain = {"washer", "dryer", "iron"} if ironing else {"washer", "dryer"}
    assert set(house.runs()) == chain
    assert len(house.sent()) == len(chain)
    assert "x" not in house.view_of("washer")["requirement"]


def test_what_waits_for_a_machine_without_a_place_is_not_planned(tmp_path):
    """The other way round: x is worth more, so nothing of the chain may be sent."""
    house = House(tmp_path, HOURS, power_groups=[ONE])
    house.announce("washer", ready_by="08:15")
    house.announce("iron", ready_by="10:45", after="washer", transfer_min=90)
    house.announce("x", ready_by="12:00")
    house.report("set", "x", start="07:00")
    house.cycle()
    assert set(house.runs()) == {"x"} and len(house.sent()) == 1


def test_no_place_beside_a_running_one_is_no_place(tmp_path):
    house = House(tmp_path, HOURS, power_groups=[ONE])
    house.report("running", "washer", source="home")
    house.announce("x", ready_by="08:00")
    house.cycle()
    assert len(house.sent()) == 1
    assert "beside washer" in house.view_of("x")["reason"]


def test_one_at_a_time_is_for_devices(tmp_path):
    daily = {"id": "pump", "nominal_power_w": 500, "daily_hours": 1}
    with pytest.raises(ValueError, match="one_at_a_time"):
        House(
            tmp_path,
            HOURS,
            power_groups=[ONE | {"members": ["washer", "pump"]}],
            standing_demands=[daily | {"window": "06:00-22:00"}],
        )


def test_done_on_the_dot_is_done(laundry):
    laundry.report("running", "washer", source="home")
    laundry.at(8)
    laundry.report("done", "washer")
    assert laundry.view_of("dryer")["waits_for"] is None
    laundry.at(8, 5)
    laundry.report("done", "washer")  # pressed twice
    (_, dryer) = laundry.registry.program_needs(laundry.now)
    assert dryer.opens == local(8, 15)


def test_calm_never_costs_the_dryer_its_place(tmp_path):
    """The washing is done. The pump may run in one of two steps, the dryer needs the
    second one."""
    machines = [device("washer", [1000]), device("dryer", [2000])]
    group = {"id": "cellar", "max_power_w": 3000, "members": ["dryer", "pump"]}
    house = House(tmp_path, machines, power_groups=[group])
    house.announce("washer", ready_by="09:00")
    house.report("running", "washer", source="home")
    house.report("done", "washer")
    later = {"window_start": SEVEN + 4 * STEP, "energy_target_wh": 500}
    pump(house, steady=True, **later)
    house.cycle()
    due = {"deadline": SEVEN + 2 * STEP, "expires_at": SEVEN + 9 * STEP}
    house.registry.upsert(
        make_demand(id="pump", steady=True, energy_target_wh=500, **due), now=house.now
    )
    house.announce("dryer", ready_by="07:30", after="washer")
    assert house.cycle() == "ok"
    assert house.start("dryer") == local(7, 15)


async def test_a_retained_command_is_not_given_again(broker):
    house, bridge, published = broker

    def message(topic, retain):
        name = f"flexd/devices/ha/washer/{topic}"
        return SimpleNamespace(
            topic=name, payload=b'{"ready_by": "20:00"}', retain=retain
        )

    async def messages():
        yield message("announce", True)

    bridge._client.messages = messages()
    await bridge.listen()
    assert house.view_of("washer") is None and not published


async def test_a_machine_removed_while_the_broker_was_away_is_cleared(broker):
    _, bridge, published = broker

    async def messages():
        topic = "flexd/plan/devices/gone/phase"
        yield SimpleNamespace(topic=topic, payload=b"suggested", retain=True)
        topic = "flexd/plan/devices/washer/phase"
        yield SimpleNamespace(topic=topic, payload=b"none", retain=True)

    bridge._client.messages = messages()
    await bridge.listen()
    assert last(published)["plan/devices/gone/start_at"] == ""
    assert last(published)["plan/devices/gone/phase"] == ""
    assert not [t for t in last(published) if "washer" in t]


async def test_the_timer_knows_when_a_start_becomes_doubtful(broker, monkeypatch):
    house, bridge, _ = broker
    monkeypatch.setattr("flexd.transports.mqtt_bridge.utcnow", lambda: house.now)
    asked = []

    async def later(at):
        asked.append(at)

    bridge._send_again = later
    house.announce("washer", ready_by="20:00")
    house.report("set", "washer", start="08:00")
    house.at(8, 0, second=1)
    await bridge.publish_plan()
    await asyncio.sleep(0)
    assert local(8, 1) <= min(asked) < local(8, 2)


def test_a_version_before_chains_can_still_read_the_needs(tmp_path):
    house = House(tmp_path, LAUNDRY)
    house.announce("washer", ready_by="20:00")
    (saved,) = json.loads(house.registry._path.read_text("utf-8"))["program_needs"]
    assert not {"after", "transfer_min", "reported_done"} & saved.keys()


def test_a_run_before_the_plan_begins_is_no_crash(tmp_path):
    """EMHASS rounds up: at 07:01 the plan begins at 07:15, and five minutes until 07:07 lie
    before it."""
    short = device("washer", [1000], step_min=5)
    house = House(tmp_path, [short], ts_round="last")
    house.solver.anchor = lambda: local(7, 15)
    pump(house)
    house.at(7, 1)
    house.announce("washer", ready_by="07:07")
    assert house.cycle() == "ok"
    assert "before the next plan" in house.view_of("washer")["reason"]


def test_the_last_start_shown_is_an_allowed_one(tmp_path):
    house = House(tmp_path, LAUNDRY)
    house.announce("washer", not_before="09:00", ready_by="11:00")
    house.announce("dryer", ready_by="10:15", after="washer")
    assert house.view_of("washer")["latest_start"] == local(10).isoformat()


def test_a_chain_without_hope_costs_nobody_the_calm(tmp_path):
    house = House(tmp_path, [*LAUNDRY, device("iron", [1000])])
    later = {"window_start": SEVEN + 4 * STEP, "energy_target_wh": 500}
    pump(house, steady=True, **later)
    house.announce("washer", ready_by="20:00")
    house.announce("dryer", ready_by="21:00", after="washer")
    house.announce("iron", ready_by="22:00", after="dryer")
    house.cycle()
    house.report("cancel", "washer")
    pump(house, steady=True, energy_target_wh=500)
    before = len(house.driver.live)
    house.cycle()
    assert len(house.driver.live) == before + 1
    (start, *_) = house.driver.live[-1]["start_timesteps_of_each_deferrable_load"]
    assert start == 1
