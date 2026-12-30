"""Asking when to start a machine, and saying that something runs, for any automation (C4).
The guide's own examples are in test_guide_for_any.py."""

import asyncio
import threading
import time
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from flexd.emhass_driver import NoSolution, PlanRejected
from flexd.errors import Invalid, NoAnswer, Unknown
from tests.house import HORIZON, SEVEN, House, device, served
from tests.test_joint import local, pump

DISHWASHER = {"type": "dishwasher"}
ONE = {"programs": [{"energy_wh": 900, "duration_min": 60}]}
PUMP = {"name": "Pool pump", "power_w": 800, "duration_min": 120}


def house_at(tmp_path, *machines, hour=16, **kw):
    now = SEVEN + timedelta(hours=hour - 7)
    house = House(tmp_path, list(machines or [DISHWASHER]), now=now, **kw)
    house.cycle()
    return house


def ask(house, device="dishwasher", **wishes):
    return asyncio.run(house.actions.recommend(device, **wishes))


# -- asking --------------------------------------------------------------------------------


def test_what_it_says_is_what_announcing_gives(tmp_path):
    house = house_at(tmp_path)
    said = ask(house)
    assert said["state"] == "none" and house.registry.program_needs(house.now) == []
    house.actions.announce("dishwasher", source="page")
    house.cycle()
    need = house.view_of("dishwasher")
    same = ("start_at", "latest_start", "ready_at", "ready_by", "program")
    assert {k: said[k] for k in same} == {k: need[k] for k in same}
    begins = datetime.fromisoformat(said["start_at"])
    assert said["delay_min"] == (begins - house.now) / timedelta(minutes=1)
    # now it says what holds for the load that waits
    assert ask(house) == said | {"state": "open"}


def test_asking_often_solves_once_and_leaves_nothing(tmp_path):
    house = house_at(tmp_path, at_home=["07:00-08:00", "16:00-22:00"])
    before = len(house.solver.payloads)

    async def often():
        answers = await asyncio.gather(
            *(house.actions.recommend("dishwasher") for _ in range(10))
        )
        for _ in range(10):
            house.now += timedelta(seconds=10)
            answers.append(await house.actions.recommend("dishwasher"))
        return answers

    answers = asyncio.run(often())
    assert len({a["start_at"] for a in answers}) == 1
    assert len(house.solver.payloads) - before <= 3  # one question, not twenty
    assert house.registry.program_needs(house.now) == []


def test_many_machines_at_once(tmp_path):
    names = [f"m{i}" for i in range(7)]
    machine = {"programs": [{"energy_wh": 900, "duration_min": 60}]}
    house = house_at(tmp_path, *({"id": n} | machine for n in names))

    async def all_of_them():
        return await asyncio.gather(*map(house.actions.recommend, names))

    assert all(said["start_at"] for said in asyncio.run(all_of_them()))


def test_it_is_asked_anew_when_something_has_changed(tmp_path):
    house = house_at(tmp_path, DISHWASHER, {"type": "washing-machine"})
    ask(house)
    before = len(house.solver.payloads)
    house.actions.set_exception("quiet", until="23:00")
    ask(house)
    assert len(house.solver.payloads) > before
    before = len(house.solver.payloads)
    house.actions.running("washing-machine", source="page")
    ask(house)
    assert len(house.solver.payloads) > before


def test_what_changes_while_it_is_worked_out_counts(tmp_path):
    """Somebody says "quiet" in the middle of the question."""
    house = house_at(tmp_path, worth_waiting=100)
    assert ask(house)["delay_min"] == 0
    house.now += timedelta(minutes=6)

    def meanwhile():
        house.solver.meanwhile = None
        house.actions.set_exception("quiet", until="18:30")

    house.solver.meanwhile = meanwhile
    said = ask(house)
    assert said["delay_min"] >= 143 and said["start_at"] >= "2026-07-06T18:30"


def test_other_words_leave_what_was_said_before(tmp_path):
    house = house_at(tmp_path, worth_waiting=100)
    house.actions.announce("dishwasher", source="page", not_before="18:00")
    house.cycle()
    said = ask(house, ready_by="23:00")
    assert said["start_at"].startswith("2026-07-06T18:") and said["delay_min"] == 120
    assert said["ready_by"].startswith("2026-07-06T23:00")
    assert not house.view_of("dishwasher")["ready_by"].startswith("2026-07-06T23")


