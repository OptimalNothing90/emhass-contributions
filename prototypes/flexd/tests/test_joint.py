"""A4: all needs planned together, a time for each."""

import asyncio
import random
import time
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from tests.parts import load_config
from flexd.emhass_driver import NoSolution, PlanRejected
from flexd.joint import Schedule
from tests.conftest import make_demand
from tests.house import (
    ECO,
    HORIZON,
    SEVEN,
    STEP,
    TZ,
    House,
    bill,
    device,
    forecasts,
)

HOUR = timedelta(hours=1)
EIGHT = [device(f"machine-{i}", [1500 + 100 * i, 300, 0, 900]) for i in range(8)]


def local(hour, minute=0, day=6):
    return datetime(2026, 7, day, hour, minute, tzinfo=TZ)


def pump(house, **kw):
    """A demand beside the machines."""
    times = {"deadline": SEVEN + 8 * HOUR, "expires_at": SEVEN + 9 * HOUR}
    house.registry.upsert(make_demand(id="pump", **times, **kw), now=house.now)


def drawn(house, names, day=SEVEN):
    """Watts of these machines per step of the day, from the starts flexd shows, at the
    very minute."""
    total = [0.0] * (2 * HORIZON)
    runs = house.runs()
    for d in house.cfg.devices:
        if d.id in names and d.id in runs:
            first, offset = divmod(runs[d.id][0] - day, STEP)
            for i, w in enumerate(d.programs[0].on_grid(STEP, offset)):
                total[first + i] += w
    return total


def test_timer_keeps_the_other_machine_from_the_same_plan(tmp_path, monkeypatch):
    machines = [
        device("a", [1000] * 4),
        device("b", [1000] * 4, delay="start-in", delay_step_min=60),
    ]
    group = {"id": "tap", "one_at_a_time": True, "members": ["a", "b"]}
    house = House(tmp_path, machines, power_groups=[group])
    house.at(7)
    for name in ("a", "b"):
        house.announce(name, ready_by="20:00")
    a, b = house.registry.snapshot(house.now).live
    planner = house.planner
    planner.schedule = Schedule(starts={a.id: local(8, 15), b.id: local(9, 15)})
    holds = planner._holds

    def next_plan(schedule, needs):
        planner.adopted(Schedule(), house.now)  # while answering
        return holds(schedule, needs)

    monkeypatch.setattr(planner, "_holds", next_plan)
    _, second = house.actions.list_devices()
    # 09:00 would be closer, but the first machine still has the tap.
    assert second["need"]["to_set"]["minutes"] == 180


# -- one machine ---------------------------------------------------------------------------


