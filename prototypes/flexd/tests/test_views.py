"""Three views of the page and what each of them may do, taking a press back, and the names
that people read."""

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from flexd import journal
from flexd.access import MAY, may
from flexd.errors import Conflict
from flexd.emhass_driver import PlanRejected
from flexd.transports.mcp_server import PRESS
from tests.house import ECO, SEVEN, House, device, served
from tests.test_meter_defects import feed
from tests.test_metering import play
from tests.test_page import TOKEN, browser, card, unfold, client, visit  # noqa: F401

WASHER = {"type": "washing-machine", "id": "washer"}
DRYER = {"type": "dryer", "id": "dryer"}


def key_of(house, view, name="") -> dict:
    token = house.cfg.api_token and house.cfg.api_token.get_secret_value()
    return house.actions.make_link(view, name, token=token)


def with_key(house, view) -> TestClient:
    web = client(house)
    web.headers["Authorization"] = f"Bearer {key_of(house, view)['key']}"
    return web


# -- rights --------------------------------------------------------------------------------


def routes(house) -> set[tuple[str, str]]:
    """Every (method, path) flexd answers, with "x" for what varies."""
    paths = client(house).get("/openapi.json").json()["paths"]
    return {
        (method.upper(), re.sub(r"\{\w+\}", "x", path))
        for path, methods in paths.items()
        for method in methods
    }


def test_what_each_view_may_do(tmp_path):
    """Written out, so that a new route is for the house until somebody decides otherwise."""
    every = routes(House(tmp_path, []))
    assert len(every) > 50
    wall = {
        ("GET", "/api/v1/access"),
        ("GET", "/api/v1/wall"),
        ("POST", "/api/v1/check-token"),
    }
    reports = "set running first loaded taken-out remind done cancel".split()
    family = wall | {
        ("GET", "/api/v1/devices"),
        ("GET", "/api/v1/exceptions"),
        ("PUT", "/api/v1/exceptions/x"),
        ("DELETE", "/api/v1/exceptions/x"),
        ("POST", "/api/v1/devices/x/announce"),
        ("PUT", "/api/v1/devices/x/learned/x"),
        ("POST", "/api/v1/undo/x"),
        *(("POST", f"/api/v1/needs/x/{what}") for what in reports),
    }
    assert {r for r in every if may("wall", *r)} == wall
    assert {r for r in every if may("family", *r)} == family
    assert {r for r in every if may("house", *r)} == every - {("POST", "/api/v1/links")}
    assert set(MAY) == {"wall", "family"}


@pytest.mark.parametrize("token", [None, TOKEN])
def test_the_server_keeps_the_rights(tmp_path, token):
    house = House(tmp_path, [device("washer", ECO)], api_token=token)
    house.announce("washer")
    wall, family = with_key(house, "wall"), with_key(house, "family")
    assert wall.get("/").status_code == wall.get("/page/page.js").status_code == 200
    assert wall.get("/api/v1/access").json()["view"] == "wall"
    for path in ("devices", "needs", "status", "timeline", "exceptions", "links"):
        assert wall.get(f"/api/v1/{path}").status_code == 403, path
    for path in ("needs/washer/cancel", "needs/washer/done", "needs/washer/running"):
        assert wall.post(f"/api/v1/{path}", json={}).status_code == 403, path
    for path in ("/simple/devices/washer/cancel", "/mcp", "/optimize/charge-schedule"):
        assert family.post(path, json={}).status_code == 403, path
        assert wall.post(path, json={}).status_code == 403, path
    assert wall.get("/api/v1/wall/").status_code == 403
    assert wall.get("/api/v1/wall/../devices").status_code == 403
    assert wall.get("/api/v1/wall%2f..%2fdevices").status_code == 403
    assert family.get("/api/v1/devices").is_success
    assert family.get("/api/v1/timeline").status_code == 403
    assert family.put("/api/v1/devices/new", json={}).status_code == 403
    assert family.post("/api/v1/links", json={"view": "house"}).status_code == 403
    assert house.view_of("washer")["state"] == "open"
    assert family.post("/api/v1/needs/washer/cancel").is_success
    everything = with_key(house, "house")
    assert everything.get("/api/v1/access").json()["view"] == "house"
    assert everything.get("/api/v1/links").is_success
    # what is made with a link would outlive it
    assert everything.post("/api/v1/links", json={"view": "wall"}).status_code == 403


def test_a_link_that_was_taken_back_opens_nothing(tmp_path):
    house = House(tmp_path, [])  # without a token everybody may do everything
    link = key_of(house, "wall", "kitchen")
    web = client(house)
    web.headers["Authorization"] = f"Bearer {link['key']}"
    assert web.get("/api/v1/wall").is_success
    house.restart()
    web = client(house)
    web.headers["Authorization"] = f"Bearer {link['key']}"
    assert web.get("/api/v1/wall").is_success
    (listed,) = client(house).get("/api/v1/links").json()
    assert (listed["view"], listed["name"]) == ("wall", "kitchen")
    assert link["key"] not in (tmp_path / "links.json").read_text("utf-8")
    assert "key" not in listed and "known_by" not in listed
    assert client(house).delete(f"/api/v1/links/{listed['id']}").status_code == 204
    for path in ("wall", "access", "devices", "status"):
        assert web.get(f"/api/v1/{path}").status_code == 401, path
    assert client(house).get("/api/v1/status").is_success


