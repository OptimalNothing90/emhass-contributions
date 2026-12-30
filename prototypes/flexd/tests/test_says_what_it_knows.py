"""The page says what flexd knows, and no more: one test for each finding of the audit of
2026-12-26 that was wrong or missing (B2)."""

import re
from datetime import datetime, timedelta
from functools import partial

import pytest
from fastapi.testclient import TestClient

from flexd.errors import Conflict
from flexd.words import TEXT
from tests.house import ECO, SEVEN, House, device
from tests.test_page import browser, card, unfold, visit  # noqa: F401 - a fixture
from tests.test_views import planned

WASHER = {"type": "washing-machine", "id": "washer"}
ONE = {"id": "one", "energy_wh": 1000, "duration_min": 60}
DRYER = {"type": "dryer", "id": "dryer"}


# 1: a run somebody has reported did run


def test_a_reported_run_whose_time_is_up_is_asked_about(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [device("m", ECO)])
    house.actions.running("m", source="page")
    house.now += timedelta(
        hours=3
    )  # it takes two, and longer than the grace of a report
    with visit(browser, house) as page:
        page.get_by_text("Is that so?").wait_for()
        assert page.get_by_role("button", name="never ran").count() == 0
        page.get_by_role("button", name="Still running").click()
        page.get_by_text("Runs since 07:00").wait_for()
    (run,) = house.registry.program_needs(house.now)  # the same one, not a new one
    assert run.state == "running" and run.end > house.now


def test_it_was_never_said_that_it_started(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [device("m", ECO)])
    house.announce("m")
    house.report("set", "m", start="08:00")
    house.now += timedelta(hours=9)
    with visit(browser, house) as page:
        page.get_by_text("The start was planned for 08:00. Did it run?").wait_for()
        assert page.get_by_role("button", name="Still running").count() == 0


def test_the_next_load_that_was_started_is_another_run(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [device("m", ECO)])
    house.actions.running("m", source="page")
    house.now += timedelta(hours=3)
    with visit(browser, house) as page:
        unfold(page)
        page.get_by_role("button", name="It runs already, I started it").click()
        page.get_by_text("Runs since 10:00").wait_for()
    first, second = house.registry.program_needs(house.now)
    assert (first.state, second.state) == ("done", "running")


def test_still_running_never_starts_another_load(tmp_path):
    house = House(tmp_path, [device("m", ECO)])
    first = house.actions.running("m", source="page")
    house.now += timedelta(hours=3)
    second, _ = house.actions.announce("m", source="page")
    with pytest.raises(Conflict, match="another load"):
        house.actions.running(first["id"], source="page")
    assert house.actions.need(second["id"])["state"] == "open"


def test_an_old_card_or_message_means_its_own_load(tmp_path):
    house = House(tmp_path, [device("m", ECO)])
    say = partial(house.actions.running, source="page", which="this")
    first = house.actions.running("m", source="page")
    house.now += timedelta(hours=2, minutes=5)
    house.actions.done("m")  # somebody else, a moment ago
    with pytest.raises(Conflict, match="is over"):
        say(first["id"])
    second, _ = house.actions.announce("m", source="page")
    house.actions.cancel(second["id"])
    third, _ = house.actions.announce("m", source="page")
    with pytest.raises(Conflict, match="another load"):
        say(second["id"])
    assert house.actions.need(third["id"])["state"] == "open"
    assert say(third["id"])["state"] == "running"


def test_the_next_load_leaves_one_that_nobody_has_confirmed(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [device("m", ECO)])
    house.announce("m")
    house.report("set", "m", start="08:00")
    house.now += timedelta(hours=4)
    with visit(browser, house) as page:
        unfold(page)
        page.get_by_role("button", name="It runs already, I started it").click()
        page.get_by_text("Runs since 11:00").wait_for()
    first, second = house.registry.program_needs(house.now)
    assert first.execution_unknown and first.chosen_start.hour == 6  # 08:00 there
    assert second.state == "running"


def test_a_run_of_more_than_a_day_is_refused_and_not_noted(tmp_path):
    house = House(tmp_path, [device("m", ECO)])
    run = house.actions.running("m", source="page")
    house.now += timedelta(hours=25)
    with pytest.raises(Conflict, match="more than a day"):
        house.actions.running(run["id"], source="page")


# 6: a missed load is in the way


def test_a_missed_load_can_be_removed_and_the_next_one_gets_its_turn(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [device("m", ECO)])
    house.actions.announce("m", source="page", ready_by="10:00")
    house.now += timedelta(hours=2)
    assert house.view_of("m")["state"] == "missed"
    with visit(browser, house) as page:
        page.get_by_text("Too late for default: to be ready by 10:00").wait_for()
        page.get_by_role("button", name="Cancel this load").click()
        page.get_by_text("Too late for").wait_for(state="detached")
    assert house.view_of("m")["state"] == "cancelled"


