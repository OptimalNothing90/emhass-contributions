"""`program: any`: flexd finds the program as well as the time (docs/devices.md)."""

import itertools
import random
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client

from flexd.errors import Invalid
from flexd.joint import Schedule
from flexd.transports.mcp_server import create_mcp
from flexd.transports.mqtt_bridge import MqttBridge
from tests.house import HORIZON, SEVEN, STEP, House, bill
from tests.test_joint import HOUR, local
from tests.test_mcp import Agent
from tests.test_mqtt_bridge import FakePublisher

# 5 h with 0.9 kWh, 1.5 h with 1.4 kWh, and one for a few glasses
SLOW = {"id": "eco", "step_min": 30}
SLOW["profile_w"] = [900, 100, 60, 60, 60, 60, 500, 30, 20, 10]
CLASSIC = {"id": "classic", "profile_w": [1800, 200, 800], "step_min": 30}
QUICK = {"id": "quick", "profile_w": [1700, 300], "step_min": 15}
EIGHT = SEVEN + HOUR


def machine(name="dishwasher", **kw):
    return {"id": name, "programs": [SLOW, CLASSIC, QUICK]} | kw


def house_at(path, now, *machines, prices=None, sun=None, **kw):
    """`prices` and `sun` by the hour of the day; the consumption of the house is 300 W."""
    house = House(path, [*machines] or [machine()], now=now, **kw)

    async def fetch(now, first_step_start):
        hours = [
            (first_step_start + k * STEP).astimezone(now.tzinfo).hour
            for k in range(HORIZON)
        ]
        shine = [(sun or {}).get(h, 0.0) for h in hours]
        if house.noise:
            shine = [w * house.noise.uniform(0.85, 1.15) for w in shine]
        return {
            "pv_power_forecast": shine,
            "load_power_forecast": [300.0] * HORIZON,
            "load_cost_forecast": [(prices or {}).get(h, 0.3) for h in hours],
            "prod_price_forecast": [0.08] * HORIZON,
        }

    house.fetch = fetch
    return house


CHEAP_AT_ELEVEN = {8: 0.45, 9: 0.45, 11: 0.1, 12: 0.1}
SUN_AT_NOON = {h: 3000.0 for h in (10, 11, 12)}


# -- the household's two cases ---------------------------------------------------------------


@pytest.mark.parametrize("day", [{"prices": CHEAP_AT_ELEVEN}, {"sun": SUN_AT_NOON}])
def test_a_shorter_program_that_can_wait_wins_by_day(tmp_path, day):
    house = house_at(tmp_path, EIGHT, **day)
    house.announce("dishwasher", ready_by="13:00", program="any")
    assert house.cycle() == "ok"
    need = house.view_of("dishwasher")
    assert need["program"] == need["requirement"]["program"] == "classic"
    assert local(10) <= house.start("dishwasher") <= local(11, 30)
    assert need["ready_at"] == (house.start("dishwasher") + 1.5 * HOUR).isoformat()
    # the last moment of all programs, and of each
    assert need["latest_start"] == local(11, 30).isoformat()
    best, other = need["programs"]
    assert (best["program"], best["start_at"]) == ("classic", need["start_at"])
    assert best["extra_cost"] == 0
    assert (other["program"], other["start_at"]) == ("eco", local(8).isoformat())
    assert other["latest_start"] == local(8).isoformat() and other["extra_cost"] > 0.05
    # and that is the plan in force
    ((first, _, powers),) = house.sent()
    assert EIGHT + first * STEP == house.start("dishwasher") and len(powers) == 6


def test_the_long_one_wins_at_night(tmp_path):
    house = house_at(tmp_path, local(22), prices={h: 0.2 for h in range(7)})
    house.announce("dishwasher", ready_by="06:00", program="any")
    house.cycle()
    need = house.view_of("dishwasher")
    assert need["program"] == "eco"
    assert local(0, 0, day=7) <= house.start("dishwasher") <= local(1, 0, day=7)
    assert need["latest_start"] == local(4, 30, day=7).isoformat()


def test_one_minute_too_late_for_eco(tmp_path):
    late = local(8, 1) + timedelta(seconds=30)
    house = house_at(tmp_path, late, prices=CHEAP_AT_ELEVEN)
    house.announce("dishwasher", ready_by="13:00")
    house.now += timedelta(minutes=1)
    need = house.view_of("dishwasher")
    # as before, but with a way out
    assert need["state"] == "missed" and need["program"] == "eco"
    assert "classic still fits" in need["reason"] and "11:30" in need["reason"]
    assert "quick" not in need["reason"]
    ((name, last),) = [(p["program"], p["latest_start"]) for p in need["programs"]]
    assert (name, last) == ("classic", local(11, 30).isoformat())
    said = house.actions.explain("dishwasher")["because"]
    # the last start of eco and of no other program
    assert [s for s in said if "has to start by" in s and "08:00" not in s] == []
    house.announce("dishwasher", ready_by="13:00", program="any")
    house.cycle()
    need = house.view_of("dishwasher")
    assert need["state"] == "open" and need["program"] == "classic"
    assert [p["program"] for p in need["programs"]] == ["classic"]