def test_other_tokens_are_as_before(tmp_path):
    """Without a token flexd has never looked at what a client sends as one."""
    web = client(House(tmp_path, []))
    web.headers["Authorization"] = "Bearer something"
    assert web.get("/api/v1/status").is_success
    assert web.get("/api/v1/access").json()["view"] == "house"
    basic = with_key(house := House(tmp_path / "b", [], api_token=TOKEN), "wall")
    basic.headers.pop("Authorization")
    key = key_of(house, "wall")["key"]
    assert basic.get("/api/v1/wall", auth=("anybody", key)).is_success
    assert basic.get("/api/v1/devices", auth=("anybody", key)).status_code == 403


@pytest.mark.parametrize("content", ["{", "[{}]", '[{"view": "all"}]', "{}"])
def test_a_damaged_file_opens_nothing(tmp_path, content):
    key = key_of(House(tmp_path, []), "house")["key"]
    (tmp_path / "links.json").write_text(content, "utf-8")
    web = client(House(tmp_path, []))
    web.headers["Authorization"] = f"Bearer {key}"
    assert web.get("/api/v1/status").status_code == 401


# -- the wall ------------------------------------------------------------------------------


def washed(path, dishes=False):
    """A washing machine whose load is done, and the dryer that takes it over."""
    more = [{"type": "dishwasher"}] if dishes else []
    house = House(path, [WASHER, DRYER, *more], now=SEVEN)
    house.actions.announce("washer", source="page", then="dryer", load="sports kit")
    house.actions.running("washer", source="page")
    house.now += timedelta(hours=3)
    house.actions.done("washer")
    return house


def test_the_wall_says_what_to_do_now_and_nothing_about_later(tmp_path):
    house = washed(tmp_path)
    wall = with_key(house, "wall")
    said = wall.get("/api/v1/wall").json()
    (task,) = said["tasks"]
    assert (task["kind"], task["load"]) == ("empty", "sports kit")
    assert task["then"]["id"] == "dryer" and said["running"] == []
    house.actions.set_exception("away", until="2026-07-16")
    assert wall.get("/api/v1/wall").json() == {"tasks": [], "running": []} | {
        "now": said["now"]
    }
    house.actions.set_exception("away")
    house.actions.taken_out("washer")
    house.actions.running("dryer", source="page")
    said = wall.get("/api/v1/wall").json()
    assert said["tasks"] == [] and said["running"][0]["id"] == "dryer"


def test_the_wall_knows_what_somebody_has_to_start(tmp_path):
    house = House(tmp_path, [{"type": "dishwasher", "delay": "none"}])
    house.actions.announce("dishwasher", source="page")
    house.actions.set_start("dishwasher", "09:00")
    assert house.actions.at_a_glance()["tasks"] == []
    house.now = SEVEN + timedelta(hours=2, minutes=1)
    (task,) = house.actions.at_a_glance()["tasks"]
    assert (task["kind"], task["program"]) == ("start", "eco")


# -- taking a press back -------------------------------------------------------------------


def as_it_is(house) -> list:
    needs = house.registry.program_needs(house.now)
    keep = "state", "chosen_start", "actual_start", "ended_at", "taken_out"
    keep += "reported_done", "remind_at", "urgent", "turn", "program", "ready_by"
    return [(n.id, *(getattr(n, k) for k in keep)) for n in needs]


def pressed(house, action, *args, **details):
    with journal.pressing("mine"):
        return getattr(house.actions, action)(*args, **details)


SOURCE = {"source": "page"}


@pytest.mark.parametrize(
    "before, press",
    [
        ([], ("announce", "washer", SOURCE)),
        ([], ("running", "washer", SOURCE)),
        (["announce"], ("announce", "washer", SOURCE | {"program": "quick"})),
        (["announce"], ("announce", "washer", SOURCE | {"another": True})),
        (["announce"], ("set_start", "washer", {"start": "now"})),
        (["announce"], ("cancel", "washer", {})),
        (["announce"], ("go_first", "washer", {})),
        (["announce"], ("running", "washer", SOURCE)),
        (["announce", "running"], ("done", "washer", {})),
        (["announce", "running"], ("cancel", "washer", {})),
        (["announce", "running", "done"], ("taken_out", "washer", {})),
        (["announce", "running", "done"], ("remind", "washer", {})),
        (["announce", "running", "done"], ("announce", "washer", SOURCE)),
    ],
)
def test_every_press_can_be_taken_back(tmp_path, before, press):
    house = House(tmp_path, [WASHER])
    for action in before:
        getattr(house.actions, action)("washer", **({} if action == "done" else SOURCE))
        house.now += timedelta(minutes=1)
    was = as_it_is(house)
    action, target, details = press
    pressed(house, action, target, **details)
    assert as_it_is(house) != was
    house.cycle()  # flexd goes on planning meanwhile
    house.now += timedelta(seconds=50)
    house.actions.undo("mine")
    assert as_it_is(house) == was
    house.restart()
    assert as_it_is(house) == was


def test_taking_back_what_flexd_went_on_with(tmp_path):
    """The time is taken some seconds after the press."""
    house = House(tmp_path, [WASHER, DRYER])
    pressed(house, "announce", "washer", source="page", take=True, then="dryer")
    house.cycle()
    assert house.view_of("washer")["state"] == "set"
    house.actions.undo("mine")
    assert as_it_is(house) == []