def test_the_plain_minutes_are_never_too_soon(tmp_path):
    house = house_at(tmp_path, worth_waiting=100)
    where = "/simple/devices/dishwasher/recommendation/start_at_in_min"
    with served(house) as flexd:
        minutes = lambda **kw: httpx.get(flexd + where, params=kw).text  # noqa: E731
        assert minutes() == "0"
        house.now -= timedelta(seconds=30)
        assert minutes(not_before="2026-07-06T16:00:00+02:00") == "1"
        house.actions.running("dishwasher", source="page")
        assert minutes() == "-1"


def test_a_plan_that_changes_twice_meanwhile(tmp_path):
    house, left = house_at(tmp_path), [22, 23]

    def meanwhile():
        if left:
            house.actions.set_exception("quiet", until=f"{left.pop()}:00")

    house.solver.meanwhile = meanwhile
    assert ask(house)["start_at"]
    assert not left


def test_no_signal_when_its_place_is_taken(tmp_path):
    """One at a time: the other one has a time of its own that this one would now reach
    into."""
    machine = {"programs": [{"energy_wh": 900, "duration_min": 60}]}
    group = {"id": "one", "members": ["a", "b"], "one_at_a_time": True}
    both = [{"id": "a"} | machine, {"id": "b"} | machine]
    house = house_at(tmp_path, *both, worth_waiting=100, power_groups=[group])
    house.actions.announce("a", source="page")
    house.cycle()
    assert ask(house, "a", ready_by="23:00")["start_now"]
    house.actions.running("b", source="page")
    said = ask(house, "a", ready_by="23:00")
    assert not said["start_now"] and said["delay_min"] != 0


def test_not_now_when_it_has_become_quiet_since_its_time_was_taken(tmp_path):
    house = house_at(tmp_path, {"id": "m", "delay": "none"} | ONE, worth_waiting=100)
    house.actions.announce("m", source="page")
    house.actions.set_start("m", "17:00")
    house.now += timedelta(minutes=50)
    house.actions.set_exception("quiet", until="19:00")
    house.now += timedelta(minutes=10)
    house.cycle()
    said = ask(house, "m")
    assert said["delay_min"] is None and not said["start_now"]


def test_a_report_while_the_answer_is_put_together(tmp_path):
    house = house_at(tmp_path, worth_waiting=100)
    house.actions.announce("dishwasher", source="page")
    house.cycle()
    describe, reported = house.device_view.describe, []

    def then_a_report(*args, **kw):
        said = describe(*args, **kw)
        if not reported:
            reported.append(True)
            house.actions.running("dishwasher", source="page")
        return said

    house.device_view.describe = then_a_report
    said = ask(house)
    assert said["state"] == "running" and said["delay_min"] is None


def test_whoever_changes_a_machine_on_trial_keeps_it(tmp_path):
    house = house_at(tmp_path)
    report(house, **PUMP)
    house.actions.save_device("pump", {"name": "Pool"}, keep=True)  # as agents do
    pump = next(d for d in house.actions.list_devices() if d["id"] == "pump")
    assert not pump["on_trial"] and pump["name"] == "Pool"


def test_a_machine_is_not_forgotten_before_its_run_is_noted(tmp_path):
    house = house_at(tmp_path)
    ticks, take_in = [], house.devices.take_in

    def then_a_tick(*args, **kw):
        take_in(*args, **kw)
        ticks.append(threading.Thread(target=house.actions.tick))
        ticks[0].start()
        time.sleep(0.2)

    house.devices.take_in = then_a_tick
    assert report(house, **PUMP)["state"] == "running"
    ticks[0].join()
    assert house.view_of("pump")["state"] == "running"


def test_too_many_questions(tmp_path):
    house = house_at(tmp_path)

    async def many():
        questions = [
            house.actions.recommend("dishwasher", ready_by=f"{h}:{m}")
            for h in (21, 22)
            for m in range(10, 20)
        ]
        return await asyncio.gather(*questions, return_exceptions=True)

    answers = asyncio.run(many())
    refused = [a for a in answers if isinstance(a, NoAnswer)]
    assert len(refused) == 10 and len(answers) == 20


def test_a_question_leaves_no_trace(tmp_path):
    house = house_at(tmp_path, DISHWASHER, device("washer", [2000] * 4))
    house.announce("washer")
    house.cycle()

    def all_there_is():
        return (
            {p.name: p.read_bytes() for p in house.path.rglob("*") if p.is_file()},
            house.view.raw_plan,
            house.scheduler.planner.schedule,
            house.registry.snapshot(house.now).generation,
            len(house.driver.live),
            house.scheduler.last_result,
        )

    before = all_there_is()
    assert ask(house)["start_at"] and all_there_is() == before