def test_a_program_that_never_fitted_names_one_that_does(tmp_path):
    house = house_at(tmp_path, EIGHT)
    with pytest.raises(Invalid, match="classic still fits"):
        house.announce("dishwasher", not_before="10:00", ready_by="13:00")
    house.announce("dishwasher", not_before="10:00", ready_by="13:00", program="any")
    assert house.view_of("dishwasher")["program"] == "classic"
    house.report("cancel", "dishwasher")
    with pytest.raises(Invalid, match="none of eco, classic"):
        house.announce(
            "dishwasher", not_before="12:00", ready_by="13:00", program="any"
        )


# -- what the household allows ---------------------------------------------------------------


def allowed(path, **kw):
    house = House(path, [machine(**kw)])
    (found,) = house.devices.devices(house.now)
    return found["any_programs"]


def test_any_means_the_programs_for_a_full_load(tmp_path):
    assert allowed(tmp_path / "a") == ["eco", "classic"]  # not `quick`
    assert allowed(tmp_path / "b", any_programs=["quick", "eco"]) == ["eco", "quick"]
    assert allowed(tmp_path / "c", any_programs=["eco", "gone"]) == ["eco"]
    house = House(tmp_path / "d", [machine(any_programs=["gone"])])
    with pytest.raises(Invalid, match="any_programs"):
        house.announce("dishwasher", ready_by="20:00", program="any")


@pytest.mark.parametrize(
    "kind, programs",
    [
        ("dishwasher", ["eco", "auto"]),
        ("washing-machine", ["eco", "cotton"]),
        ("dryer", ["cupboard"]),
    ],
)
def test_ready_types_leave_out_the_quick_one(tmp_path, kind, programs):
    house = House(tmp_path, [{"type": kind}])
    (found,) = house.devices.devices(house.now)
    assert found["any_programs"] == programs


def test_learned_programs_count_as_soon_as_they_have_a_name(tmp_path):
    from flexd.metering import Run

    house = house_at(tmp_path, EIGHT, sun=SUN_AT_NOON)
    runs = [
        Run(
            start=EIGHT - n * 24 * HOUR,
            end=EIGHT - n * 24 * HOUR + HOUR,
            profile_w=[1500.0] * 12,
            whole=True,
        )
        for n in (1, 2, 3)
    ]
    for run in runs:
        house.devices.learned.add("dishwasher", run, None)
    (found,) = house.devices.devices(house.now)
    (group,) = found["learned"]
    assert found["any_programs"] == ["eco", "classic"]
    house.actions.name_learned("dishwasher", group["id"], "auto")
    (found,) = house.devices.devices(house.now)
    assert found["any_programs"] == ["eco", "classic", "auto"]


def test_without_any_the_payload_is_the_one_before(tmp_path):
    """One dry run, one live solve, the default program."""
    house = house_at(tmp_path, EIGHT, prices=CHEAP_AT_ELEVEN)
    house.announce("dishwasher", ready_by="20:00")
    house.cycle()
    need = house.view_of("dishwasher")
    assert need["program"] == "eco" and need["programs"] == []
    assert len(house.solver.payloads) == 1 and len(house.sent()) == 1


# -- the household decides -------------------------------------------------------------------


def suggested(path, **kw):
    house = house_at(path, EIGHT, prices=CHEAP_AT_ELEVEN, **kw)
    house.announce("dishwasher", ready_by="13:00", program="any")
    house.cycle()
    assert house.view_of("dishwasher")["program"] == "classic"
    return house


def test_taking_the_time_fixes_the_program(tmp_path):
    house = suggested(tmp_path)
    at = house.start("dishwasher")
    need = house.actions.set_start("dishwasher", "suggested")
    assert (need["program"], need["state"]) == ("classic", "set")
    assert need["programs"] == []
    assert need["ready_at"] == (at + 1.5 * HOUR).isoformat()
    house.restart()
    house.cycle()
    assert house.view_of("dishwasher")["program"] == "classic"
    ((_, _, powers),) = house.sent()
    assert len(powers) == 6