def test_a_queue_is_as_it_was(tmp_path):
    house = House(tmp_path, [WASHER])
    house.actions.announce("washer", source="page", load="one")
    house.actions.announce("washer", source="page", load="two", another=True)
    pressed(house, "cancel", "washer")
    states = {n.load: n.state for n in house.registry.program_needs(house.now)}
    assert states == {"one": "cancelled", "two": "open"}
    house.actions.undo("mine")
    states = {n.load: n.state for n in house.registry.program_needs(house.now)}
    assert states == {"one": "open", "two": "queued"}


@pytest.mark.parametrize("since", ["done", "cancel", "announce"])
def test_what_somebody_else_has_done_since_stays(tmp_path, since):
    house = House(tmp_path, [WASHER])
    house.actions.announce("washer", source="page")
    pressed(house, "cancel" if since == "announce" else "running", "washer", **({} if since == "announce" else SOURCE))  # fmt: skip
    getattr(house.actions, since)("washer", **(SOURCE if since == "announce" else {}))
    was = as_it_is(house)
    with pytest.raises(Conflict):
        house.actions.undo("mine")
    assert as_it_is(house) == was


def test_a_changed_wish_of_somebody_else_stays(tmp_path):
    house = House(tmp_path, [WASHER])
    pressed(house, "announce", "washer", source="page", ready_by="18:00")
    house.actions.announce("washer", source="page", program="quick", ready_by="14:00")
    was = as_it_is(house)
    with pytest.raises(Conflict):
        house.actions.undo("mine")
    assert as_it_is(house) == was


@pytest.mark.parametrize("door", ["actions", "simple", "flexd takes it"])
def test_whatever_somebody_says_settles_what_was_before(tmp_path, door):
    """Through every door, and also when flexd has gone on with it."""
    house = House(tmp_path, [WASHER])
    pressed(house, "announce", "washer", source="page", ready_by="18:00")
    other = {"program": "quick", "ready_by": "14:00"}
    if door == "simple":
        path = (
            "/simple/devices/washer/announce?source=loxone&ready_by=14:00&program=quick"
        )
        assert client(house).post(path).is_success
    else:
        house.actions.announce("washer", source="page", **other, take=True)
        house.cycle()
        assert house.view_of("washer")["state"] == "set"
    with pytest.raises(Conflict):
        house.actions.undo("mine")
    assert house.view_of("washer")["program"] == "quick"


def test_another_program_for_what_runs_stays(tmp_path):
    house = House(tmp_path, [WASHER])
    pressed(house, "running", "washer", source="page", program="eco")
    house.now += timedelta(seconds=20)
    house.actions.running("washer", source="page", program="quick")
    with pytest.raises(Conflict):
        house.actions.undo("mine")
    assert house.view_of("washer")["program"] == "quick"


def test_the_drum_is_full_again(tmp_path):
    """The next load has got its time, and that said that the machine was emptied."""
    house = House(tmp_path, [WASHER])
    house.actions.running("washer", source="page")
    house.now += timedelta(hours=3)
    house.actions.done("washer")
    assert "washer" in house.devices.full(house.now)
    pressed(house, "announce", "washer", source="page", take=True)
    house.cycle()
    assert house.view_of("washer")["state"] == "set"
    house.actions.undo("mine")
    assert "washer" in house.devices.full(house.now)


def test_the_end_a_meter_has_seen_since_stays(tmp_path):
    house = House(tmp_path, [WASHER])
    house.actions.running("washer", source="page")
    house.now += timedelta(hours=5)  # its time is up, and nobody has said so
    need = house.view_of("washer")
    assert need["state"] == "probably-done"
    pressed(house, "remind", "washer")
    house.devices._end_run(need["id"], house.now, house.now)
    with pytest.raises(Conflict):
        house.actions.undo("mine")
    assert house.view_of("washer")["state"] == "done"


def test_two_at_the_same_moment(tmp_path):
    """The first one has written its need and not yet its press when the second one comes."""
    house = House(tmp_path, [WASHER])
    keep, second = house.actions._keep_press, []

    def slowly(name, noted):
        if name == "mine":
            later = {"source": "page", "ready_by": "20:00"}
            say = threading.Thread(target=house.actions.announce, args=["washer"], kwargs=later)  # fmt: skip
            say.start()
            say.join(0.3)  # it has to wait
            second.append(say)
        keep(name, noted)

    house.actions._keep_press = slowly
    pressed(house, "announce", "washer", source="page", ready_by="18:00")
    second[0].join(5)
    with pytest.raises(Conflict):
        house.actions.undo("mine")
    assert house.view_of("washer")["ready_by"].startswith("2026-07-06T20:00")


def test_an_undo_is_about_one_machine(tmp_path):
    house = House(tmp_path, [WASHER, device("lamp", ECO)], now=SEVEN)
    until = "2026-07-06T09:00:00+02:00"
    house.actions.announce("lamp", source="page", ready_by=until)
    house.now = SEVEN + timedelta(seconds=30)
    pressed(house, "announce", "washer", source="page")
    house.actions.undo("mine")
    assert house.view_of("lamp")["ready_by"] == until


def test_the_time_of_another_machine_is_not_part_of_a_press(tmp_path):
    """Both follow flexd, and the press for one takes the time of the other as well."""
    house = House(tmp_path, [WASHER, {"type": "dishwasher"}])
    house.actions.announce("dishwasher", source="page", ready_by="20:00")
    house.actions.announce("washer", source="page")
    house.cycle()
    follows = {"followed_at": house.now}
    need = house.view_of("dishwasher")["id"]
    house.registry.update_program_need(need, house.now, **follows)
    pressed(house, "loaded", "washer", source="page")
    taken = house.view_of("dishwasher")
    assert taken["state"] == "set" and house.view_of("washer")["state"] == "set"
    house.actions.undo("mine")
    assert house.view_of("washer")["state"] == "open"
    assert house.view_of("dishwasher")["chosen_start"] == taken["chosen_start"]