@pytest.mark.parametrize(
    "error, said",
    [
        (PlanRejected("busy"), "busy"),
        (httpx.ConnectError("gone"), "ConnectError"),
        (TimeoutError(), "ask again"),
        (NoSolution("Infeasible"), None),  # that is an answer
    ],
)
@pytest.mark.parametrize(
    "wish",
    ["", "not_before=2026-07-07T22:00%2B02:00&ready_by=2026-07-08T09:00%2B02:00"],
)  # the second is later than the plan goes, and has no start to try
def test_emhass_gives_no_answer(tmp_path, error, said, wish):
    house = house_at(tmp_path)
    house.solver.errors = [error] * 9
    url = f"/api/v1/devices/dishwasher/recommendation?{wish}"
    answer = TestClient(house.flexd.web_app(), base_url="http://localhost").get(url)
    if said is None:
        assert "Infeasible" in answer.json()["reason"]
    else:
        assert answer.status_code == 503 and said in answer.json()["detail"]
    assert house.scheduler.last_result != "rejected"


def test_an_answer_that_is_too_short_is_none(tmp_path):
    house = house_at(tmp_path)
    house.solver.spoil = lambda records: records[:8]
    with pytest.raises(NoAnswer, match="8 of 96 steps"):
        ask(house)


def test_the_house_is_read_when_it_is_the_questions_turn(tmp_path):
    house = house_at(tmp_path)

    async def later():
        async with house.scheduler._cycle_lock:
            question = asyncio.create_task(house.actions.recommend("dishwasher"))
            await asyncio.sleep(0.02)
            house.now = SEVEN + timedelta(hours=18)
        return await question

    assert asyncio.run(later())["start_at"] >= house.now.isoformat()


def test_a_question_and_a_cycle_take_turns(tmp_path):
    house = house_at(tmp_path, DISHWASHER, device("washer", [2000] * 4))
    house.announce("washer")
    house.cycle()
    solve, running = house.solver.dry_run, []

    async def one_at_a_time(payload, *, timeout_s):
        assert not running
        running.append(1)
        await asyncio.sleep(0.01)
        running.clear()
        return await solve(payload, timeout_s=timeout_s)

    house.solver.dry_run = one_at_a_time

    async def both():
        questions = (house.actions.recommend(d) for d in ("dishwasher", "washer"))
        return await asyncio.gather(*questions, house.scheduler.run_once())

    first, second, cycle = asyncio.run(both())
    assert first["start_at"] and second["start_at"] and cycle == "ok"


def test_a_steady_pump_is_as_calm_as_in_the_live_plan(tmp_path):
    house = House(tmp_path, [DISHWASHER])
    pump(house, steady=True, modulating=True, window_start=SEVEN + timedelta(hours=1))
    house.cycle()
    house.now = SEVEN + timedelta(minutes=15)
    pump(house, steady=True, modulating=True)
    assert ask(house)["start_at"]
    sent = house.solver.payloads[-1]
    assert 1 in sent["start_timesteps_of_each_deferrable_load"]


def test_waiting_for_a_cycle_counts(tmp_path, monkeypatch):
    house = house_at(tmp_path)
    monkeypatch.setattr("flexd.scheduler.QUESTION_BUDGET_S", 0.05)

    async def while_it_plans():
        async with house.scheduler._cycle_lock:
            await house.actions.recommend("dishwasher")

    with pytest.raises(NoAnswer, match="ask again"):
        asyncio.run(while_it_plans())
    monkeypatch.undo()
    assert ask(house)["start_at"]


def test_no_answer_is_not_kept(tmp_path):
    house = house_at(tmp_path)
    house.solver.errors = [OSError("away")] * 5
    with pytest.raises((NoAnswer, OSError)):
        ask(house)
    house.solver.errors = []
    assert ask(house)["start_at"]


def test_a_wish_and_one_that_cannot_be(tmp_path):
    house = house_at(tmp_path)
    assert ask(house, ready_by="20:15")["start_at"].startswith("2026-07-06T16:")
    late = ask(house, ready_by="16:30")
    assert late["start_at"] is None and late["delay_min"] is None
    assert "the last start to be ready by" in late["reason"]
    # for the load that waits: what if it had to be ready by then
    house.actions.announce("dishwasher", source="page")
    house.cycle()
    was = house.view_of("dishwasher")["start_at"]
    assert ask(house, ready_by="20:15")["start_at"] < was
    assert house.view_of("dishwasher")["start_at"] == was