# 7: what goes on although somebody has said "quiet"


@pytest.mark.parametrize("language", ["en", "de"])
def test_quiet_does_not_claim_that_nothing_runs(language):
    for key in ("is_quiet", "is_away"):
        said = TEXT[language][key]
        assert re.search("go on|laufen weiter", said)
        assert not re.search("no machine runs|kein Gerät", said, re.I)


def test_away_through_the_last_day(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [device("m", ECO)])
    house.actions.set_exception("away", until="2026-07-10")
    with visit(browser, house) as page:
        page.get_by_text("Away through Fri").wait_for()  # and not "Sat, 00:00"


# 8: no time is no recommendation to start now


def test_the_wall_tells_no_time_from_start_now(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [device("m", ECO, delay="none"), device("n", ECO)])
    house.solver.status = "Infeasible"
    house.actions.announce("n", source="page", take=True)
    planned(house)
    house.now += timedelta(minutes=20)
    web = TestClient(house.flexd.web_app())
    (task,) = web.get("/api/v1/wall").json()["tasks"]
    assert task["kind"] == "no-time" and task["latest_start"]
    with visit(browser, house, at="#wall") as page:
        page.get_by_text("flexd has found no time for it").wait_for()
        assert page.get_by_text("Please start it now").count() == 0


# 4: start, timer and end belong together


def test_one_pair_of_times(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [device("m", ECO, delay="start-in")], now=SEVEN)
    house.now += timedelta(minutes=10)
    house.announce("m")
    planned(house)
    need = house.view_of("m")
    told = need["to_set"]
    assert told["start_at"] != need["start_at"], "the case of the audit"
    start, end = (told[k][11:16] for k in ("start_at", "ready_at"))
    with visit(browser, house) as page:
        page.get_by_text(f"Best start {start}").wait_for()
        page.get_by_text(re.compile(f"^Ready {end}")).wait_for()
        assert page.locator("#m-my_time").input_value() == start
        assert page.get_by_text(need["start_at"][11:16]).count() == 0


# 13 and 14: one end for a run, and none where nobody knows it


def ends(browser, house):  # noqa: F811
    found = {}
    with visit(browser, house, at="#today") as page:
        for view, where in (("today", ".card p.big"), ("wall", ".running li")):
            page.evaluate(f"location.hash = '{view}'")
            found[view] = page.locator(where).first.inner_text()
        page.evaluate("location.hash = 'house'")
        found["house"] = page.locator(".block").first.get_attribute("title")
    return found


def test_the_same_end_on_every_view(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [device("m", ECO)])
    house.actions.running("m", source="page")
    (run,) = house.registry.program_needs(house.now)
    # its meter still sees another program, an hour longer
    house.registry.update_program_need(run.id, house.now, maybe={"long": 180})
    said = ends(browser, house)
    for view in ("today", "wall"):
        assert "eady about 09:00, at the latest 10:00" in said[view]


def test_no_end_where_nobody_knows_one(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [{"id": "m", "watch_only": True, "programs": []}])
    house.actions.running("m", source="page")
    assert house.view_of("m")["ready_at"] is None
    said = ends(browser, house)
    assert all("end unknown" in text for text in said.values()), said


# 24: finished, and still in the drum


def test_finished_and_still_inside(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER])
    house.actions.running("washer", source="page")
    house.now += timedelta(hours=5)
    with visit(browser, house) as page:
        page.get_by_role("button", name="Finished, still inside").click()
        page.get_by_text("Washing is done since").wait_for()
        page.get_by_role("button", name="Taken out").wait_for()
    need = house.view_of("washer")
    assert need["state"] == "done"
    assert "washer" in house.devices.full(house.now)


def test_the_drum_is_full_and_the_next_one_waits(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER])
    house.actions.running("washer", source="page")
    house.now += timedelta(minutes=10)
    house.actions.announce("washer", source="page", another=True)
    house.now += timedelta(hours=5)
    first, second = house.registry.program_needs(house.now)
    assert (first.state, second.state) == ("done", "open")
    with visit(browser, house) as page:
        page.get_by_text("Is that so?").wait_for()
        page.get_by_role("button", name="Still running").wait_for()
        page.get_by_role("button", name="Finished, still inside").click()
        page.get_by_text("Washing is done since").wait_for()
    assert house.registry.program_needs(house.now)[0].reported_done