def test_a_cycle_that_a_press_starts_is_not_part_of_it(tmp_path):
    """As over REST: the plan is made in the loop, after a press that is long over."""
    house = House(tmp_path, [WASHER, {"type": "dishwasher"}])
    house.actions.announce("dishwasher", source="page", take=True, ready_by="20:00")
    with served(house) as address:
        path = f"{address}/api/v1/devices/washer/announce"
        mine = {"Flexd-Press": "mine"}
        assert httpx.post(path, json=SOURCE, headers=mine).status_code == 201
        for _ in range(200):
            if house.view_of("dishwasher")["state"] == "set":
                break
            time.sleep(0.05)
        assert httpx.post(f"{address}/api/v1/undo/mine").status_code == 204
        assert house.view_of("dishwasher")["state"] == "set"
        assert house.view_of("washer") is None


@pytest.mark.parametrize("press", ["taken_out", "announce"])
def test_what_the_meter_knows_stays(tmp_path, press):
    """The machine rests since six minutes; that it is over was no press."""
    house = House(tmp_path, [WASHER])
    feed(house, (40, 1), machine="washer")
    house.actions.announce("washer", source="page", program="eco")
    feed(house, (60, 700), (8, 1), machine="washer")
    first = house.view_of("washer")["id"]
    assert house.view_of("washer")["state"] == "running"
    pressed(house, press, "washer", **(SOURCE if press == "announce" else {}))
    house.actions.undo("mine")
    (need,) = [n for n in house.registry.program_needs(house.now) if n.id == first]
    assert (need.state, need.taken_out) == ("done", False)
    assert "washer" in house.devices.full(house.now)


def test_what_comes_back_keeps_to_an_exception_since(tmp_path):
    house = House(tmp_path, [WASHER])
    house.actions.announce("washer", source="page")
    pressed(house, "cancel", "washer")
    house.actions.set_exception("away", until="2026-07-10T16:00:00+02:00")
    house.actions.undo("mine")
    house.cycle()
    need = house.view_of("washer")
    assert need["state"] == "open"
    assert need["start_at"] is None or need["start_at"] >= "2026-07-10T16:00"


def test_nothing_comes_back_for_a_machine_that_is_gone(tmp_path):
    house = House(tmp_path, [])
    house.actions.save_device("washer", {"type": "washing-machine"})
    house.actions.announce("washer", source="page")
    pressed(house, "cancel", "washer")
    house.actions.remove_device("washer")
    with pytest.raises(Conflict):
        house.actions.undo("mine")
    assert not [n for n in house.registry.program_needs(house.now) if n.is_live]


def test_the_change_of_an_agent_is_not_the_familys(tmp_path):
    house = House(tmp_path, [WASHER])
    with journal.pressing(PRESS):
        house.actions.announce("washer", source="agent")
    family = with_key(house, "family")
    assert family.post(f"/api/v1/undo/{PRESS}").status_code == 422
    assert house.view_of("washer")["state"] == "open"


def test_two_headers_are_not_none(tmp_path):
    house = House(tmp_path, [WASHER])
    key = key_of(house, "wall")["key"]
    two = [("Authorization", f"Bearer {key}"), ("Authorization", "Bearer x")]
    assert client(house).get("/api/v1/devices", headers=two).status_code == 401


def test_only_for_a_minute_and_only_once(tmp_path):
    house = House(tmp_path, [WASHER])
    pressed(house, "announce", "washer", source="page")
    house.now += timedelta(minutes=2)
    with pytest.raises(Conflict, match="a minute has passed"):
        house.actions.undo("mine")
    pressed(house, "cancel", "washer")
    house.actions.undo("mine")
    with pytest.raises(Conflict):
        house.actions.undo("mine")
    assert house.view_of("washer")["state"] == "open"


def test_an_exception_can_be_taken_back(tmp_path):
    house = House(tmp_path, [WASHER])
    house.actions.set_exception("quiet", until="09:00")
    house.actions.announce("washer", source="page")
    was = house.actions.exceptions(), as_it_is(house)
    pressed(house, "set_exception", "quiet", until="13:00")
    assert house.actions.exceptions() != was[0]
    house.actions.undo("mine")
    assert (house.actions.exceptions(), as_it_is(house)) == was
    pressed(house, "set_exception", "quiet")
    house.actions.set_exception("quiet", until="10:00")
    with pytest.raises(Conflict):
        house.actions.undo("mine")