def test_another_program_than_suggested_counts(tmp_path):
    house = suggested(tmp_path / "set")
    need = house.actions.set_start("dishwasher", "08:00", program="eco")
    assert need["program"] == "eco" and need["ready_at"] == local(13).isoformat()

    house = suggested(tmp_path / "running")
    need = house.actions.running("dishwasher", source="home", program="quick")
    assert need["program"] == "quick" and need["ready_at"] == local(8, 30).isoformat()
    # said once more with the right name
    need = house.actions.running("dishwasher", source="home", program="eco")
    assert need["program"] == "eco" and need["actual_start"] == local(8).isoformat()

    house = suggested(tmp_path / "named")  # also one that was not announced with any
    house.report("cancel", "dishwasher")
    house.announce("dishwasher", ready_by="20:00", program="eco")
    need = house.actions.running("dishwasher", source="home", program="classic")
    assert need["program"] == "classic"
    with pytest.raises(Exception, match="no program 'gone'"):
        house.actions.running("dishwasher", source="home", program="gone")


def test_a_run_that_only_begins_has_the_suggested_program(tmp_path):
    house = suggested(tmp_path)
    house.now = house.start("dishwasher")
    need = house.report("running", "dishwasher", source="home")
    assert need.program.id == "classic" and need.end == house.now + 1.5 * HOUR


# -- calm and robust -------------------------------------------------------------------------


def test_a_restart_keeps_program_and_time(tmp_path):
    house = suggested(tmp_path)
    before = house.view_of("dishwasher")
    house.restart()
    assert house.view_of("dishwasher") == before


def test_without_emhass_the_latest_starts_are_there(tmp_path):
    import httpx

    house = house_at(tmp_path, EIGHT)
    house.solver.errors = [httpx.ConnectError("no route")] * 9
    house.announce("dishwasher", ready_by="13:00", program="any")
    assert house.cycle() == "down"
    need = house.view_of("dishwasher")
    assert need["start_at"] is None
    last = {p["program"]: p["latest_start"] for p in need["programs"]}
    assert last == {"eco": local(8).isoformat(), "classic": local(11, 30).isoformat()}
    house.at(8, 2)  # the time of the default is over, the need is not
    need = house.view_of("dishwasher")
    assert (need["state"], need["program"]) == ("open", "classic")
    house.at(11, 32)
    assert house.view_of("dishwasher")["state"] == "missed"


def test_a_noisy_forecast_does_not_make_the_program_swing(tmp_path):
    sun = {h: 700.0 for h in range(9, 18)}
    house = house_at(tmp_path, EIGHT, sun=sun)
    house.noise = random.Random(3)
    house.announce("dishwasher", ready_by="20:00", program="any")
    seen = []
    for k in range(12):
        house.now = EIGHT + k * STEP / 3
        assert house.cycle() == "ok"
        need = house.view_of("dishwasher")
        seen.append((need["program"], need["start_at"]))
    assert len(set(seen)) == 1, seen


def test_a_program_whose_time_is_over_is_no_choice(tmp_path):
    house = house_at(tmp_path, EIGHT, prices={8: 0.01, 9: 0.01, 10: 0.9, 11: 0.9})
    house.announce("dishwasher", ready_by="12:30", program="any")
    house.cycle()
    need = house.view_of("dishwasher")
    assert need["program"] == "classic" and need["start_at"] == local(8).isoformat()


def test_a_program_that_becomes_much_cheaper_is_taken(tmp_path):
    prices = {h: 0.3 for h in range(24)}
    house = house_at(tmp_path, EIGHT, prices=prices)
    house.announce("dishwasher", ready_by="20:00", program="any")
    house.cycle()
    assert house.view_of("dishwasher")["program"] == "eco"
    prices.update({14: 0.0, 15: 0.0, 8: 0.6, 9: 0.6, 10: 0.6})
    house.cycle()
    assert house.view_of("dishwasher")["program"] == "classic"


def test_emhass_without_time_leaves_what_was_found(tmp_path):
    house = house_at(tmp_path, EIGHT, prices=CHEAP_AT_ELEVEN)
    house.announce("dishwasher", ready_by="13:00", program="any")
    house.solver.errors = [None, TimeoutError()]
    assert house.cycle() == "ok"
    need = house.view_of("dishwasher")
    assert need["program"] == "eco" and need["start_at"] == local(8).isoformat()


# -- several machines ------------------------------------------------------------------------


