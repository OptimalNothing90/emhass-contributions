"""What broke in a simulated family week (audits/2026-12-25-family-week.md)."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client

from flexd.transports.mcp_server import create_mcp
from tests.house import SEVEN, House, evcc_house, evcc_says, charge_point
from tests.test_joint import HOUR, local
from tests.test_mcp import Agent

DISHWASHER, WASHER, DRYER = (
    {"type": kind} for kind in ("dishwasher", "washing-machine", "dryer")
)


def web(house):
    return TestClient(house.flexd.web_app(), base_url="http://flexd.lan")


# -- "done" only when it is known --------------------------------------------------------------


def after(path, *reports, hours=9):
    """The state some hours after these reports, as every client hears it."""
    house = House(path, [DISHWASHER])
    house.announce("dishwasher", ready_by="20:00")
    for what in reports:
        more = {"start": "07:00"} if what == "set" else {}
        more |= {"source": "home"} if what == "running" else {}
        house.report(what, "dishwasher", **more)
    house.now = SEVEN + hours * HOUR
    need = house.view_of("dishwasher")
    simple = web(house).get("/simple/devices/dishwasher/state").text
    assert simple == need["state"] == need["phase"]
    return need["state"]


@pytest.mark.parametrize(
    "reports, state",
    [
        (["running", "done"], "done"),
        (["running"], "probably-done"),
        (["set"], "unconfirmed"),
        (["set", "running"], "probably-done"),
        (["set", "done"], "done"),
    ],
)
def test_done_is_said_only_when_it_is_known(tmp_path, reports, state):
    assert after(tmp_path, *reports) == state


async def test_an_agent_hears_what_is_not_known(tmp_path):
    house = House(tmp_path, [DISHWASHER])
    house.announce("dishwasher", ready_by="20:00")
    house.report("set", "dishwasher", start="07:00")
    house.now = SEVEN + 9 * HOUR
    async with Client(create_mcp(house.actions)) as client:
        (seen,) = (await Agent(client)("overview"))["devices"]
    assert seen["need"]["state"] == "unconfirmed" and "look" in seen["need"]["next"]


def test_the_next_load_can_come_all_the_same(tmp_path):
    house = House(tmp_path, [DISHWASHER])
    house.announce("dishwasher", ready_by="20:00")
    house.report("set", "dishwasher", start="07:00")
    house.now = SEVEN + 9 * HOUR
    _, new = house.actions.announce("dishwasher", source="home", ready_by="22:00")
    assert new


# -- a dryer keeps its quiet night ---------------------------------------------------------------


def test_own_rules_leave_a_dryer_its_quiet_night(tmp_path):
    house = House(tmp_path, [])
    rules = [{"if_started_between": "06:00-22:00", "finish_by": "21:00"}]
    saved, _ = house.actions.save_device(
        "dryer", {"type": "dryer", "deadline_rules": rules}
    )
    assert saved["definition"]["quiet"] == ["22:00-06:00"]
    assert len(saved["definition"]["deadline_rules"]) == 1
    # and the other way round
    saved, _ = house.actions.save_device("dryer", {"type": "dryer", "quiet": []})
    assert saved["definition"]["quiet"] == [] and saved["definition"]["deadline_rules"]


def test_what_a_type_says_for_safety_is_told_with_its_reason(tmp_path):
    house = House(tmp_path, [DRYER, WASHER])
    dryer, washer = house.actions.list_devices()
    assert dryer["safety"]["quiet"] == ["22:00-06:00"] and dryer["safety"]["kept"]
    assert "fire" in dryer["safety"]["why"]
    assert washer["safety"] is None
    house.actions.save_device("towels", {"type": "dryer", "quiet": ["23:00-05:00"]})
    (towels,) = [d for d in house.actions.list_devices() if d["id"] == "towels"]
    assert not towels["safety"]["kept"]


async def test_an_agent_hears_that_the_night_is_open(tmp_path):
    house = House(tmp_path, [])
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        said = await ask("save_device", id="dryer", type="dryer", quiet=[])
        assert "fire" in said["warning"]
        said = await ask("save_device", id="dryer", quiet=["22:00-06:00"])
        assert "warning" not in said


# -- announcing again ------------------------------------------------------------------------------


def test_announcing_again_with_other_values_changes_the_need(tmp_path):
    house = House(tmp_path, [WASHER])
    say = lambda **kw: house.actions.announce("washing-machine", source="page", **kw)  # noqa: E731
    first, new = say(program="cotton", ready_by="18:00")
    assert new and first["announced"] == "new"
    again, new = say(program="cotton", ready_by="18:00")
    assert (new, again["id"], again["announced"]) == (False, first["id"], "unchanged")
    house.asked = 0
    later, new = say(program="quick", ready_by="20:00")
    assert not new and later["id"] == first["id"] and later["announced"] == "changed"
    assert later["program"] == "quick" and later["ready_by"] == local(20).isoformat()
    assert house.asked == 1
    # a press on the button alone says nothing new
    same, _ = say()
    assert same["announced"] == "unchanged" and same["program"] == "quick"


@pytest.mark.parametrize("state", ["open", "set", "running"])
def test_nonsense_is_refused_whatever_there_is_already(tmp_path, state):
    house = House(tmp_path, [WASHER])
    house.announce("washing-machine", ready_by="18:00")
    if state == "set":
        house.report("set", "washing-machine", start="09:00")
    if state == "running":
        house.report("running", "washing-machine", source="page")
    client = web(house)
    address = "/api/v1/devices/washing-machine/announce"
    for bad in ({"ready_by": "25:00"}, {"program": "gone"}, {"not_before": "x"}):
        answer = client.post(address, json={"source": "page"} | bad)
        assert answer.status_code in (404, 422), (bad, answer.text)


def test_a_run_that_is_decided_is_left_alone_and_that_is_said(tmp_path):
    house = House(tmp_path, [WASHER])
    house.announce("washing-machine", ready_by="18:00")
    house.report("set", "washing-machine", start="09:00")
    need, new = house.actions.announce(
        "washing-machine", source="page", ready_by="20:00"
    )
    assert not new and need["announced"] == "unchanged"
    assert need["ready_by"] == local(18).isoformat()


# -- two people edit ---------------------------------------------------------------------------------


def test_the_second_editor_does_not_undo_the_first(tmp_path):
    client = web(House(tmp_path, []))
    address = "/api/v1/devices/towels"
    client.put(address, json={"type": "dryer", "name": "Dryer"})
    (seen,) = client.get("/api/v1/devices").json()
    mine = {"If-Match": seen["version"]}
    first = client.put(
        address, json=seen["definition"] | {"quiet": ["20:00-07:00"]}, headers=mine
    )
    assert first.status_code == 200 and first.json()["version"] != seen["version"]
    second = client.put(
        address, json=seen["definition"] | {"name": "Kids"}, headers=mine
    )
    assert second.status_code == 412 and "changed" in second.json()["detail"]
    (now,) = client.get("/api/v1/devices").json()
    assert now["definition"]["quiet"] == ["20:00-07:00"] and now["name"] == "Dryer"
    # as before without the header
    assert client.put(address, json={"type": "dryer"}).status_code == 200


# -- a washer with a dryer behind it -------------------------------------------------------------------


@pytest.mark.parametrize("hour, minute", [(15, 0), (16, 30), (17, 0), (21, 0)])
def test_both_fit_when_the_dryer_waits_for_the_washer(tmp_path, hour, minute):
    house = House(tmp_path, [WASHER, DRYER])
    house.at(hour, minute)
    house.announce("washing-machine", program="cotton")
    house.announce("dryer", after="washing-machine")
    house.cycle()
    washer, dryer = (house.view_of(n) for n in ("washing-machine", "dryer"))
    assert washer["start_at"] and dryer["start_at"], dryer["reason"]
    assert washer["ready_at"] < dryer["start_at"]


def test_the_dryers_deadline_is_that_of_the_hour_it_is_loaded(tmp_path):
    house = House(tmp_path, [WASHER, DRYER])
    house.at(16, 30)
    house.announce("washing-machine", program="cotton")  # 19:15 with moving it over
    house.announce("dryer", after="washing-machine")
    assert house.view_of("dryer")["ready_by"] == local(14, day=7).isoformat()
    house.report("cancel", "dryer")
    # said later, the same counts
    house.announce("dryer")
    assert house.view_of("dryer")["ready_by"] == local(22).isoformat()
    house.announce("dryer", after="washing-machine")
    assert house.view_of("dryer")["ready_by"] == local(14, day=7).isoformat()
    house.report("cancel", "dryer")
    house.announce("dryer", after="washing-machine", ready_by="22:00")
    assert house.view_of("dryer")["ready_by"] == local(22).isoformat()


# -- a car without a plan -------------------------------------------------------------------------------


def test_a_car_without_a_plan_is_a_problem_of_the_house(tmp_path, monkeypatch):
    evcc_says(monkeypatch, charge_point())
    house, request = evcc_house(tmp_path, now=SEVEN)
    client = web(house)
    house.cycle()
    assert client.get("/api/v1/status").json()["problem"] is None
    # the house has a plan; what evcc asks for cannot be planned
    controlled = {"devices": [{"name": "battery", "controllable": True}]}
    evcc_says(monkeypatch, charge_point(), battery=controlled)
    house.now += timedelta(minutes=2)
    answer = client.post("/optimize/charge-schedule", json=request)
    assert answer.status_code >= 400
    problem = client.get("/api/v1/status").json()["problem"]
    assert problem["code"] == "car" and "battery" in problem["details"]


# -- found when these fixes were reviewed --------------------------------------------------------------


def test_a_machine_that_becomes_a_dryer_gets_its_quiet_night(tmp_path):
    house = House(tmp_path, [])
    save = house.actions.save_device
    save("x", {"type": "washing-machine", "name": "Laundry"})
    saved, _ = save("x", {"type": "dryer"}, keep=True)
    assert saved["definition"]["quiet"] == ["22:00-06:00"] and saved["safety"]["kept"]
    assert saved["name"] == "Laundry"


def test_naming_the_program_flexd_has_chosen_keeps_it(tmp_path):
    house = House(tmp_path, [WASHER])
    say = lambda **kw: house.actions.announce("washing-machine", source="page", **kw)  # noqa: E731
    need, _ = say(program="any", ready_by="10:00")  # eco would take too long
    assert need["program"] == "cotton"
    need, _ = say(program="cotton")
    assert (need["program"], need["state"]) == ("cotton", "open")
    assert need["programs"] == []


def test_a_timer_that_was_called_off_is_cancelled(tmp_path):
    house = House(tmp_path, [DISHWASHER])
    house.announce("dishwasher", ready_by="20:00")
    house.report("set", "dishwasher", start="07:00")
    house.at(8)
    house.report("cancel", "dishwasher")
    need = house.view_of("dishwasher")
    assert (need["state"], need["phase"]) == ("cancelled", "cancelled")


@pytest.mark.parametrize("started", [True, False])
def test_what_is_not_known_can_be_settled_afterwards(tmp_path, started):
    house = House(tmp_path, [DISHWASHER])
    house.announce("dishwasher", ready_by="20:00")
    if started:
        house.report("running", "dishwasher", source="home")
    else:
        house.report("set", "dishwasher", start="07:00")
    house.now = SEVEN + 9 * HOUR
    house.report("cancel", "dishwasher")  # it never ran
    assert house.view_of("dishwasher")["state"] == "cancelled"


def test_not_before_stays_today_when_the_dryers_rule_changes(tmp_path):
    house = House(tmp_path, [WASHER, DRYER])
    house.at(16, 30)
    house.announce("washing-machine", program="cotton")
    house.announce("dryer", after="washing-machine", not_before="18:00")
    need = house.view_of("dryer")
    assert need["not_before"] == local(18).isoformat()
    assert need["ready_by"] == local(14, day=7).isoformat()


def test_an_answer_that_waits_is_about_what_this_client_said(tmp_path, monkeypatch):
    house = House(tmp_path, [WASHER])
    client = web(house)
    address = "/api/v1/devices/washing-machine/announce"
    client.post(address, json={"source": "a", "program": "eco"})

    async def meanwhile(*_, **__):
        house.actions.announce("washing-machine", source="b", program="quick")

    monkeypatch.setattr(house.actions, "wait_for_times", meanwhile)
    body = {"source": "a", "program": "cotton", "wait_s": 5}
    need = client.post(address, json=body).json()
    assert (need["program"], need["announced"]) == ("quick", "changed-since")


async def test_two_agents_edit_a_machine(tmp_path):
    house = House(tmp_path, [])
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        await ask("save_device", id="towels", type="dryer")
        (seen,) = (await ask("overview"))["devices"]
        house.actions.save_device("towels", {"quiet": ["20:00-07:00"]}, keep=True)
        said = await ask.refused(
            "save_device", id="towels", quiet=["22:00-06:00"], version=seen["version"]
        )
        assert "changed" in said


def test_the_problem_of_a_car_that_has_left_goes_away(tmp_path, monkeypatch):
    controlled = {"devices": [{"name": "battery", "controllable": True}]}
    evcc_says(monkeypatch, charge_point(), battery=controlled)
    house, request = evcc_house(tmp_path, now=SEVEN)
    client = web(house)
    house.cycle()
    client.post("/optimize/charge-schedule", json=request)
    assert client.get("/api/v1/status").json()["problem"]["code"] == "car"
    for _ in range(3):  # evcc asks no more
        house.now += timedelta(minutes=15)
        house.cycle()
    assert client.get("/api/v1/status").json()["problem"] is None


def test_an_empty_version_is_no_version(tmp_path):
    client = web(House(tmp_path, []))
    answer = client.put(
        "/api/v1/devices/x", json={"type": "dryer"}, headers={"If-Match": '""'}
    )
    assert answer.status_code == 412


def test_nonsense_about_a_chain_is_refused_too(tmp_path):
    house = House(tmp_path, [WASHER])
    house.announce("washing-machine", ready_by="18:00")
    house.report("set", "washing-machine", start="09:00")
    answer = web(house).post(
        "/api/v1/devices/washing-machine/announce",
        json={"source": "page", "transfer_min": -5},
    )
    assert answer.status_code == 422


def test_said_again_that_it_runs_after_its_time(tmp_path):
    """It takes longer than its program: whoever says so stands beside it."""
    house = House(tmp_path, [DISHWASHER])
    house.report("running", "dishwasher", source="home")
    house.now = SEVEN + 4 * HOUR + timedelta(minutes=5)
    assert house.view_of("dishwasher")["state"] == "probably-done"
    house.report("running", "dishwasher", source="home")
    need = house.view_of("dishwasher")
    assert (need["id"], need["state"]) == ("dishwasher-1", "running")
    house.now += timedelta(hours=1)
    assert house.view_of("dishwasher")["state"] == "probably-done"


# -- and when they were reviewed once more ---------------------------------------------------------


def test_the_dryer_is_linked_after_both_were_planned(tmp_path):
    house = House(tmp_path, [WASHER, DRYER])
    house.announce(
        "washing-machine", program="cotton", not_before="13:00", ready_by="20:00"
    )
    house.announce("dryer")
    house.cycle()
    assert house.start("dryer") < house.start("washing-machine")
    house.announce("dryer", after="washing-machine")
    assert house.view_of("dryer")["start_at"] is None
    assert web(house).get("/api/v1/devices").status_code == 200


def test_the_dryer_was_announced_first(tmp_path):
    house = House(tmp_path, [WASHER, DRYER])
    house.announce("dryer")
    house.announce("washing-machine", program="cotton")
    house.announce("dryer", after="washing-machine")
    house.cycle()
    washed = house.start("washing-machine") + timedelta(minutes=150 + 15)
    assert house.start("dryer") >= washed


def test_a_link_leaves_the_times_somebody_has_said(tmp_path):
    house = House(tmp_path, [WASHER, DRYER])
    house.at(16, 30)
    house.announce("washing-machine", program="quick")
    house.announce("dryer", ready_by="21:00", not_before="17:30")
    house.announce("dryer", after="washing-machine")
    need = house.view_of("dryer")
    assert need["ready_by"] == local(21).isoformat()
    assert need["not_before"] == local(17, 30).isoformat()


@pytest.mark.parametrize(
    "later",
    [{"program": "cupboard"}, {"transfer_min": 150}, {"after": "washing-machine"}],
)
def test_the_order_in_which_things_are_said_does_not_matter(tmp_path, later):
    house = House(tmp_path, [WASHER, DRYER])
    house.at(16, 30)
    house.announce("washing-machine", program="cotton")
    first = {"program": "quick"} if "program" in later else {"program": "cupboard"}
    if "after" not in later:
        first |= {"after": "washing-machine"}
    house.announce("dryer", **first)
    house.announce("dryer", **later)
    assert house.view_of("dryer")["ready_by"] == local(14, day=7).isoformat()
    house.cycle()
    assert house.start("dryer")


def test_a_washer_that_has_to_wait_itself(tmp_path):
    house = House(tmp_path, [WASHER | {"quiet": ["15:00-17:00"]}, DRYER])
    house.at(15)
    house.announce("washing-machine", program="cotton", ready_by="21:00")
    house.announce("dryer", after="washing-machine")
    assert house.view_of("dryer")["ready_by"] == local(14, day=7).isoformat()


def test_a_dryer_that_becomes_a_washing_machine_leaves_its_times(tmp_path):
    house = House(tmp_path, [])
    save = house.actions.save_device
    save("x", {"type": "dryer"})
    saved, _ = save("x", {"type": "washing-machine"}, keep=True)
    assert saved["definition"]["quiet"] == []
    assert "deadline_rules" not in saved["definition"]


@pytest.mark.parametrize(
    "mine, theirs",
    [
        ({"program": "any", "ready_by": "10:00"}, {"program": "cotton"}),
        ({"transfer_min": 15}, {"transfer_min": 45}),
    ],
)
def test_somebody_else_wants_it_differently(tmp_path, monkeypatch, mine, theirs):
    house = House(tmp_path, [WASHER])

    async def meanwhile(*_, **__):
        house.actions.announce("washing-machine", source="b", **theirs)

    monkeypatch.setattr(house.actions, "wait_for_times", meanwhile)
    body = {"source": "a", "wait_s": 5} | mine
    need = web(house).post("/api/v1/devices/washing-machine/announce", json=body)
    assert need.json()["announced"] == "changed-since"


async def test_an_agent_hears_that_somebody_else_wants_it_differently(
    tmp_path, monkeypatch
):
    house = House(tmp_path, [WASHER])
    house.actions.announce("washing-machine", source="a", program="eco")

    async def meanwhile(*_, **__):
        house.actions.announce("washing-machine", source="b", program="quick")

    monkeypatch.setattr(house.actions, "wait_for_times", meanwhile)
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        said = await ask("announce", device="washing-machine", program="cotton")
    assert said["program"] == "quick" and "Somebody else" in said["note"]