def test_undo_over_rest(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    family = with_key(house, "family")
    mine = {"Flexd-Press": "page-1"}
    body = {"source": "page"}
    path = "/api/v1/devices/washer/announce"
    assert family.post(path, json=body, headers=mine).status_code == 201
    assert family.post("/api/v1/undo/page-2").status_code == 409
    assert family.post("/api/v1/undo/page-1").status_code == 204
    assert house.view_of("washer") is None
    bad = {"Flexd-Press": "not a name"}
    assert family.post(path, json=body, headers=bad).status_code == 422


# -- which program was it ------------------------------------------------------------------

ECO_SHORT = [
    {"id": "eco", "energy_wh": 1100, "duration_min": 210},
    {"id": "kurz", "energy_wh": 900, "duration_min": 90},
]
SHORT = [(10, 60), (20, 2000), (40, 130), (10, 40), (10, 700)]


def planned(house) -> None:
    """A cycle, in a thread of its own: Playwright has a loop in this one."""
    with ThreadPoolExecutor() as pool:
        pool.submit(house.cycle).result()


def seen_twice(path, **more):
    house = House(path, [WASHER | {"programs": ECO_SHORT} | more])
    for hours in (20, 10):
        begin = SEVEN - timedelta(hours=hours)
        play(house, "washer", [*SHORT, (25, 1)], begin)
    house.now = SEVEN
    return house


def test_one_program_that_fits_is_asked_about(tmp_path):
    house = seen_twice(tmp_path)
    (washer,) = house.actions.list_devices()
    (seen,) = washer["learned"]
    assert seen["runs"] == 2
    assert washer["asks"] == {"learned": seen["id"], "program": "kurz"}
    pressed(house, "name_learned", "washer", seen["id"], "kurz")
    (washer,) = house.actions.list_devices()
    assert washer["asks"] is None and washer["programs"] == ["eco", "kurz"]
    house.actions.undo("mine")
    (washer,) = house.actions.list_devices()
    assert washer["asks"]["program"] == "kurz"


def test_no_means_a_program_of_its_own(tmp_path):
    house = seen_twice(tmp_path)
    (washer,) = house.actions.list_devices()
    seen = washer["asks"]["learned"]
    house.actions.name_learned("washer", seen, seen)
    house.restart()
    (washer,) = house.actions.list_devices()
    assert washer["asks"] is None
    assert seen in washer["programs"] and seen not in washer["any_programs"]
    assert washer["learned"][0]["needs_name"]  # it can still get a name


def test_two_that_fit_are_not_asked_about(tmp_path):
    again = {"id": "mix", "energy_wh": 850, "duration_min": 95}
    house = seen_twice(tmp_path, programs=[*ECO_SHORT, again])
    assert house.actions.list_devices()[0]["asks"] is None


# -- in a browser --------------------------------------------------------------------------


@pytest.mark.parametrize("answer, name", [("yes", "kurz"), ("no", None)])
def test_the_page_asks_once(browser, tmp_path, answer, name):  # noqa: F811
    house = seen_twice(tmp_path)
    now = SEVEN + timedelta(minutes=35)
    play(house, "washer", SHORT, SEVEN, until=now)
    house.now = now
    with visit(browser, house, language="de") as page:
        washer = card(page, "Waschmaschine")
        washer.get_by_text("Gehört dieser gemessene Lauf zu „kurz“?").wait_for()
        # what it can still be is the long one, and not a second name of the same
        assert "(kurz)" not in washer.inner_text()
        assert washer.get_by_text("Nach dem Stromzähler ist es").count() == 0
        assert not re.search(r"\d+min-\d+wh", page.locator("main").inner_text())
        page.locator(f"#washer-{answer}").click()
        page.get_by_text("Gespeichert.").wait_for()
        washer.get_by_text("Gehört dieser").wait_for(state="detached")
        (learned,) = house.actions.list_devices()[0]["learned"]
        assert learned["id"] == name if name else learned["id"] != "kurz"


@pytest.mark.parametrize(
    "language, dishwasher, twins, car",
    [
        ("en", "Dishwasher", "Dryer (dryer-2)", "Car"),
        ("de", "Geschirrspüler", "Trockner (dryer-2)", "Auto"),
    ],
)
def test_a_machine_without_a_name_is_what_it_is(
    browser,  # noqa: F811
    tmp_path,
    language,
    dishwasher,
    twins,
    car,
):
    two = [DRYER, DRYER | {"id": "dryer-2"}]
    named = {"type": "washing-machine", "id": "w", "name": "Bosch"}
    house = House(tmp_path, [{"type": "dishwasher"}, *two, named])
    house.actions.plan_car("car", energy_wh=8000, max_w=4000, ready_by="16:00")
    house.announce("dishwasher")
    planned(house)
    with visit(browser, house, language=language) as page:
        page.get_by_role("heading").first.wait_for()
        heads = page.get_by_role("heading").all_inner_texts()
        assert {dishwasher, twins, "Bosch"} <= set(heads)
        for view in ("machines", "house"):
            page.evaluate(f"location.hash = '{view}'")
            page.get_by_text(dishwasher).first.wait_for()
        card(page, car).wait_for()


def test_the_wall_view(browser, tmp_path):  # noqa: F811
    house = washed(tmp_path, dishes=True)
    house.actions.running("dishwasher", source="page")
    was = as_it_is(house)
    key = key_of(house, "wall")["key"]
    with visit(browser, house, language="de", at=f"#key={key}") as page:
        calls = []
        page.on("request", lambda r: calls.append((r.method, r.url)))
        page.get_by_role("heading", name="Waschmaschine").wait_for()
        page.get_by_text("sports kit: fertig seit 10:00 Uhr").wait_for()
        page.get_by_text(re.compile("Geschirrspüler: Fertig etwa")).wait_for()
        assert page.locator("nav a").count() == 0
        controls = page.locator("button, a, input, select, summary")
        assert controls.count() == 1  # the language
        for i in range(controls.count()):
            controls.nth(i).click()
        page.get_by_text("sports kit is done since 10:00").wait_for()
        assert {method for method, _ in calls} <= {"GET"}
        assert as_it_is(house) == was
        # leaving out the view, or asking for another, changes nothing
        page.evaluate("location.hash += '&view=machines'")
        page.get_by_text("sports kit is done since 10:00").wait_for()
        assert page.locator("body.wall").count() == 1
        size = page.locator(".due p").first.evaluate(
            "e => parseFloat(getComputedStyle(e).fontSize)"
        )
        assert size >= 22


@pytest.mark.parametrize("view", ["wall", "house"])
def test_an_old_task_does_not_stay_on_the_wall(browser, tmp_path, view):  # noqa: F811
    house = House(tmp_path, [{"type": "dishwasher", "delay": "none"}])
    house.actions.announce("dishwasher", source="page")
    house.actions.set_start("dishwasher", "now")
    place = f"#key={key_of(house, view)['key']}&view=wall"
    with visit(browser, house, at=place) as page:
        page.get_by_text("Please start it now").wait_for()
        page.route("**/api/**", lambda route: route.abort())
        look = "import('./page/page.js').then((m) => m.load())"
        page.evaluate(look)
        page.get_by_text("flexd is not there right now").wait_for()
        assert page.get_by_text("Please start it now").count() == 0
        page.unroute("**/api/**")
        page.evaluate(look)
        page.get_by_text("Please start it now").wait_for()


def test_nothing_to_do(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER])
    key = key_of(house, "wall")["key"]
    with visit(browser, house, width=320, language="de", at=f"#key={key}") as page:
        page.get_by_text("Gerade ist nichts zu tun.").wait_for()
        assert page.evaluate("document.documentElement.scrollWidth") <= 320