def test_two_machines_that_exclude_each_other_both_find_a_program(tmp_path):
    """Both eco do not fit one after the other until 16:00, eco and classic do."""
    pair = [machine("left"), machine("right")]
    group = {"id": "tap", "one_at_a_time": True, "members": ["left", "right"]}
    house = house_at(tmp_path, EIGHT, *pair, power_groups=[group])
    house.announce("left", "right", ready_by="15:00", program="any")
    assert house.cycle() == "ok"
    (a, b), (c, d) = sorted(house.runs().values())
    assert b <= c and d <= local(15)
    names = {house.view_of(n)["program"] for n in ("left", "right")}
    assert names == {"eco", "classic"}


def test_when_nothing_long_fits_the_short_ones_are_tried(tmp_path):
    pair = [machine("left"), machine("right")]
    group = {"id": "tap", "one_at_a_time": True, "members": ["left", "right"]}
    house = house_at(tmp_path, EIGHT, *pair, power_groups=[group])
    house.announce("left", "right", ready_by="13:00", program="any")
    assert house.cycle() == "ok"
    assert all(house.view_of(n)["program"] == "classic" for n in ("left", "right"))


def test_a_dryer_follows_a_washer_whose_program_is_open(tmp_path):
    house = house_at(
        tmp_path, EIGHT, machine("washer"), machine("dryer"), sun=SUN_AT_NOON
    )
    house.announce("washer", ready_by="14:00", program="any")
    house.announce("dryer", ready_by="14:00", program="classic", after="washer")
    assert house.cycle() == "ok"
    runs = house.runs()
    assert house.view_of("washer")["program"] == "classic"
    assert runs["washer"][1] + timedelta(minutes=15) <= runs["dryer"][0]


def cost_of(house, records):
    return bill([r["P_grid"] for r in records], [r["unit_load_cost"] for r in records])


@pytest.mark.parametrize("seed", range(12))
def test_how_far_from_trying_everything(tmp_path, seed):
    """Three machines on a day of chance, with a limit they share."""
    draw = random.Random(seed)
    names = ["a", "b", "c"]
    group = {"id": "cellar", "max_power_w": 2000, "members": names}
    prices = {h: draw.uniform(0.05, 0.5) for h in range(24)}
    sun = {h: draw.uniform(0, 4000) for h in range(9, 17)}
    by = draw.choice(["14:00", "16:00", "19:00"])

    def total(path, programs):
        house = house_at(
            path,
            EIGHT,
            *map(machine, names),
            prices=prices,
            sun=sun,
            power_groups=[group],
        )
        house.solver.NODES = 60_000
        for name, program in zip(names, programs, strict=True):
            house.announce(name, ready_by=by, program=program)
        house.cycle()
        if len(house.runs()) < len(names):
            return None, house
        payload = house.driver.live[-1]
        return cost_of(house, house.solver.solve(payload)), house

    found, house = total(tmp_path / "any", ["any"] * 3)
    tries = len(house.solver.payloads)
    every = itertools.product(["eco", "classic"], repeat=3)
    costs = [total(tmp_path / f"{i}", p)[0] for i, p in enumerate(every)]
    best = min(c for c in costs if c is not None)
    assert found is not None and tries <= 10
    assert found <= best + 0.02, (found, best, tries)


# -- questions -------------------------------------------------------------------------------


async def test_choices_and_explain_know_the_other_programs(tmp_path):
    house = house_at(tmp_path, EIGHT, prices=CHEAP_AT_ELEVEN)
    house.announce("dishwasher", ready_by="13:00", program="any")
    await house.scheduler.run_once()
    said = " ".join(house.actions.explain("dishwasher")["because"])
    assert "eco has to start by" in said and "more" in said
    answer = await house.actions.choices("dishwasher")
    assert answer["program"] == "classic"
    assert all("program" in other for other in answer["others"])
    eco = [o for o in answer["others"] if o["program"] == "eco"]
    assert [o["start"] for o in eco] == [local(8).isoformat()]
    assert eco[0]["fits"] and eco[0]["extra_cost"] > 0.05


# -- every door ------------------------------------------------------------------------------


def test_over_rest_and_the_simple_api(tmp_path):
    house = house_at(tmp_path, EIGHT, prices=CHEAP_AT_ELEVEN)
    web = TestClient(house.flexd.web_app(), base_url="http://flexd.lan")
    said = {"source": "me", "program": "any", "ready_by": "13:00"}
    answer = web.post("/api/v1/devices/dishwasher/announce", json=said)
    assert answer.status_code == 201
    house.cycle()
    assert web.get("/simple/devices/dishwasher/program").text == "classic"
    # another one than suggested, said with the time
    taken = {"start": "08:00", "program": "eco"}
    need = web.post("/api/v1/needs/dishwasher/set", json=taken).json()
    assert (need["program"], need["state"]) == ("eco", "set")
    runs = "/simple/devices/dishwasher/running?source=me&program=classic"
    assert web.post(runs).text == "1"
    assert web.get("/api/v1/needs/dishwasher").json()["program"] == "classic"