def best_starts(watts, ready_by, now=SEVEN):
    """Every start that costs least, found by trying each one."""
    given = forecasts(now)
    pairs = zip(given["load_power_forecast"], given["pv_power_forecast"], strict=True)
    base = [a - b for a, b in pairs]
    bills = {}
    for k in range((ready_by - now) // STEP - len(watts) + 1):
        grid = list(base)
        for i, w in enumerate(watts):
            grid[k + i] += w
        bills[now + k * STEP] = bill(grid, given["load_cost_forecast"])
    least = min(bills.values())
    return [at for at, cost in bills.items() if cost < least + 1e-6]


def test_the_start_is_the_one_that_trying_every_start_finds(tmp_path):
    """The audit's machine: loaded at 07:00, due at 17:00. Several starts around noon run
    on sun alone and cost the same."""
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer", ready_by="17:00")
    assert house.asked == 1  # announcing triggers a solve
    view = house.view_of("washer")
    assert (view["start_at"], view["reason"]) == (None, "planning")
    assert house.cycle() == "ok"
    best = best_starts(ECO, local(17))
    assert best[0] == local(10, 45) and len(best) == 9
    assert house.start("washer") in best
    view = house.view_of("washer")
    assert datetime.fromisoformat(view["ready_at"]) == house.start("washer") + 2 * HOUR
    assert view["reason"] is None and view["state"] == "open"
    # the live solve got the start as a window without room
    ((first, end, powers),) = house.sent()
    assert SEVEN + first * STEP == house.start("washer")
    assert end - first == len(powers) == len(ECO)


def test_a_program_that_cannot_wait_for_a_step_gets_its_exact_minute(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer", not_before="07:20", ready_by="09:23")
    assert house.cycle() == "ok"
    assert house.start("washer") == local(7, 23)
    house.at(7, 23)
    assert house.start("washer") == local(7, 23)
    house.at(7, 25)
    assert house.view_of("washer")["state"] == "missed"


def test_a_step_that_has_begun_means_at_once(tmp_path):
    house = House(tmp_path, [device("washer", ECO), device("dryer", ECO)])
    house.at(7, 5)
    house.announce("washer", ready_by="09:14")
    house.announce("dryer", ready_by="17:00")
    house.cycle()
    assert house.start("washer") == house.now == local(7, 5)
    shown = house.start("dryer")
    house.now = shown + timedelta(minutes=14)
    assert house.start("dryer") == house.now
    house.now = shown + STEP
    assert house.start("dryer") is None  # until the next plan
    assert house.view_of("dryer")["reason"] == "planning"
    house.cycle()
    assert house.start("dryer") >= house.now


def test_beyond_the_horizon_there_is_a_reason_and_nothing_is_sent(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    ready = local(9, day=8)
    house.announce(
        "washer", not_before=(ready - 3 * HOUR).isoformat(), ready_by=ready.isoformat()
    )
    assert house.cycle() == "skipped"
    assert "EMHASS plans 24 h ahead" in house.view_of("washer")["reason"]
    assert house.driver.live == house.solver.payloads == []


@pytest.mark.parametrize(
    "watts", [[0, 0, 2000, 900], [2000, 900, 0, 0], [2000, 0, 0, 900]]
)
def test_phases_without_power_stay_out_of_quiet_windows(tmp_path, watts):
    """EMHASS's windows look at power: it would put a pause into the quiet hours."""
    quiet = device("washer", watts, quiet=["11:00-13:00"])
    house = House(tmp_path, [quiet, device("other", watts, quiet=["09:00-16:00"])])
    house.announce("washer", ready_by="15:00")
    house.announce("other", ready_by="09:30")
    house.cycle()
    begin, end = house.runs()["washer"]
    assert end <= local(11) or begin >= local(13)
    assert house.runs()["other"][1] <= local(9)
    assert all(min(powers) >= 1 for _, _, powers in house.sent())


# -- together ------------------------------------------------------------------------------


def test_eight_at_once_then_one_set_one_running_one_cancelled(tmp_path):
    names = [d["id"] for d in EIGHT]
    group = {"id": "cellar", "max_power_w": 3500, "members": names[:4]}
    house = House(tmp_path, EIGHT, power_groups=[group])
    house.announce(*names, ready_by="17:00")
    assert house.cycle() == "ok"

    def check():
        runs = house.runs()
        for begin, end in runs.values():
            assert end - begin == HOUR
            assert end <= local(17)
        assert max(drawn(house, names[:4])) <= 3500
        assert len(house.sent()) == len(runs)
        return runs

    assert set(check()) == set(names)
    house.at(8)
    house.report("set", names[0], start="09:07")
    house.report("running", names[1], source="home")
    house.report("cancel", names[2])
    # the rest may clash with what was just decided: no times until they are planned
    assert set(house.runs()) == {names[0], names[1]}
    assert house.view_of(names[3])["reason"] == "planning"
    assert house.cycle() == "ok"
    runs = check()
    assert set(runs) == set(names) - {names[2]}
    assert runs[names[0]][0] == local(9, 7)
    assert runs[names[1]][0] == local(8)
    # by time overlap: 09:07 to 10:07 touches five steps
    assert (4, 9) in [(first, end) for first, end, _ in house.sent()]


def test_who_is_left_out_is_not_the_one_with_the_least_room(tmp_path):
    """The measured case: A can only start now, B and C want the hour behind it. Leaving
    out A does not help."""
    names = ["a", "b", "c"]
    flat = [device(n, [1000] * 4) for n in names]
    group = {"id": "cellar", "max_power_w": 1500, "members": names}
    house = House(tmp_path, flat, power_groups=[group])
    house.announce("a", ready_by="08:00")
    house.announce("b", ready_by="09:00")
    house.announce("c", ready_by="09:05")
    house.cycle()
    runs = house.runs()
    assert runs["a"][0] == local(7) and runs["b"][0] == local(8)
    assert "c" not in runs
    reason = house.view_of("c")["reason"]
    assert reason == "does not fit together with a, b"
    # and it stays that way as long as nothing changes
    house.cycle()
    assert house.view_of("c")["reason"] == reason
    house.at(7, 2)  # nobody has started A in time: now C fits
    house.cycle()
    assert set(house.runs()) == {"b", "c"}


def test_a_machine_that_is_too_strong_is_refused_alone(tmp_path):
    text = """
devices:
  - id: oven
    programs:
      - {id: hot, profile_w: [3000], step_min: 60}
      - {id: warm, profile_w: [500], step_min: 60}
  - {id: washer, programs: [{profile_w: [400], step_min: 60}]}
power_groups: [{id: cellar, max_power_w: 1000, members: [oven, washer]}]
"""
    file = tmp_path / "a.yaml"
    file.write_text(text, "utf-8")
    cfg = load_config(file)
    devices = [d.model_dump(exclude_none=True) for d in cfg.devices]
    groups = [g.model_dump() for g in cfg.power_groups]
    house = House(tmp_path, devices, power_groups=groups)
    house.announce("oven", "washer", ready_by="17:00")
    house.cycle()
    assert house.view_of("oven")["reason"] == "draws 3000 W; cellar allows 1000 W"
    assert house.start("washer") is not None


def test_a_limit_the_household_has_passed_holds_for_the_rest(tmp_path):
    names = ["a", "b", "c"]
    flat = [device(n, [1000] * 4) for n in names]
    group = {"id": "cellar", "max_power_w": 1500, "members": names}
    house = House(tmp_path, flat, power_groups=[group])
    house.report("running", "a", source="home")
    house.report("running", "b", source="home")
    house.announce("c", ready_by="12:00")
    assert house.cycle() == "ok"
    assert house.start("c") >= local(8)


def test_a_house_without_a_plan_blames_no_machine(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.solver.limit = 1000  # the evening alone needs more
    pump(house, energy_target_wh=4000, nominal_power_w=4000)
    house.announce("washer", ready_by="17:00")
    assert house.cycle() == "rejected"
    reason = house.view_of("washer")["reason"]
    assert "no plan even without the open machines" in reason
    assert house.driver.live == []


# -- what the solver can answer -----------------------------------------------------------


@pytest.mark.parametrize("status", ["Optimal", "Optimal (Incumbent)"])
def test_sound_results_are_used(tmp_path, status):
    house = House(tmp_path, [device("washer", ECO)])
    house.solver.status = status
    house.announce("washer", ready_by="17:00")
    assert house.cycle() == "ok"
    assert house.start("washer")


@pytest.mark.parametrize("status", ["Optimal (Relaxed)", "Optimal_Inaccurate"])
@pytest.mark.parametrize("whole", [True, False])
def test_degraded_results_are_used_when_every_load_can_follow(tmp_path, status, whole):
    house = House(tmp_path, [device("washer", ECO)])
    pump(house, interruptible=False)
    house.solver.status = status

    def spoil(records):
        if not whole:  # in two blocks, which only a relaxed solve does
            records[20]["P_deferrable0"] = 2000.0
        return records

    house.solver.spoil = spoil
    house.announce("washer", ready_by="17:00")
    assert house.cycle() == ("ok" if whole else "rejected")
    assert (house.start("washer") is not None) == whole


@pytest.mark.parametrize("status", ["Infeasible", "Unbounded", "Failure", None, "New"])
def test_other_results_are_none(tmp_path, status):
    house = House(tmp_path, [device("washer", ECO)])
    house.solver.status = status
    pump(house)
    house.announce("washer", ready_by="17:00")
    # no plan for the house is an answer; a word flexd does not know is none
    assert house.cycle() == ("rejected" if status == "Infeasible" else "ok")
    assert house.start("washer") is None
    reason = house.view_of("washer")["reason"]
    assert str(status or "missing") in reason
    assert ("even without the open machines" in reason) == (status == "Infeasible")


def test_a_program_torn_apart_is_not_a_result(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])

    def spoil(records):
        records[90]["P_deferrable0"] = 700.0
        return records

    house.solver.spoil = spoil
    house.announce("washer", ready_by="17:00")
    assert house.cycle() == "rejected"


@pytest.mark.parametrize(
    "error",
    [
        PlanRejected("this EMHASS has no dry run"),
        TimeoutError(),
        httpx.ReadTimeout("slow"),
        httpx.HTTPStatusError("500", request=None, response=httpx.Response(500)),
    ],
)
def test_no_answer_is_no_proof(tmp_path, error):
    """The starts shown before stay, checked by the live solve; a new need has a reason."""
    house = House(tmp_path, [device("washer", ECO), device("dryer", ECO)])
    pump(house)
    house.solver.errors = [error]
    house.announce("washer", ready_by="17:00")
    assert house.cycle() == "ok"  # the live plan does not wait for it
    assert house.start("washer") is None
    assert "no start planned" in house.view_of("washer")["reason"]
    house.cycle()
    before = house.start("washer")
    house.announce("dryer", ready_by="17:00")
    house.solver.errors = [error]
    assert house.cycle() == "ok"
    assert house.start("washer") == before
    assert "no start planned" in house.view_of("dryer")["reason"]
    assert len(house.sent()) == 1
    # they do not fit any more: the rest of the house still gets its plan
    house.solver.errors = [error]
    house.driver.live_errors = [PlanRejected("EMHASS found no plan")]
    assert house.cycle() == "ok"
    assert house.start("washer") is None
    assert "does not fit any more" in house.view_of("washer")["reason"]


def test_emhass_away_keeps_the_times_and_says_why_there_are_no_new_ones(tmp_path):
    house = House(tmp_path, [device("washer", ECO), device("dryer", ECO)])
    house.announce("washer", ready_by="17:00")
    house.cycle()
    before = house.start("washer")
    house.announce("dryer", ready_by="17:00")
    house.solver.errors = [httpx.ConnectError("refused")]
    assert house.cycle() == "down"
    assert house.start("washer") == before
    assert house.view_of("dryer")["reason"] == "EMHASS cannot be reached"
    house.restart()  # and after a restart they are still there
    assert house.start("washer") == before


def test_the_budget_covers_the_whole_cycle(tmp_path):
    """Not only the dry runs: everything the driver does for the live solve as well."""
    house = House(tmp_path, [device("washer", ECO)], planning_budget_s=30)
    house.scheduler._budget_s = 0.3
    pump(house)
    limits = []

    async def slow(payload, *, timeout_s):
        limits.append(timeout_s)
        await asyncio.sleep(timeout_s)
        raise TimeoutError

    async def live(payload, last_generated_at=None):
        await asyncio.sleep(5)

    house.driver.dry_run, house.driver.run_cycle = slow, live
    house.announce("washer", ready_by="17:00")
    began = time.monotonic()
    assert house.cycle() == "rejected"
    assert time.monotonic() - began < 1
    assert limits == [] or limits[0] <= 0.2
    assert "longer than the" in house.scheduler.last_reason


# -- the registry is ahead of the solver --------------------------------------------------


def test_set_during_a_solve_drops_the_result(tmp_path):
    house = House(tmp_path, [device("washer", ECO), device("dryer", ECO)])
    house.announce("washer", "dryer", ready_by="17:00")

    def set_washer():
        house.solver.meanwhile = None
        house.report("set", "washer", start="07:30")

    house.solver.meanwhile = set_washer
    asked = house.asked
    assert house.cycle() == "rejected"
    assert house.asked > asked  # one new solve for everything since
    assert "planning again" in house.scheduler.last_reason
    assert house.start("dryer") is None and house.start("washer") == local(7, 30)
    assert house.cycle() == "ok"
    assert house.start("dryer") is not None
    assert (2, 10) in [(first, end) for first, end, _ in house.sent()]


def test_a_result_that_comes_too_late_to_be_started(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer", ready_by="09:01")

    def later():
        house.solver.meanwhile = None
        house.at(7, 3)

    house.solver.meanwhile = later
    house.solver.anchor = lambda: SEVEN
    assert house.cycle() == "rejected"
    assert house.start("washer") is None
    assert house.view_of("washer")["state"] == "missed"


def test_a_schedule_somebody_overruled_is_not_shown(tmp_path):
    house = House(tmp_path, [device("washer", ECO), device("dryer", ECO)])
    house.announce("washer", "dryer", ready_by="17:00")
    house.cycle()
    dryer, washer = house.start("dryer"), house.start("washer")
    house.report("set", "washer", start=washer.isoformat())
    assert house.start("dryer") == dryer  # taken as suggested: nothing to plan anew
    house.report("set", "washer", start="07:30")
    assert house.start("dryer") is None
    house.report("cancel", "washer")
    assert house.start("dryer") == dryer


# -- calm ----------------------------------------------------------------------------------


@pytest.mark.parametrize("threshold, moved", [(0.2, False), (0.05, True)])
def test_shown_times_stay_unless_others_save_more(tmp_path, threshold, moved):
    """A free hour appears at eight: the run costs nothing there instead of 0.105."""
    machines = [device("washer", ECO), device("dryer", ECO)]
    house = House(tmp_path, machines, min_saving=threshold)
    house.announce("washer", ready_by="17:00")
    house.cycle()
    shown, fetch = house.start("washer"), house.fetch

    async def free_at_eight(now, first_step_start):
        given = await fetch(now, first_step_start)
        for k in range(4, 14):
            given["pv_power_forecast"][k] = 0.0
            given["load_cost_forecast"][k] = 0.0
        return given

    house.scheduler._provider = SimpleNamespace(fetch=free_at_eight)
    house.announce("dryer", ready_by="17:00")
    house.cycle()
    assert local(8) <= house.start("dryer") <= local(8, 30)
    assert (house.start("washer") != shown) == moved


def test_a_day_of_new_solves_with_a_noisy_forecast(tmp_path):
    """Every quarter of an hour from 07:00 on, each forecast 15 % off: each machine runs
    once, in time, and the times do not swing."""
    names = ["washer", "dryer", "dishwasher"]
    machines = [
        device("washer", [2000, 400, 200, 500]),
        device("dryer", [900] * 6),
        device("dishwasher", ECO),
    ]
    group = {"id": "cellar", "max_power_w": 2200, "members": ["washer", "dryer"]}
    house = House(tmp_path, machines, power_groups=[group])
    house.noise = random.Random(4)
    house.announce(*names, ready_by="17:00")
    shown, started, moves = {}, {}, 0
    for step in range(48):
        house.now = SEVEN + step * STEP + timedelta(seconds=5)
        assert house.cycle() in ("ok", "skipped")
        for name in names:
            view = house.view_of(name)
            if view["state"] != "open":
                continue
            at = house.start(name)
            assert at is not None, (house.now, name, view)
            if name in shown and abs(at - shown[name]) >= STEP:
                moves += 1
            shown[name] = at
            if at <= house.now + timedelta(seconds=1):
                assert name not in started
                started[name] = at
                house.report("running", name, source="home")
    assert set(started) == set(names)
    for name in names:
        view = house.view_of(name)
        assert view["state"] == "probably-done" and not view["misses_ready_by"]
        assert abs(started[name] - shown[name]) < STEP
    assert moves <= 2


# -- the rest ------------------------------------------------------------------------------


def test_a_house_without_machines_is_planned_as_before(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    assert house.cycle() == "skipped"
    pump(house)
    assert house.cycle() == "ok"
    (payload,) = house.driver.live
    assert house.solver.payloads == []
    for key in (
        "deferrable_load_max_cost",
        "set_deferrable_startup_penalty",
        "deferrable_load_groups",
        "lp_solver_mip_rel_gap",
        "def_availability",
    ):
        assert key not in payload


@pytest.mark.parametrize(
    "raw",
    [
        3,
        {"starts": 3},
        {
            "starts": {"washer-1": "2026-07-06T10:00:00"},
            "commitments": {},
            "reasons": {},
        },
    ],
)
def test_stored_times_that_cannot_be_read_are_none(raw):
    assert Schedule.from_json(raw) == Schedule()


def test_plan_and_times_are_stored_as_one(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer", ready_by="17:00")
    house.cycle()
    assert Schedule.from_json(house.view.schedule) == house.planner.schedule
    kept, generated = house.start("washer"), house.view.generated_at
    house.restart()
    assert (house.start("washer"), house.view.generated_at) == (kept, generated)


# -- found by the review ---------------------------------------------------------------------


def two_in_a_row(tmp_path, **kw):
    """A at 08:00 and B behind it: the limit takes one at a time."""
    names = ["a", "b"]
    group = {"id": "cellar", "max_power_w": 2000, "members": names}
    flat = [device(n, [2000]) for n in names]
    house = House(tmp_path, flat, power_groups=[group], **kw)
    house.at(7, 45)
    house.announce("a", not_before="08:00", ready_by="08:15")
    house.announce("b", not_before="08:00", ready_by="08:45")
    house.cycle()
    a, b = house.planner.schedule.starts  # both of B's places are as good
    house.planner.schedule = Schedule({a: local(8), b: local(8, 15)})
    return house


def test_a_late_start_never_meets_the_next_machine(tmp_path):
    house = two_in_a_row(tmp_path)
    house.at(8, 0, second=30)  # on time, as far as a hand can be
    assert house.start("b") == local(8, 15)
    house.report("running", "a", source="home")
    assert house.start("b") == local(8, 15)
    house = two_in_a_row(tmp_path / "late")
    house.report("set", "a", start="08:05")
    assert house.start("b") is None  # A reaches into B's step
    house.cycle()
    assert house.start("b") == local(8, 30)


def test_times_of_two_plans_never_share_an_answer(tmp_path):
    house = House(tmp_path, [device("a", ECO), device("b", ECO)])
    house.announce("a", "b", ready_by="17:00")
    house.cycle()
    one = house.planner.schedule
    (a, first), (b, second) = one.starts.items()
    other = Schedule({a: second, b: first}, {}, {})
    seen, placement = [], house.planner.placement

    def once(*args):
        seen.append(args)
        out = placement(*args)
        house.planner.schedule = other  # the cycle ends right now
        return out

    house.planner.placement = once
    for answer in (house.actions.list_needs, house.actions.list_devices):
        house.planner.schedule = one
        seen.clear()
        needs = [n.get("need", n) for n in answer()]
        got = {n["id"]: datetime.fromisoformat(n["start_at"]) for n in needs}
        assert got == one.starts and len(seen) == 1


def test_a_device_with_another_power_makes_the_result_old(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    pump(house)
    house.announce("washer", ready_by="17:00")

    def stronger():
        house.solver.meanwhile = None
        pump(house, nominal_power_w=3000)

    def less_to_do():
        house.solver.meanwhile = None
        pump(house, nominal_power_w=3000, energy_target_wh=1000)

    house.solver.meanwhile = stronger
    assert house.cycle() == "rejected"
    house.solver.meanwhile = less_to_do  # a meter reading is no reason to start over
    assert house.cycle() == "ok"


def test_groups_hold_without_a_machine_too(tmp_path):
    group = {"id": "cellar", "max_power_w": 2500, "members": ["pump", "washer"]}
    house = House(tmp_path, [device("washer", ECO)], power_groups=[group])
    pump(house)
    house.cycle()
    (sent,) = house.driver.live[-1]["deferrable_load_groups"]
    assert sent == {"names": ["deferrable0"], "max_power": 2500}


def test_a_program_of_a_whole_day_is_worth_more_than_it_costs(tmp_path):
    days = [device(n, [1000], step_min=1440) for n in ("a", "b")]
    group = {"id": "cellar", "max_power_w": 1000, "members": ["a", "b"]}
    house = House(tmp_path, days, power_groups=[group])
    tomorrow = local(7, day=7).isoformat()
    house.announce("a", "b", ready_by=tomorrow)
    house.cycle()
    assert len(house.runs()) == 1
    asked = [p for p in house.solver.payloads if any(p["deferrable_load_max_cost"])]
    assert asked[0]["costfun"] == "profit"
    # the same deadline: nobody comes first, so cost decides
    assert len(set(asked[0]["deferrable_load_max_cost"])) == 1


def test_a_limit_that_is_met_exactly_is_met(tmp_path):
    names = ["a", "b"]
    group = {"id": "cellar", "max_power_w": 1000, "members": names}
    machines = [device("a", [1000, 0]), device("b", [1000])]
    house = House(tmp_path, machines, power_groups=[group])
    house.announce("a", ready_by="07:30")
    house.announce("b", not_before="07:15", ready_by="07:30")
    house.cycle()
    assert set(house.runs()) == {"a", "b"}


def test_what_a_solver_leaves_behind(tmp_path):
    """10 W of a 2 kW pump is on for a switch, and half a watt is not."""
    house = House(tmp_path, [device("washer", ECO)])
    pump(house, energy_target_wh=500)
    house.solver.status = "Optimal (Relaxed)"
    house.announce("washer", ready_by="17:00")

    def leftover(watts):
        def spoil(records):
            records[2]["P_deferrable0"] = watts
            return records

        house.solver.spoil = spoil

    leftover(10.0)
    assert house.cycle() == "rejected"
    leftover(0.4)
    assert house.cycle() == "ok"
    begin = local(7, 30)
    assert not house.view.demand_view("pump", begin).on
    assert house.view.demand_view("pump", house.now).on


def test_a_forecast_shorter_than_the_horizon_has_a_reason(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.solver.spoil = lambda records: records[:48]
    house.announce("washer", ready_by="17:00")
    house.cycle()
    assert "48 of 96 steps" in house.view_of("washer")["reason"]


def test_without_a_comparison_the_shown_times_stay(tmp_path):
    house = House(tmp_path, [device("washer", ECO)], min_saving=0)
    house.announce("washer", ready_by="17:00")
    house.cycle()
    shown = local(8)
    house.planner.schedule = replace(
        house.planner.schedule,
        starts=dict.fromkeys(house.planner.schedule.starts, shown),
    )
    house.solver.errors = [None, TimeoutError()]
    house.cycle()
    assert house.start("washer") == shown


@pytest.mark.parametrize(
    "groups, words",
    [
        ("[{id: g, max_power_w: 900, members: [washer]}]", "washer alone draws 1000 W"),
        ("[{id: g, max_power_w: 0, members: [washer]}]", "greater than 0"),
        ("[{id: g, max_power_w: 2000, members: []}]", "at least 1"),
        ("[" + "{id: g, max_power_w: 2000, members: [washer]}," * 2 + "]", "duplicate"),
    ],
)
def test_wrong_groups_do_not_start(tmp_path, groups, words):
    file = tmp_path / "flexd.yaml"
    file.write_text(
        "devices: [{id: washer, programs: [{profile_w: [1000], step_min: 60}]}]\n"
        f"power_groups: {groups}\n",
        "utf-8",
    )
    with pytest.raises(ValueError, match=words):
        load_config(file)


def test_no_solution_stands_apart_from_no_answer():
    assert issubclass(NoSolution, PlanRejected)


def test_a_machine_no_limit_lets_run_is_not_saved(tmp_path):
    group = {"id": "cellar", "max_power_w": 1000, "members": ["oven"]}
    house = House(tmp_path, [], power_groups=[group])
    with pytest.raises(ValueError, match="oven draws 3000 W; cellar allows 1000 W"):
        house.actions.save_device(
            "oven", {"programs": [{"profile_w": [3000], "step_min": 60}]}
        )


# -- a demand whose controller learns of a plan minutes later ---------------------------------


@pytest.fixture
def slow(tmp_path):
    """A house with a pump that runs from now on, planned at 07:00."""
    house = House(tmp_path, [device("washer", [2000] * 4)])
    pump(house, steady=True, modulating=True, energy_target_wh=3000)
    assert house.cycle() == "ok"
    house.at(7, 15)
    return house


def test_the_beginning_step_stays_as_planned(slow):
    assert slow.cycle() == "ok"
    (watts,) = slow.driver.live[-1]["def_current_power"]
    assert watts == slow.driver.live[-1]["nominal_power_of_deferrable_loads"][0]


def test_other_demands_are_planned_freely(tmp_path):
    house = House(tmp_path, [])
    pump(house, modulating=True, energy_target_wh=3000)
    house.cycle()
    house.at(7, 15)
    house.cycle()
    assert house.driver.live[-1]["def_current_power"] == [0]


def test_a_pause_stays_a_pause_while_the_rest_still_fits(tmp_path):
    house = House(tmp_path, [])
    pump(house, steady=True, modulating=True, window_start=SEVEN + HOUR)
    house.cycle()
    house.at(7, 15)
    pump(house, steady=True, modulating=True)
    house.cycle()
    assert house.driver.live[-1]["start_timesteps_of_each_deferrable_load"] == [1]
    # behind schedule: it needs every step there is
    all_of_it = 2000 * (SEVEN + 8 * HOUR - house.now) / HOUR
    pump(house, steady=True, modulating=True, energy_target_wh=all_of_it)
    house.cycle()
    assert house.driver.live[-1]["start_timesteps_of_each_deferrable_load"] == [0]


def test_a_plan_matters_more_than_calm(slow):
    slow.driver.live_errors = [PlanRejected("Infeasible")]
    assert slow.cycle() == "ok"
    assert [p["def_current_power"] for p in slow.driver.live[-2:]] == [[2000], [0]]


def test_a_machine_matters_more_than_calm(tmp_path):
    """The washer has to start by 07:30. A pump that may not begin before that is in its
    way; one that may begin at once is not."""
    group = {"id": "cellar", "max_power_w": 3000, "members": ["washer", "pump"]}
    washer = device("washer", [2000] * 4)
    house = House(tmp_path, [washer], power_groups=[group])
    pump(house, steady=True, window_start=SEVEN + HOUR, energy_target_wh=500)
    house.cycle()
    house.at(7, 15)
    pump(house, steady=True, energy_target_wh=500)
    house.announce("washer", ready_by="08:30")
    assert house.cycle() == "ok"
    assert house.start("washer") == local(7, 30)


# -- found on the day in fast motion (tests/e2e/check_day.py) ----------------------------------


def test_the_last_moment_is_a_minute_long(tmp_path):
    """The best start is also the last one, and whoever asks at 07:00:05 has not missed
    it."""
    house = House(tmp_path, [device("washer", [2000] * 4)])
    house.announce("washer", ready_by="08:00")
    assert house.cycle() == "ok"
    house.at(7, second=5)
    assert house.view_of("washer")["phase"] == "now"
    assert house.cycle() == "ok"
    assert house.view_of("washer")["phase"] == "now"
    house.report("running", "washer", source="home")
    assert house.view_of("washer")["misses_ready_by"] is False
    late = House(tmp_path / "late", [device("washer", [2000] * 4)])
    late.announce("washer", ready_by="08:00")
    late.at(7, 1, second=1)
    assert late.view_of("washer")["phase"] == "missed"