def test_asking_for_one_that_runs_or_is_not_there(tmp_path):
    house = house_at(tmp_path)
    with pytest.raises(Unknown, match="known: dishwasher"):
        ask(house, "dishwahser")
    house.actions.running("dishwasher", source="page")
    said = ask(house)
    # 0 would be "start it now"
    assert said["state"] == "running" and said["delay_min"] is None
    assert not said["start_now"]


def test_starts_that_cost_the_same_are_said_to(tmp_path):
    house = House(tmp_path, [device("washer", [2000] * 4)])
    cheap = [0.30] * 12 + [0.10] * 16 + [0.30] * (HORIZON - 28)  # 10:00 to 14:00
    house.extra = {"pv_power_forecast": [0.0] * HORIZON, "load_cost_forecast": cheap}
    house.announce("washer", ready_by="20:00")
    house.cycle()
    answer = house.actions.explain("washer")
    same = answer["costs"]["same_cost"]
    assert same == {"from": local(10).isoformat(), "until": local(13).isoformat()}
    assert any("costs the same" in line for line in answer["because"])


def test_the_signal_is_that_of_the_announced_load(tmp_path):
    """Nobody has said that anything is in it."""
    house = house_at(tmp_path, worth_waiting=100)
    said = ask(house)
    assert said["delay_min"] == 0 and not said["start_now"]
    house.actions.announce("dishwasher", source="page")
    house.cycle()
    said = ask(house)
    assert said["start_now"] and said["start_now_until"]


# -- a machine nobody has described -------------------------------------------------------


def report(house, device="pump", **kw):
    return house.actions.running(device, source="script", **kw)


def test_it_is_in_the_plan_and_on_trial(tmp_path):
    house = house_at(tmp_path)
    run = report(house, **PUMP)
    assert run["state"] == "running" and run["name"] == "Pool pump"
    assert run["requirement"]["energy_wh"] == 1600
    house.cycle()
    assert "pump-1" in house.scheduler.planner.schedule.commitments
    pump = next(d for d in house.actions.list_devices() if d["id"] == "pump")
    assert pump["on_trial"] and house.actions.done("pump")["state"] == "done"


def test_a_mistyped_id_becomes_no_machine(tmp_path):
    house = house_at(tmp_path)
    with pytest.raises(Unknown, match="dishwasher.*power_w and duration_min"):
        report(house, "dishwahser")
    with pytest.raises(Unknown) as refused:  # the machine is known, its program is not
        report(house, "dishwasher", program="ecco")
    assert "power_w" not in str(refused.value)
    with pytest.raises(Invalid, match="power_w and duration_min"):
        report(house, power_w=800)
    with pytest.raises(Invalid, match="duration_min"):
        report(house, power_w=800, duration_min=5000)
    with pytest.raises(Invalid, match="duration_min"):
        report(house, power_w=800, duration_min=1e-10)
    assert [d["id"] for d in house.actions.list_devices()] == ["dishwasher"]


def test_what_is_described_counts_for_more_than_a_report(tmp_path):
    house = house_at(tmp_path)
    before = house.actions.list_devices()[0]["definition"]
    run = report(house, "dishwasher", **PUMP)
    assert run["program"] == "eco"
    assert house.actions.list_devices()[0]["definition"] == before


def test_it_may_be_another_run_the_next_time(tmp_path):
    house = house_at(tmp_path)
    report(house, **PUMP)
    report(house, **PUMP | {"duration_min": 30})  # it runs: the same report again
    assert house.view_of("pump")["requirement"]["duration_min"] == 120
    house.actions.done("pump")
    house.now += timedelta(hours=1)
    report(house, **PUMP | {"duration_min": 30})
    assert house.view_of("pump")["requirement"]["duration_min"] == 30


def test_it_goes_again_unless_somebody_keeps_it(tmp_path):
    house = house_at(tmp_path)
    for name in ("pump", "heater"):
        report(house, name, **PUMP)
    house.actions.done("pump")
    house.actions.done("heater")
    kept = next(d for d in house.actions.list_devices() if d["id"] == "heater")
    definition = {k: v for k, v in kept["definition"].items() if k != "on_trial"}
    house.actions.save_device("heater", definition)
    house.now += timedelta(days=6)
    house.actions.tick()
    assert len(house.actions.list_devices()) == 3
    house.now += timedelta(days=1, minutes=1)
    house.actions.tick()
    assert {d["id"] for d in house.actions.list_devices()} == {"dishwasher", "heater"}