async def test_over_mqtt(tmp_path):
    house = house_at(tmp_path, EIGHT, prices=CHEAP_AT_ELEVEN)
    client = FakePublisher()
    bridge = MqttBridge(client=client, base_topic="flexd", actions=house.actions)

    async def say(what, payload):
        await bridge.handle_message(f"flexd/devices/me/dishwasher/{what}", payload)

    await say("announce", '{"program": "any", "ready_by": "13:00"}')
    await house.scheduler.run_once()
    await bridge.publish_plan()
    said = {topic: value for topic, value, _ in client.published}
    assert said["flexd/plan/devices/dishwasher/program"] == "classic"
    await say("set", '{"start": "suggested", "program": "classic"}')
    need = house.view_of("dishwasher")
    assert (need["state"], need["program"]) == ("set", "classic")
    await say("running", '{"program": "eco"}')
    assert house.view_of("dishwasher")["program"] == "eco"


async def test_an_agent_hears_the_program_first(tmp_path):
    house = house_at(tmp_path, EIGHT, prices=CHEAP_AT_ELEVEN)
    async with Client(create_mcp(house.actions, wait_s=20)) as client:
        ask = Agent(client)
        need = await ask(
            "announce", device="dishwasher", program="any", ready_by="13:00"
        )
        assert need["program"] == "classic" and "the program" in need["next"]
        (other,) = need["other_programs"]
        assert other["program"] == "eco" and other["extra_cost"] > 0
        need = await ask("take_time", device="dishwasher", start="08:00", program="eco")
        assert need["program"] == "eco" and "other_programs" not in need
        said = await ask.refused(
            "report", device="dishwasher", state="done", program="eco"
        )
        assert "running" in said
        need = await ask(
            "report", device="dishwasher", state="running", program="classic"
        )
        assert need["program"] == "classic"


# -- program, time and price belong together -------------------------------------------------

LONG = {"id": "long", "profile_w": [600] * 2, "step_min": 30}
SHORT = {"id": "short", "profile_w": [2000], "step_min": 30}


def slow_until_half_past(path):
    """eco is suggested, for 08:30 at the latest; classic could wait until 12:00."""
    prices = {h: 0.3 for h in range(24)}
    house = house_at(path, EIGHT, prices=prices)
    house.announce("dishwasher", ready_by="13:30", program="any")
    house.cycle()
    assert house.view_of("dishwasher")["program"] == "eco"
    return house


def test_a_delay_is_one_for_the_program(tmp_path):
    house = slow_until_half_past(tmp_path)
    assert house.actions.need("dishwasher", delay_step_min=45)["delay_min"] == 0
    costs = house.actions.explain("dishwasher")["costs"]
    if same := costs.get("same_cost"):
        assert same["until"] <= local(8, 30).isoformat()


def test_a_new_plan_between_two_looks(tmp_path):
    house = slow_until_half_past(tmp_path)
    old = house.devices.find("dishwasher", house.now)
    house.extra = None
    schedule = house.planner.schedule
    later = {old.id: local(11)}
    house.planner.schedule = replace(
        schedule, starts=later, programs={old.id: "classic"}
    )
    seen = house.devices.describe(old, house.now)
    assert (seen["program"], seen["start_at"]) == ("eco", None)
    seen = house.view_of("dishwasher")
    assert (seen["program"], seen["start_at"]) == ("classic", local(11).isoformat())


@pytest.mark.parametrize("first", [0, 1])
def test_a_long_gentle_program_may_be_the_one_that_fits(tmp_path, first):
    fast = {"id": "fast", "profile_w": [1500], "step_min": 30}
    slow = {"id": "slow", "profile_w": [400] * 2, "step_min": 30}
    pair = [fast, slow] if first == 0 else [slow, fast]
    group = {"id": "cellar", "max_power_w": 1800, "members": ["a", "b"]}
    other = {"id": "b", "programs": [{"profile_w": [800] * 2, "step_min": 30}]}
    house = house_at(
        tmp_path, EIGHT, {"id": "a", "programs": pair}, other, power_groups=[group]
    )
    house.announce("b", ready_by="20:00")
    house.report("set", "b", start="08:00")
    house.announce("a", ready_by="09:00", program="any")
    house.cycle()
    need = house.view_of("a")
    assert (need["program"], need["start_at"]) == ("slow", local(8).isoformat())