def test_a_revoked_link_on_the_screen(browser, tmp_path):  # noqa: F811
    house = washed(tmp_path)
    link = key_of(house, "family")
    with visit(browser, house, at=f"#key={link['key']}") as page:
        card(page, "Washing machine").wait_for()
        house.actions.links.revoke(link["id"])
        page.evaluate("import('./page/page.js').then((m) => m.load())")
        page.get_by_text("This link does not work any more").wait_for()
        assert page.get_by_text("sports kit").count() == 0
        page.reload()
        page.get_by_text("This link does not work any more").wait_for()


def test_a_link_is_gone_after_the_logout(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER], api_token=TOKEN)
    with visit(browser, house, at="#health") as page:
        page.get_by_role("button", name="Make a link").click()
        page.get_by_label("Token").fill(TOKEN)
        page.get_by_role("button", name="Log in").click()
        page.get_by_label("Open this address there").wait_for()
        page.locator("#log-out").click()
        page.locator("#log-out").wait_for(state="detached")
        page.get_by_role("button", name="Make a link").wait_for()
        assert page.get_by_label("Open this address there").count() == 0


def test_logged_in_with_the_key_of_the_family(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER], api_token=TOKEN)
    key = key_of(house, "family")["key"]
    with visit(browser, house, at="#health") as page:
        page.get_by_role("button", name="Plan now").click()
        page.get_by_label("Token").fill(key)
        page.get_by_role("button", name="Log in").click()
        card(page, "Washing machine").wait_for()
        page.get_by_text("This view may not do that").wait_for()
        assert page.locator("nav a").count() == 0


def test_logged_out_in_another_tab(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER], api_token=TOKEN, api_token_for_reads=True)
    with visit(browser, house, at="#health") as page:
        page.get_by_label("Token").fill(TOKEN)
        page.get_by_role("button", name="Log in").click()
        page.get_by_role("button", name="Make a link").click()
        page.get_by_label("Open this address there").wait_for()
        page.evaluate("sessionStorage.clear()")
        page.evaluate("import('./page/page.js').then((m) => m.load())")
        page.get_by_label("Token").wait_for()
        assert page.get_by_role("button", name="Cancel").count() == 0
        page.get_by_label("Token").fill(TOKEN)
        page.get_by_role("button", name="Log in").click()
        page.get_by_role("button", name="Make a link").wait_for()
        assert page.get_by_label("Open this address there").count() == 0


def test_a_link_that_comes_after_the_logout(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER], api_token=TOKEN)
    with visit(browser, house, at="#health") as page:
        page.evaluate(f"sessionStorage.setItem('flexd-token', '{TOKEN}')")
        page.reload()
        waiting = []
        page.route("**/api/v1/links", lambda r: waiting.append(r) if r.request.method == "POST" else r.continue_())  # fmt: skip
        page.get_by_role("button", name="Make a link").click()
        page.wait_for_timeout(200)
        page.locator("#log-out").click()
        page.locator("#log-out").wait_for(state="detached")
        waiting[0].continue_()
        page.wait_for_timeout(500)
        page.evaluate("import('./page/page.js').then((m) => m.load({ redraw: true }))")
        page.get_by_role("button", name="Make a link").wait_for()
        assert len(house.actions.links.all()) == 1
        assert page.get_by_label("Open this address there").count() == 0


def test_undo_does_not_come_along_to_the_wall(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER])
    with visit(browser, house) as page:
        unfold(page)
        page.locator("#washer-loaded").click()
        page.locator("#undo").wait_for()
        page.evaluate("location.hash = 'wall'")
        page.get_by_text("Nothing to do right now").wait_for()
        assert page.locator("#undo").count() == 0