def test_one_that_is_only_watched_is_not_said_to_be_ready(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER | {"watch_only": True}])
    house.actions.save_device("m", {"watch_only": True, "programs": [ONE]})
    house.actions.running("m", source="page")
    house.now += timedelta(hours=2)
    with visit(browser, house) as page:
        card(page, "m").get_by_text("Ready about 08:00").wait_for()
        assert page.get_by_text("Was ready").count() == 0


# 15: which latest start it is


def test_whose_latest_start_it_is(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER, DRYER])
    house.actions.announce("washer", source="page", program="any", then="dryer")
    planned(house)
    need = house.view_of("washer")
    with visit(browser, house) as page:
        washer = card(page, "Washing machine")
        line = washer.get_by_text(f"Latest start with {need['program']}")
        assert "so that Dryer is ready in time, too" in line.first.inner_text()


def test_the_costs_of_the_latest_start_are_those_of_this_program(tmp_path):
    slow = {"id": "slow", "energy_wh": 1000, "duration_min": 240}
    fast = {"id": "fast", "energy_wh": 1000, "duration_min": 60}
    machine = {"id": "m", "programs": [slow, fast], "any_programs": ["slow", "fast"]}
    house = House(tmp_path, [machine])
    house.actions.announce("m", source="page", program="any", ready_by="18:00")
    planned(house)
    need, costs = house.view_of("m"), house.actions.explain("m")["costs"]
    latest = need["programs"][0]["latest_start"]
    assert latest.startswith("2026-07-06T14:00")  # fast could wait until 17:00
    assert costs["latest"]["cost"] == costs["by_start"][latest]


def test_the_promise_is_that_of_the_program_shown(tmp_path):
    short = {"id": "short", "energy_wh": 1000, "duration_min": 60}
    long = {"id": "long", "energy_wh": 900, "duration_min": 180}
    washer = {"id": "w", "programs": [long, short], "any_programs": ["long", "short"]}
    house = House(tmp_path, [washer, device("d", [1000] * 4)])
    house.announce("w", program="any", ready_by="12:00")
    house.announce(
        "d", ready_by="10:15", after="w"
    )  # done by 09:00: only the short one
    need = house.view_of("w")
    assert need["latest_for_next"] == (need["program"] == "short")


def test_the_question_names_the_planned_start(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [WASHER])
    house.announce("washer")
    house.report("set", "washer", start="08:00")
    house.now += timedelta(minutes=10)
    house.actions.announce("washer", source="page", another=True)
    house.now += timedelta(hours=6)
    with visit(browser, house) as page:
        page.get_by_text("The start was planned for 08:00. Did it run?").wait_for()


def test_no_promise_for_a_chain_that_cannot_be_in_time(tmp_path):
    machines = [device("w", [1000] * 4), device("d", [1000] * 4)]
    house = House(tmp_path, machines)
    house.announce("w", ready_by="12:00")
    house.announce("d", ready_by="09:00", after="w")
    assert not house.view_of("w")["latest_for_next"]
    in_time = House(tmp_path / "b", machines)
    in_time.announce("w", ready_by="12:00")
    in_time.announce("d", ready_by="14:00", after="w")
    assert in_time.view_of("w")["latest_for_next"]


def test_the_house_names_the_real_start(browser, tmp_path):  # noqa: F811
    house = House(tmp_path, [{"id": "m", "watch_only": True, "programs": []}])
    house.actions.running("m", source="page")
    house.now += timedelta(minutes=10)
    with visit(browser, house, at="#house") as page:
        assert "since 07:00" in page.locator(".block").first.get_attribute("title")


def test_the_delay_comes_with_the_start_it_gives(tmp_path):
    house = House(tmp_path, [device("m", ECO)], now=SEVEN + timedelta(minutes=10))
    house.announce("m")
    planned(house)
    said = house.actions.need("m", delay_step_min=60)
    start = datetime.fromisoformat(said["delayed_start_at"])
    assert start == house.now + timedelta(minutes=said["delay_min"])
    assert said["delayed_start_at"] != said["start_at"]


# 65: messages name the day


def test_a_time_of_tomorrow_has_its_day_in_every_file():
    from tests.client_words import CLIENTS, FILES

    for name in FILES:
        text = (CLIENTS / name).read_text("utf-8")
        if "latest_start" in text:
            assert "weekdays" in text, name


# money


def test_money_has_its_currency_when_flexd_knows_it(browser, tmp_path):  # noqa: F811
    for currency, shown in (("EUR", "€0."), (None, "0.")):
        given = {"currency": currency} if currency else {}
        house = House(tmp_path / str(currency), [device("m", ECO)], **given)
        house.announce("m")
        planned(house)
        with visit(browser, house) as page:
            unfold(page)
            page.locator("#m-why-open").click()
            row = page.get_by_role("row", name="Best time")
            assert row.locator("td").nth(1).inner_text().startswith(shown)