def test_a_meter_that_tells_it_late(tmp_path):
    house = slow_until_half_past(tmp_path)
    house.at(8, 32)
    since = local(8, 30)
    need = house.devices.seen_running(
        "dishwasher", "meter", since, rested_since=None, now=house.now
    )
    assert need.program.id == "eco" and need.end == since + 5 * HOUR


def test_a_correction_after_the_time_of_the_wrong_program(tmp_path):
    house = house_at(tmp_path, EIGHT)
    house.actions.running("dishwasher", source="home", program="classic")
    house.at(9, 32)
    assert house.view_of("dishwasher")["state"] == "probably-done"
    need = house.actions.running(
        "dishwasher", source="home", program="eco", started_at=EIGHT.isoformat()
    )
    assert (need["state"], need["ready_at"]) == ("running", local(13).isoformat())


def test_new_profiles_keep_what_any_may_use(tmp_path):
    house = House(tmp_path, [])
    save = house.actions.save_device
    save("machine", {"programs": [SLOW, CLASSIC], "any_programs": ["eco"]})
    saved, _ = save("machine", {"programs": [SLOW, CLASSIC, QUICK]}, keep=True)
    assert saved["any_programs"] == ["eco"]


def test_the_suggestion_costs_nothing_more_than_itself(tmp_path):
    prices = {8: 0.30, 9: 0.30}
    only = {"id": "a", "programs": [LONG, SHORT]}
    house = house_at(tmp_path, EIGHT, only, prices=prices)
    house.announce("a", ready_by="10:00", program="any")
    house.cycle()
    shown = house.view_of("a")
    prices[9] = 0.28  # not enough to move it
    house.cycle()
    need = house.view_of("a")
    assert (need["program"], need["start_at"]) == (shown["program"], shown["start_at"])
    assert need["programs"][0]["extra_cost"] == 0


def test_a_new_machine_takes_the_program_that_leaves_the_others_alone(tmp_path):
    def two(name, watts):
        long = {"id": "long", "profile_w": [watts] * 2, "step_min": 30}
        return {
            "id": name,
            "programs": [long, {"id": "short", "profile_w": [600], "step_min": 30}],
        }

    group = {"id": "tap", "one_at_a_time": True, "members": ["a", "b"]}
    house = house_at(
        tmp_path, EIGHT, two("a", 310), two("b", 290), power_groups=[group]
    )
    house.announce("a", ready_by="09:30", program="any")
    house.cycle()
    # make the long one the one that is shown
    need = house.devices.find("a", house.now)
    house.planner.schedule = Schedule({need.id: EIGHT}, programs={need.id: "long"})
    a = house.view_of("a")
    assert (a["program"], a["start_at"]) == ("long", local(8).isoformat())
    house.announce("b", ready_by="09:30", program="any")
    house.cycle()
    after = house.view_of("a")
    assert (after["program"], after["start_at"]) == (a["program"], a["start_at"])
    assert house.view_of("b")["program"] == "short"


def test_what_somebody_has_set_since_takes_the_place_of_an_alternative(tmp_path):
    group = {"id": "tap", "one_at_a_time": True, "members": ["dishwasher", "b"]}
    other = {"id": "b", "programs": [{"profile_w": [800], "step_min": 30}]}
    house = house_at(
        tmp_path, EIGHT, machine(), other, prices=CHEAP_AT_ELEVEN, power_groups=[group]
    )
    house.announce("dishwasher", ready_by="13:00", program="any")
    house.announce("b", ready_by="20:00")
    house.cycle()
    assert house.view_of("dishwasher")["programs"][1]["start_at"]
    assert house.start("b") < local(13)
    house.report("set", "b", start="suggested")
    need = house.view_of("dishwasher")
    assert need["program"] == "classic" and need["start_at"]
    eco = [p for p in need["programs"] if p["program"] == "eco"][0]
    assert eco["start_at"] is None and eco["extra_cost"] is None


def test_the_program_behind_another_machine_is_one_of_the_list(tmp_path):
    house = house_at(tmp_path, EIGHT, machine("washer"), machine("dryer"))
    house.report("running", "washer", source="home", program="classic")
    house.announce("dryer", ready_by="13:30", program="any", after="washer")
    need = house.view_of("dryer")
    assert need["program"] == "classic" == need["programs"][0]["program"]


def test_what_was_missed_or_is_over_has_one_program(tmp_path):
    house = suggested(tmp_path / "missed")
    house.at(11, 40)
    need = house.view_of("dishwasher")
    assert (need["state"], need["program"]) == ("missed", "classic")
    for what in ("done", "cancel"):
        house = suggested(tmp_path / what)
        need = house.report(what, "dishwasher")
        assert need.program.id == "classic" and need.options == []