def test_a_washing_that_was_called_off_while_it_was_chosen(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER, DRYER])
    house.actions.announce("washer", source="page")
    with visit(browser, house) as page:
        unfold(page)
        page.locator("#dryer-after").select_option(house.view_of("washer")["id"])
        house.actions.cancel("washer")
        page.evaluate("document.activeElement.blur()")
        page.evaluate("import('./page/page.js').then((m) => m.load())")
        page.locator("#washer-loaded_take").wait_for()
        page.locator("#dryer-loaded").click()
        page.get_by_text("The other machine has changed").wait_for()
        assert house.view_of("dryer") is None


def test_links_are_made_and_taken_back_on_the_page(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER], api_token=TOKEN)
    with visit(browser, house, at="#health") as page:
        page.on("dialog", lambda dialog: dialog.accept())
        page.get_by_label("Where or for whom").fill("kitchen")
        page.get_by_role("button", name="Make a link").click()
        page.get_by_label("Token").fill(TOKEN)
        page.get_by_role("button", name="Log in").click()
        address = page.get_by_label("Open this address there").input_value()
        page.get_by_text("can still read everything").wait_for()
        (link,) = house.actions.links.all()
        assert (link["view"], link["name"]) == ("wall", "kitchen")
        tablet = page.context.browser.new_page(locale="en")
        tablet.goto(address)
        tablet.get_by_text("Nothing to do right now").wait_for()
        tablet.close()
        page.get_by_role("button", name="Take back").click()
        page.get_by_text("Removed.").wait_for()
        assert house.actions.links.all() == []


@pytest.mark.parametrize("width", [320, 1200])
def test_the_family_view(browser, tmp_path, width):  # noqa: F811
    house = House(tmp_path, [WASHER, DRYER], api_token=TOKEN, api_token_for_reads=True)
    house.scheduler.last_result = "down"
    key = key_of(house, "family")["key"]
    with visit(browser, house, language="de", width=width, at=f"#key={key}") as page:
        washer = card(page, "Waschmaschine")
        unfold(washer)
        washer.get_by_role("button", name="Beladen, Zeit wähle ich selbst").click()
        washer.get_by_text("Bester Start").wait_for()
        # neither prices nor settings
        assert page.locator("nav a").count() == 0
        for word in ("Warum dann", "Andere Zeiten", "kostet", "Preis", "EMHASS"):
            assert page.locator("main").get_by_text(word).count() == 0, word
        page.get_by_role("button", name="Rückgängig").click()
        page.get_by_text("In flexd zurückgenommen").wait_for()
        washer.get_by_text("nichts gemeldet").wait_for()
        assert house.view_of("washer") is None
        assert page.evaluate("document.documentElement.scrollWidth") <= width


def test_what_ends_a_run_stands_apart(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER, DRYER, {"type": "dishwasher"}])
    house.actions.running("washer", source="page")
    house.now += timedelta(minutes=5)
    house.actions.announce("washer", source="page", another=True)
    house.actions.announce("dryer", source="page")
    with visit(browser, house, width=390) as page:
        page.locator("#dryer-take_time").wait_for()
        boxes = {
            b.get_attribute("id"): b.bounding_box()
            for b in page.locator("main button").all()
            if b.is_visible()
        }
        assert all(box["height"] >= 48 for box in boxes.values())
        ends = {
            k: b
            for k, b in boxes.items()
            if k.endswith(("cancel_load", "wrong_report"))
        }
        assert len(ends) == 3
        for name, a in ends.items():
            for other, b in boxes.items():
                if other == name:
                    continue
                across = max(a["x"] - b["x"] - b["width"], b["x"] - a["x"] - a["width"])
                down = max(a["y"] - b["y"] - b["height"], b["y"] - a["y"] - a["height"])
                assert max(across, down) >= 16, (name, other)


def test_no_english_on_the_german_page(browser, tmp_path):  # noqa: F811
    """What only flexd or EMHASS can say is folded, and marked as English."""
    dinner = device("dishwasher", ECO, type="dishwasher")
    house = House(tmp_path, [dinner, WASHER], max_demands=1)
    house.solver.limit = 100  # no start is possible
    house.announce("dishwasher")
    planned(house)
    reason = house.view_of("dishwasher")["reason"]
    assert reason
    for view in ("family", "house"):
        house.restart()
        planned(house)
        key = key_of(house, view)["key"]
        with visit(browser, house, language="de", at=f"#key={key}") as page:
            page.get_by_text("Bevor du selbst startest").first.wait_for()
            assert not page.get_by_text(reason).first.is_visible()
            unfold(page)
            page.locator("#washer-loaded").click()
            page.get_by_text("Das geht im Moment nicht").wait_for()
            assert not page.get_by_text("max_demands").first.is_visible()
            for place in ("house", "machines", "health") if view == "house" else ():
                page.evaluate(f"location.hash = '#key={key}&view={place}'")
                page.locator(f"#to-{place}[aria-current]").wait_for()
                for said in page.locator("[lang=en]").all():
                    assert said.get_attribute("id") == "language" or not said.is_visible()  # fmt: skip


def test_yellow_means_somebody_has_to_do_something_now(browser, tmp_path):  # noqa: F811
    """By hand, at its time, and a load whose turn has come. A machine whose timer is set
    starts by itself."""
    by_hand = {"type": "dishwasher", "delay": "none"}
    house = House(tmp_path, [WASHER | {"delay": "clock"}, by_hand, DRYER])
    for name in ("washer", "dishwasher"):
        house.actions.announce(name, source="page")
        house.actions.set_start(name, "09:00")
    house.actions.running("dryer", source="page")
    house.now += timedelta(minutes=5)
    house.actions.announce("dryer", source="page", another=True)
    house.actions.done("dryer")
    house.actions.taken_out("dryer")
    house.now = SEVEN + timedelta(hours=2, minutes=2)
    with visit(browser, house) as page:
        page.locator("#dryer-is_in").wait_for()
        due = page.locator("section.due h2").all_inner_texts()
        assert sorted(due) == ["Dishwasher", "Dryer"]