def test_a_name_said_after_the_meter_is_learned(tmp_path):
    house = suggested(tmp_path)
    house.at(8, 1)
    need = house.devices.seen_running(
        "dishwasher", "meter", EIGHT, rested_since=None, now=house.now
    )
    assert not need.chosen
    house.actions.running("dishwasher", source="home", program="classic")
    assert house.devices.find("dishwasher", house.now).chosen


def test_a_program_that_was_offered_can_be_taken(tmp_path):
    house = house_at(tmp_path, EIGHT, prices=CHEAP_AT_ELEVEN)
    house.actions.save_device("own", {"programs": [SLOW, CLASSIC]})
    house.announce("own", ready_by="13:00", program="any")
    house.cycle()
    house.actions.save_device("own", {"programs": [CLASSIC]})
    offered = [p["program"] for p in house.view_of("own")["programs"]]
    assert "eco" in offered
    assert house.actions.set_start("own", "now", program="eco")["program"] == "eco"


async def test_an_agent_hears_the_last_moment_of_the_program(tmp_path):
    house = house_at(tmp_path, EIGHT)
    async with Client(create_mcp(house.actions, wait_s=20)) as client:
        need = await Agent(client)(
            "announce", device="dishwasher", program="any", ready_by="13:30"
        )
    assert need["program"] == "eco"
    assert need["latest_start"].startswith("2026-07-06T08:30")
    assert need["other_programs"][0]["latest_start"] == local(12).isoformat()


# -- what was suggested when it started ------------------------------------------------------


def test_a_run_that_was_reported_done_stays_done(tmp_path):
    house = house_at(tmp_path, EIGHT)
    house.actions.running("dishwasher", source="home")
    house.at(9)
    house.actions.done("dishwasher")
    house.at(9, 1)
    need = house.actions.running(
        "dishwasher", source="home", program="eco", started_at=EIGHT.isoformat()
    )
    assert (need["state"], need["program"]) == ("done", "eco")


def test_a_late_report_after_the_plan_has_changed(tmp_path):
    house = slow_until_half_past(tmp_path)
    house.at(8, 31)
    schedule = house.planner.schedule
    (name,) = schedule.programs
    other = replace(schedule, starts={name: local(11)}, programs={name: "classic"})
    house.planner.adopted(other, house.now)
    house.at(8, 32)
    need = house.devices.seen_running(
        "dishwasher", "meter", local(8, 30), rested_since=None, now=house.now
    )
    assert need.program.id == "eco"


def test_a_report_that_comes_after_the_last_moment_of_all(tmp_path):
    house = slow_until_half_past(tmp_path)
    house.at(12, 2)
    assert house.view_of("dishwasher")["state"] == "missed"
    need = house.actions.running(
        "dishwasher", source="home", started_at=local(8, 30).isoformat()
    )
    assert (need["state"], need["program"]) == ("running", "eco")


def test_missed_names_a_program_that_was_possible(tmp_path):
    house = house_at(tmp_path, EIGHT)
    house.announce("dishwasher", not_before="09:00", ready_by="13:30", program="any")
    house.at(12, 2)
    need = house.view_of("dishwasher")
    assert (need["state"], need["program"]) == ("missed", "classic")
    assert need["latest_start"] == local(12).isoformat()


# -- not everything fits, and what waits -----------------------------------------------------


def crowded(path, **by):
    """1000 W are left; `a` has a short program with 1500 W and a gentle one with 400."""
    fast = {"id": "fast", "profile_w": [1500], "step_min": 30}
    slow = {"id": "slow", "profile_w": [400] * 2, "step_min": 30}
    b = {"id": "b", "programs": [{"profile_w": [800] * 2, "step_min": 30}]}
    c = {"id": "c", "programs": [{"profile_w": [800] * 8, "step_min": 30}]}
    group = {"id": "cellar", "max_power_w": 1800, "members": ["a", "b", "c"]}
    machines = {"id": "a", "programs": [fast, slow]}, b, c
    house = house_at(path, EIGHT, *machines, power_groups=[group])
    house.announce("c", ready_by="20:00")
    house.report("set", "c", start="08:00")
    house.announce("a", ready_by=by["a"], program="any")
    house.announce("b", ready_by=by["b"])
    return house


def test_a_diagnosis_without_an_answer_leaves_the_one_before(tmp_path):
    house = crowded(tmp_path, a="09:00", b="09:00")
    solve, asked = house.solver.dry_run, []

    async def slow_one(payload, *, timeout_s):
        if "deferrable_load_max_cost" in payload and any(
            payload["deferrable_load_max_cost"]
        ):
            asked.append(1)
            if len(asked) == 2:
                raise TimeoutError
        return await solve(payload, timeout_s=timeout_s)

    house.solver.dry_run = slow_one
    house.cycle()
    assert len(asked) == 2 and house.start("b") == local(8)