@pytest.mark.parametrize("view", ["family", "wall"])
def test_a_long_name_stays_on_the_screen(browser, tmp_path, view):  # noqa: F811
    house = House(tmp_path, [{"type": "dishwasher", "name": "W" * 60, "delay": "none"}])
    house.actions.announce("dishwasher", source="page")
    house.actions.set_start("dishwasher", "09:00")
    house.now = SEVEN + timedelta(hours=2, minutes=2)
    key = key_of(house, view)["key"]
    with visit(browser, house, width=320, at=f"#key={key}") as page:
        page.locator("main h1, main h2").first.wait_for()
        assert page.evaluate("document.documentElement.scrollWidth") <= 320


def test_the_focus_on_undo_is_seen(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER])
    with visit(browser, house) as page:
        unfold(page)
        page.locator("#washer-it_runs").press("Enter")
        page.locator("#undo").focus()
        ring, ground = page.evaluate(
            """() => [getComputedStyle(document.getElementById("undo")).outlineColor,
                getComputedStyle(document.getElementById("message")).backgroundColor]"""
        )
        assert ring != ground


THREE = [{"type": "dishwasher"}, WASHER, DRYER]


def buttons(scope):
    return [b.inner_text() for b in scope.locator("button").all() if b.is_visible()]


def test_three_idle_machines_fit_on_a_phone(browser, tmp_path):  # noqa: F811
    """The usual load is one line and one press; the rest is behind *Something else*."""
    with visit(browser, House(tmp_path, THREE), width=390) as page:
        page.set_viewport_size({"width": 390, "height": 664})  # Safari's bars off
        washer = card(page, "Washing machine")
        washer.get_by_text("Program: eco · Ready by").wait_for()
        for name in ("Dishwasher", "Washing machine", "Dryer"):
            assert buttons(card(page, name)) == ["Loaded, use flexd's time"]
            box = card(page, name).bounding_box()
            assert box["y"] + box["height"] <= 664, name
        washer.locator("summary").click()
        washer.get_by_role("button", name="It runs already, I started it").click()
        washer.get_by_text("Runs since").wait_for()


def test_what_was_chosen_and_folded_away_does_not_count(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, THREE)
    with visit(browser, house) as page:
        washer = card(page, "Washing machine")
        washer.locator("summary").click()
        washer.get_by_label("Program").select_option("quick")
        # a look at another page draws the card anew, folded; what was chosen is still remembered
        page.get_by_role("link", name="House").click()
        page.get_by_role("link", name="Today").click()
        page.locator("#washer-loaded_take").click()
        page.locator("#washer-take_time").wait_for()
        assert house.view_of("washer")["program"] == "eco"


def test_a_machine_that_waits_shows_one_thing_to_do(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, THREE)
    house.announce("dishwasher")
    planned(house)
    with visit(browser, house, width=390) as page:
        dishes = card(page, "Dishwasher")
        dishes.locator("#dishwasher-take_time").wait_for()
        assert buttons(dishes) == ["I have set the timer", "Cancel this load"]
        dishes.locator("#dishwasher-other-open").click()
        assert "It runs already, I started it" in buttons(dishes)


def test_under_a_full_machine_taking_out_comes_first(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER | {"attended": "end"}])
    house.actions.running("washer", source="page")
    house.actions.done("washer")
    with visit(browser, house, width=390) as page:
        washer = card(page, "Washing machine")
        washer.locator("#washer-taken_out").wait_for()
        assert washer.locator("button.main").all_inner_texts() == ["Taken out"]


def test_the_keyboard_stays_at_the_card(browser, tmp_path):  # noqa: F811
    """The button that was pressed is gone afterwards."""
    with visit(browser, House(tmp_path, THREE)) as page:
        washer = card(page, "Washing machine")
        washer.locator("summary").press("Enter")
        washer.locator("#washer-it_runs").press("Enter")
        washer.get_by_text("Runs since").wait_for()
        page.wait_for_function("document.activeElement.id === 'washer-name'")


def test_a_refusing_emhass_says_at_once_what_to_do(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, THREE)
    error = PlanRejected("dry run is 'error' (no configuration)")
    house.solver.errors = house.driver.live_errors = [error] * 99
    with visit(browser, house, width=390, language="de") as page:
        page.locator("#dishwasher-loaded_take").click()
        # the reason and what to do, with nothing to open first
        page.get_by_text("(no configuration)").first.wait_for()
        page.get_by_text("docker compose logs flexd emhass").wait_for()
        # the card does not send anybody after the ready time: it is not the machine
        card(page, "Geschirrspüler").get_by_text(
            "Was nicht stimmt, steht oben."
        ).wait_for()


def test_a_message_that_goes_moves_nothing(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, THREE)
    with visit(browser, house, width=390) as page:
        button = page.locator("#washer-loaded_take")
        button.wait_for()
        before = button.bounding_box()
        page.evaluate("import('./page/page.js').then((m) => m.say('noted'))")
        page.locator("#message").get_by_text("noted").wait_for()
        assert button.bounding_box() == before