def test_the_earlier_deadline_counts_across_programs(tmp_path):
    house = crowded(tmp_path, a="09:00", b="09:14")
    house.cycle()
    assert house.start("a") == local(8) and house.start("b") is None


def test_an_alternative_waits_for_what_comes_before_it(tmp_path):
    house = house_at(tmp_path, EIGHT, machine("washer"), machine("dryer"))
    house.announce("washer", ready_by="20:00", program="classic")
    house.announce("dryer", ready_by="20:00", program="any", after="washer")
    house.cycle()
    washer, dryer = (house.devices.find(n, house.now) for n in ("washer", "dryer"))
    house.planner.schedule = Schedule(
        {washer.id: EIGHT, dryer.id: local(11)},
        programs={dryer.id: "classic"},
        tried={dryer.id: {"classic": (local(11), 0.0), "eco": (local(9, 45), 0.1)}},
    )
    shown = {p["program"]: p["start_at"] for p in house.view_of("dryer")["programs"]}
    assert shown["eco"] == local(9, 45).isoformat()
    house.at(8, 10)  # nobody has started the washer; at once would be 08:10
    shown = {p["program"]: p["start_at"] for p in house.view_of("dryer")["programs"]}
    assert shown == {"classic": local(11).isoformat(), "eco": None}


def test_the_last_moment_leaves_the_next_one_its_time(tmp_path):
    house = house_at(tmp_path, EIGHT, machine("washer"), machine("dryer"))
    house.announce("washer", ready_by="15:00", program="any")
    house.announce("dryer", ready_by="12:00", program="classic", after="washer")
    need = house.view_of("washer")
    # 12:00 minus 1.5 h, 15 min and 1.5 h
    assert need["latest_start"] == local(8, 45).isoformat()
    classic = [p for p in need["programs"] if p["program"] == "classic"][0]
    assert classic["latest_start"] == need["latest_start"]


@pytest.mark.parametrize("seconds", [10, 61])
def test_a_machine_that_was_started_with_what_was_shown(tmp_path, seconds):
    """Home Assistant starts it, the plan changes, and only then it says that it runs."""
    house = slow_until_half_past(tmp_path)
    house.at(8, 30, second=5)
    schedule = house.planner.schedule
    (name,) = schedule.programs
    other = replace(schedule, starts={name: local(11)}, programs={name: "classic"})
    house.planner.adopted(other, house.now)
    house.now = local(8, 30) + timedelta(seconds=seconds)
    need = house.actions.running("dishwasher", source="home-assistant")
    assert need["program"] == "eco"


def test_a_long_program_is_worth_its_energy_when_little_fits(tmp_path):
    a = [
        {"id": "short", "profile_w": [1200], "step_min": 15},
        {"id": "long", "profile_w": [1000] * 40, "step_min": 15},
    ]
    b = {"id": "b", "programs": [{"profile_w": [1200], "step_min": 15}]}
    c = {"id": "c", "programs": [{"profile_w": [800] * 40, "step_min": 15}]}
    group = {"id": "cellar", "max_power_w": 1800, "members": ["a", "b", "c"]}
    machines = {"id": "a", "programs": a}, b, c
    dear = {h: 1.0 for h in range(24)}
    house = house_at(tmp_path, EIGHT, *machines, prices=dear, power_groups=[group])
    house.announce("c", ready_by="18:00")
    house.report("set", "c", start="08:00")
    house.announce("a", ready_by="18:00", program="any")
    house.announce("b", ready_by="18:00")
    house.cycle()
    need = house.view_of("a")
    assert (need["program"], need["start_at"]) == ("long", local(8).isoformat())


def test_alternatives_stay_when_what_came_before_is_done(tmp_path):
    house = house_at(tmp_path, EIGHT, machine("washer"), machine("dryer"))
    house.report("running", "washer", source="home", program="classic")
    house.announce("dryer", ready_by="20:00", program="any", after="washer")
    house.at(9)
    house.report("done", "washer")
    dryer = house.devices.find("dryer", house.now)
    house.planner.schedule = Schedule(
        {dryer.id: local(11)},
        programs={dryer.id: "classic"},
        tried={dryer.id: {"classic": (local(11), 0.0), "eco": (local(10), 0.1)}},
    )
    shown = {p["program"]: p["start_at"] for p in house.view_of("dryer")["programs"]}
    assert shown == {"classic": local(11).isoformat(), "eco": local(10).isoformat()}
