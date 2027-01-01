"""The page at `/`: its files here, the way of a person through it in a real browser. The
browser tests need `pip install -e ".[browser]"` and an installed Chrome or Edge."""

from pathlib import Path
import os
import re
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from flexd.device_types import SMALL_LOADS
from flexd.transports.page import FILES
from flexd.words import TEXT
from tests.house import (
    ECO,
    SEVEN,
    TZ,
    House,
    charge_point,
    device,
    evcc_house,
    evcc_says,
    fixed_load,
    served,
)
from tests.test_metering import play

TOKEN = "a-token-for-the-tests"
MARKUP = "<img src=x onerror=alert(1)> & <b>co</b>"


def client(house):
    return TestClient(house.flexd.web_app(), base_url="http://flexd.lan")


# -- files ---------------------------------------------------------------------------------


def test_the_page_brings_everything_itself(tmp_path):
    web = client(House(tmp_path, []))
    page = web.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    policy = page.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "unsafe" not in policy
    linked = re.findall(r'(?:src|href)="([^"]+)"', page.text)
    assert {"page/page.js", "page/page.css"} <= set(linked)
    assert not re.search(r"<script(?![^>]*src=)|<style|\son\w+=|style=", page.text)
    for file in FILES.iterdir():
        answer = web.get(f"/page/{file.name}")
        assert answer.status_code == 200, file
        assert answer.headers["content-security-policy"] == policy
        others = re.findall(r"https?://[^\"'\s)]+", answer.text)
        assert set(others) <= {"http://www.w3.org/2000/svg"}, file
        assert "innerHTML" not in answer.text and "insertAdjacent" not in answer.text


def test_the_token_guards_the_house_and_not_the_page(tmp_path):
    house = House(tmp_path, [], api_token=TOKEN, api_token_for_reads=True)
    web = client(house)
    assert web.get("/").status_code == web.get("/page/page.js").status_code == 200
    assert web.get("/api/v1/status").status_code == 401
    assert web.get("/page/../api/v1/status").status_code == 401
    assert web.get("/page/%2e%2e/config.py").status_code in (401, 404)
    assert web.post("/page/page.js").status_code == 401
    assert web.get("/", headers={"Host": "evil.example"}).status_code == 403
    right = {"Authorization": f"Bearer {TOKEN}"}
    assert web.post("/api/v1/check-token", headers=right).status_code == 204
    assert web.post("/api/v1/check-token").status_code == 401


def test_every_word_exists_in_both_languages():
    assert len(TEXT["en"]) > 100 and TEXT["en"].keys() == TEXT["de"].keys()


# -- in a browser --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        for channel in ("chrome", "msedge"):
            try:
                found = p.chromium.launch(channel=channel)
                break
            except sync_api.Error:
                continue
        else:
            if os.environ.get("CI"):
                pytest.fail("no browser on this runner")
            pytest.skip("no Chrome or Edge")
        yield found
        found.close()


@contextmanager
def visit(browser, house, *, width=1200, language="en", at=""):
    """A page on this house. Any script error or refused resource fails the test."""
    with served(house) as address:
        context = browser.new_context(
            viewport={"width": width, "height": 800}, locale=language
        )
        page = context.new_page()
        page.set_default_timeout(8000)
        wrong = []
        page.on("pageerror", lambda e: wrong.append(str(e)))
        page.on(
            "console",
            lambda m: (
                wrong.append(m.text)
                if m.type == "error" and "Failed to load resource" not in m.text
                else None
            ),
        )
        page.goto(f"{address}/{at}")
        yield page
        context.close()
        assert wrong == []


def card(page, name):
    return page.get_by_role("region", name=name)


def unfold(scope):
    """Opens *Something else* on every card in `scope`."""
    closed = scope.locator('[id$="-other-open"]')
    closed.first.wait_for()
    for summary in closed.all():
        if not summary.evaluate("s => s.parentElement.open"):
            summary.click()


def add_dishwasher(page, *, first=False):
    if first:
        page.get_by_role("button", name="Add the first machine").click()
    else:
        page.get_by_role("link", name="Machines").click()
        page.get_by_role("button", name="Add a machine").click()
    page.get_by_label("Kind").select_option("dishwasher")
    page.get_by_role("button", name="Save").click()


def load_and_run(page):
    page.get_by_role("link", name="Today").click()
    dishwasher = card(page, "Dishwasher")
    unfold(dishwasher)
    dishwasher.get_by_role("button", name="Loaded, I choose the time").click()
    dishwasher.get_by_text("Best start").wait_for(timeout=20000)
    dishwasher.get_by_role("button", name="I have set the timer").click()
    dishwasher.get_by_text("time noted").wait_for()
    unfold(dishwasher)
    dishwasher.get_by_role("button", name="It runs already, I started it").click()
    dishwasher.get_by_text("running").wait_for()


@pytest.mark.parametrize("width", [320, 1200])
def test_from_a_new_machine_to_a_running_one(browser, tmp_path, width):
    house = House(tmp_path, [])
    with visit(browser, house, width=width) as page:
        page.get_by_text("No machine yet.").wait_for()
        add_dishwasher(page, first=True)
        card(page, "Dishwasher").get_by_text("eco").wait_for()
        load_and_run(page)
        assert house.view_of("dishwasher")["state"] == "running"
        assert house.view_of("dishwasher")["source"] == "page"
        for view in ("Today", "Machines", "Is it working?"):  # nothing sticks out
            page.get_by_role("link", name=view).click()
            wide = page.evaluate("document.documentElement.scrollWidth")
            assert wide <= width, view


def test_with_the_token_on(browser, tmp_path):
    house = House(tmp_path, [], api_token=TOKEN, api_token_for_reads=True)
    with visit(browser, house) as page:
        page.get_by_label("Token").fill("something else entirely")
        page.get_by_role("button", name="Log in").click()
        page.get_by_text("That is not the token.").wait_for()
        page.get_by_label("Token").fill(TOKEN)
        page.keyboard.press("Enter")
        page.get_by_text("No machine yet.").wait_for()
        add_dishwasher(page)
        load_and_run(page)
        assert TOKEN not in page.content()
        page.get_by_role("button", name="Log out").click()
        page.get_by_label("Token").wait_for()
        page.reload()
        page.get_by_label("Token").wait_for()


def test_a_token_for_changes_is_asked_for_when_it_is_needed(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)], api_token=TOKEN)
    with visit(browser, house) as page:
        washer = card(page, "washer")
        unfold(washer)
        washer.get_by_role("button", name="Loaded, I choose the time").click()
        page.get_by_label("Token").fill(TOKEN)
        page.keyboard.press("Enter")
        washer.get_by_text("Best start").wait_for()  # the button did its work after all


def test_why_this_time(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        unfold(page)
        page.get_by_role("button", name="Loaded, I choose the time").click()
        page.get_by_text("Best start").wait_for()
        unfold(page)
        page.get_by_text("Why then?").click()
        page.get_by_role("row", name="Best time").get_by_text("0.11").wait_for()
        page.get_by_role("row", name="At once").get_by_text("0.44").wait_for()


def test_with_emhass_down(browser, tmp_path):
    house = House(tmp_path, [])
    house.driver.answers = "down"
    house.solver.errors = [httpx.ConnectError("no route")] * 99
    with visit(browser, house) as page:
        page.get_by_text("EMHASS cannot be reached").wait_for()
        add_dishwasher(page)
        page.get_by_role("link", name="Today").click()
        washer = card(page, "Dishwasher")
        unfold(washer)
        washer.get_by_role("button", name="Loaded, I choose the time").click()
        # the last moment needs no EMHASS, and the household decides anyway
        washer.get_by_text("Latest start 14:00").wait_for()
        washer.get_by_text("No suitable start found").wait_for()
        washer.get_by_label("Start at").fill("10:30")
        washer.get_by_role("button", name="I have set the timer").click()
        washer.get_by_text("Start noted: 10:30").wait_for()
        unfold(washer)
        washer.get_by_role("button", name="It runs already, I started it").click()
        washer.get_by_text("running").wait_for()
        page.get_by_role("link", name="Is it working?").click()
        page.get_by_text("does not answer").wait_for()


def test_the_card_says_how_long_and_until_when(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        unfold(page)
        page.get_by_role("button", name="Loaded, I choose the time").click()
        page.get_by_text("Best start 10:45").wait_for()
        page.get_by_text("Ready 12:45").wait_for()
        page.get_by_text("Program: default, 2 h").wait_for()


@pytest.mark.parametrize("sun", [True, False])
def test_costs_with_and_without_own_sun(browser, tmp_path, sun):
    house = House(tmp_path, [device("washer", ECO)])
    if not sun:
        house.extra = {"pv_power_forecast": [0] * 96}

    with visit(browser, house) as page:
        unfold(page)
        page.get_by_role("button", name="Loaded, I choose the time").click()
        page.get_by_text("Best start").wait_for()
        unfold(page)
        page.get_by_text("Why then?").click()
        page.get_by_role("row", name="Best time").wait_for()
        assert page.get_by_text("From surplus").count() == sun
        same = "same_cost" in house.actions.explain("washer")["costs"]
        assert page.get_by_text("cost about the same").count() == same


def test_costs_that_cannot_be_worked_out(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        unfold(page)
        page.get_by_role("button", name="Loaded, I choose the time").click()
        page.get_by_text("Best start").wait_for()
        unfold(page)
        tries = []

        def busy(route):
            tries.append(1)
            route.fulfill(status=503, json={"detail": "EMHASS is busy"})

        page.route("**/explain", busy)
        page.locator("#washer-why-open").click()
        page.get_by_text("EMHASS is busy").wait_for()
        page.get_by_role("button", name="Deutsch").click()  # draws everything again
        page.wait_for_timeout(300)
        assert len(tries) == 1
        page.unroute("**/explain")
        page.get_by_role("button", name="Noch einmal").click()
        page.locator("#washer-why tbody tr").first.wait_for()


def test_a_dryer_that_waits_for_the_washing(browser, tmp_path):
    washer = device("washer", ECO) | {"name": "Washing"}
    house = House(tmp_path, [washer, device("dryer", ECO)])
    with visit(browser, house) as page:
        assert page.get_by_label("Loaded with what comes out of").count() == 0
        unfold(card(page, "Washing"))
        card(page, "Washing").get_by_role(
            "button", name="Loaded, I choose the time"
        ).click()
        card(page, "Washing").get_by_text("Best start").wait_for()
        dryer = card(page, "dryer")
        unfold(dryer)
        dryer.get_by_label("Loaded with what comes out of").select_option("Washing")
        dryer.get_by_label("Ready by").fill("21:00")
        dryer.get_by_role("button", name="Loaded, I choose the time").click()
        dryer.get_by_text("Only when Washing is done").wait_for()
        dryer.get_by_text("Best start").wait_for()
        assert house.start("dryer") > house.start("washer")


def test_a_machine_that_was_only_reported_can_be_kept(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    size = {"name": "Pool pump", "power_w": 800, "duration_min": 120}
    house.actions.running("pump", source="script", **size)
    with visit(browser, house) as page:
        page.get_by_text("Something has reported that this runs").wait_for()
        page.get_by_role("button", name="Keep it as a machine").click()
        page.get_by_text("Saved").first.wait_for()
        page.get_by_role("button", name="Keep it").wait_for(state="detached")
        page.get_by_role("heading", name="Pool pump").wait_for()
    (pump,) = [d for d in house.actions.list_devices() if d["id"] == "pump"]
    assert not pump["on_trial"] and pump["definition"]["name"] == "Pool pump"


def test_the_files_for_loxone(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        page.get_by_role("link", name="Machines").click()
        page.locator("#washer-loxone-open").click()
        assert page.locator("#washer-lx-token").count() == 0  # there is none
        page.locator("#washer-lx-address").fill("http://10.0.0.2:8321")
        for button, name in (("values", "VI"), ("buttons", "VO")):
            with page.expect_download() as got:
                page.get_by_role("button", name=f"File with the {button}").click()
            assert got.value.suggested_filename == f"{name}_flexd_washer.xml"
            assert "http://10.0.0.2:8321" in Path(got.value.path()).read_text("utf-8")


def test_the_file_for_what_the_plan_says_for_the_house(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer")
    with visit(browser, house) as page:
        page.get_by_role("link", name="Machines").click()
        page.get_by_text("Loxone: what the plan says for the house").click()
        file = page.get_by_role("button", name="File with the values")
        file.click()
        page.get_by_text("flexd has no plan yet").first.wait_for()
        httpx.post(f"{page.url.split('#')[0]}api/v1/cycle").raise_for_status()
        with page.expect_download() as got:
            file.click()
        assert got.value.suggested_filename == "VI_flexd_house.xml"


def test_names_are_text(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO) | {"name": MARKUP}])
    house.announce("washer")
    with visit(browser, house) as page:
        for view in ("Today", "Machines"):
            page.get_by_role("link", name=view).click()
            page.get_by_role("heading", name=MARKUP).wait_for()
            assert page.locator("main img, main b").count() == 0
        page.get_by_text("Described in flexd.yaml").wait_for()
        assert page.get_by_role("button", name="Change").count() == 0


def test_a_machine_with_programs_rules_and_quiet_times(browser, tmp_path):
    house = House(tmp_path, [])
    with visit(browser, house, language="de-DE", at="#machines") as page:
        page.get_by_role("button", name="Gerät anlegen").click()
        page.locator("#kind").select_option("")
        page.get_by_label("Name").fill("Trockner im Keller")
        page.locator("#p0").fill("Schrank trocken")
        page.get_by_label("Dauert (min)").fill("120")
        page.get_by_label("Braucht (kWh)").fill("1.8")
        page.get_by_label("Eigene Zeiten").check()
        page.get_by_role("button", name="Weitere Zeit").click()
        page.get_by_label("Beladen von").fill("06:00")
        page.locator("#r0-to").fill("20:00")
        page.locator("#r0-by").fill("21:00")
        page.get_by_role("button", name="Ruhezeit hinzufügen").click()
        page.get_by_role("button", name="Speichern").click()
        page.get_by_text("beladen 06:00-20:00: fertig bis 21:00").wait_for()
        (saved,) = house.actions.list_devices()
        assert saved["id"] == "trockner-im-keller"
        definition = saved["definition"]
        assert definition["programs"][0] == {
            "id": "schrank-trocken",
            "energy_wh": 1800,
            "duration_min": 120,
            "origin": "manual",
        }
        assert definition["quiet"] == ["22:00-06:00"]
        # what the form cannot show is kept when something else changes
        course = {"id": "eco", "profile_w": ECO, "step_min": 15}
        house.actions.save_device(
            saved["id"], definition | {"programs": [course], "default_program": "eco"}
        )
        page.reload()
        page.get_by_role("button", name="Ändern").click()
        page.get_by_label("Name").fill("Trockner")
        page.get_by_role("button", name="Speichern").click()
        page.get_by_role("heading", name="Trockner", exact=True).wait_for()
        (changed,) = house.actions.list_devices()
        assert changed["definition"]["programs"][0]["profile_w"] == ECO
        assert changed["definition"]["deadline_rules"] == definition["deadline_rules"]
        page.on("dialog", lambda d: d.accept())
        page.get_by_role("button", name="Entfernen").click()
        page.get_by_text("Noch kein Gerät.").wait_for()


def test_what_flexd_refuses_is_said_and_the_form_stays(browser, tmp_path):
    house = House(tmp_path, [device("dryer", ECO)])
    with visit(browser, house, at="#machines") as page:
        page.get_by_role("button", name="Add a machine").click()
        page.get_by_label("Kind").select_option("")
        page.get_by_label("Name").fill("Dryer")
        page.locator("#p0").fill("one")
        page.get_by_label("Lasts (min)").fill("60")
        page.get_by_label("Uses (kWh)").fill("1")
        page.get_by_label("Highest power").fill("10")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("flexd refused: ").wait_for()
        assert page.get_by_label("Highest power").input_value() == "10"
        page.get_by_label("Highest power").fill("")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Saved.").wait_for()
        assert {d["id"] for d in house.actions.list_devices()} == {"dryer", "dryer-2"}


def test_by_keyboard_alone(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        page.locator("#washer-other-open").wait_for()

        def tab_to(name):
            for _ in range(30):
                page.keyboard.press("Tab")
                if page.evaluate("document.activeElement.textContent") == name:
                    return page.keyboard.press("Enter")
            raise AssertionError(f"{name} cannot be reached")

        tab_to("Something else")
        tab_to("Loaded, I choose the time")
        page.get_by_text("Best start").wait_for()
        tab_to("I have set the timer")
        page.get_by_text("time noted").wait_for()


def test_a_suggestion_that_means_now_is_not_taken_for_tomorrow(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO), device("dryer", ECO)])
    house.announce("washer", "dryer", ready_by="09:05")
    with visit(browser, house) as page:
        page.request.post(page.url + "api/v1/cycle")
        page.reload()
        page.get_by_text("Best start: now").first.wait_for()
        house.now += timedelta(seconds=10)
        for name in ("washer", "dryer"):  # the second one with the minute typed in
            if name == "dryer":
                card(page, name).get_by_label("Start at").fill("07:00")
            card(page, name).get_by_role("button", name="I have set the timer").click()
            card(page, name).get_by_text("time noted").wait_for()
            assert abs(house.start(name) - house.now) <= timedelta(seconds=10)


def test_an_old_card_does_not_touch_a_new_run(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer")
    with visit(browser, house) as page:
        page.get_by_role("button", name="Cancel this load").wait_for()
        house.report("running", "washer", source="agent")
        house.report("done", "washer")
        house.announce("washer")
        page.get_by_role("button", name="Cancel this load").click()
        page.get_by_text("flexd refused").wait_for()
        assert house.view_of("washer")["state"] == "open"


def test_two_people_add_a_machine_at_once(browser, tmp_path):
    house = House(tmp_path, [])
    with visit(browser, house, at="#machines") as page:
        page.get_by_role("button", name="Add a machine").click()

        def first(route):  # somebody is faster, after the page has looked for a free id
            if route.request.method == "PUT" and not house.actions.list_devices():
                house.actions.save_device("dishwasher", {"type": "dishwasher"})
            route.continue_()

        page.route("**/devices/*", first)
        page.get_by_role("button", name="Save").click()
        page.get_by_text("there is a device 'dishwasher' already").wait_for()
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Saved.").wait_for()
        assert len(house.actions.list_devices()) == 2


def test_a_kind_brings_its_times(browser, tmp_path):
    house = House(tmp_path, [])
    with visit(browser, house, at="#machines") as page:
        page.get_by_role("button", name="Add a machine").click()
        page.locator("#kind").select_option("dryer")
        assert page.locator("#q0-from").input_value() == "22:00"
        page.locator("#kind").select_option("dishwasher")
        assert page.locator("#q0-from").count() == 0
        page.locator("#kind").select_option("dryer")
        page.locator("#q0-from").fill("21:00")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Saved.").wait_for()
        (saved,) = house.actions.list_devices()
        assert saved["definition"]["quiet"] == ["21:00-06:00"]
        assert len(saved["definition"]["deadline_rules"]) == 2


def test_naming_what_the_meter_has_seen(browser, tmp_path):
    from tests.test_metering import CURVES, machine, play

    house = House(tmp_path, [machine("washer", "eco", "cotton")])
    play(house, "washer", CURVES["washer"]["cotton-60"], house.now)
    with visit(browser, house, at="#machines") as page:
        page.get_by_text("Seen by the power meter").wait_for()
        page.get_by_label("This was the program").fill("Cotton")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Saved.").wait_for()
        (washer,) = house.actions.list_devices()
        (group,) = washer["learned"]
        assert (group["id"], group["used"]) == ("cotton", True)
        page.get_by_role("button", name="Remove: cotton").click()
        page.get_by_text("Seen by the power meter").wait_for(state="detached")
        assert house.actions.list_devices()[0]["learned"] == []


def test_changing_a_name_changes_nothing_else(browser, tmp_path):
    house = House(tmp_path, [])
    house.actions.save_device("washer", {"type": "washing-machine"})
    (before,) = house.actions.list_devices()
    programs = before["definition"]["programs"]
    programs.append(
        {"id": "wool", "energy_wh": 333.3, "duration_min": 41, "origin": "learned"}
    )
    wanted = before["definition"] | {"default_program": "wool", "programs": programs}
    house.actions.save_device("washer", wanted)
    with visit(browser, house, at="#machines") as page:
        page.get_by_role("button", name="Change").click()
        page.get_by_label("Name").fill("Cellar")
        page.get_by_role("button", name="Save").click()
        page.get_by_role("heading", name="Cellar").wait_for()
        (after,) = house.actions.list_devices()
        assert after["definition"] == wanted | {"name": "Cellar"}


def test_the_usual_program_can_be_a_new_one(browser, tmp_path):
    house = House(tmp_path, [])
    with visit(browser, house, at="#machines") as page:
        page.get_by_role("button", name="Add a machine").click()
        page.locator("#kind").select_option("")
        page.get_by_label("Name").fill("Oven")
        page.get_by_role("button", name="Another program").click()
        for i, name in enumerate(("bread", "cake")):
            page.locator(f"#p{i}").fill(name)
            page.locator(f"#p{i}-min").fill("60")
            page.locator(f"#p{i}-kwh").fill("1")
        page.get_by_label("Usual program").select_option("cake")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Saved.").wait_for()
        assert house.actions.list_devices()[0]["default_program"] == "cake"
        # and what runs without having been announced is the program on the card
        page.get_by_role("link", name="Today").click()
        unfold(page)
        page.get_by_label("Program").select_option("bread")
        page.get_by_role("button", name="It runs already, I started it").click()
        page.get_by_text("running").wait_for()
        assert house.view_of("oven")["requirement"]["program"] == "bread"


def test_a_flexd_that_went_away_is_said_until_it_is_back(browser, tmp_path):
    with visit(browser, House(tmp_path, []), at="#health") as page:
        page.clock.install()
        page.reload()
        page.get_by_text("No fault is known.").wait_for()
        page.route("**/api/**", lambda route: route.abort())
        page.clock.run_for(40000)
        page.get_by_text("flexd does not answer").wait_for()
        assert page.get_by_text("No fault is known.").count() == 0
        page.unroute("**/api/**")
        page.clock.run_for(20000)
        page.get_by_text("No fault is known.").wait_for()
        assert page.get_by_text("flexd does not answer").count() == 0


@pytest.mark.parametrize("language", ["en", "de"])
def test_an_old_suggestion_does_not_turn_into_now(browser, tmp_path, language):
    """The network is gone at eight, and somebody looks at the display at three."""
    house = House(tmp_path, [device("washer", ECO)])
    german = language == "de"
    with visit(browser, house, language=language) as page:
        unfold(page)
        page.locator("#washer-loaded").click()
        page.get_by_text("10:45").first.wait_for()
        page.clock.install()
        page.reload()
        best = "Bester Start 10:45 Uhr" if german else "Best start 10:45"
        page.get_by_text(best).wait_for()
        page.route("**/api/**", lambda route: route.abort())
        page.clock.run_for(8 * 3600 * 1000)
        always = "benutzen wie immer" if german else "use the machines as always"
        page.get_by_text(always).wait_for()
        page.get_by_text(best).wait_for()
        since = "Vorschlag von 07:00 Uhr" if german else "This was suggested 07:00"
        page.get_by_text(since).wait_for()
        buttons = page.locator("main button")
        assert buttons.count() > 2
        assert all(b.is_disabled() for b in buttons.all())
        page.unroute("**/api/**")
        page.clock.run_for(20000)
        page.get_by_text(since).wait_for(state="detached")
        assert not any(b.is_disabled() for b in buttons.all())


def test_a_cancelled_login_does_nothing(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)], api_token=TOKEN)
    with visit(browser, house) as page:
        unfold(page)
        page.get_by_role("button", name="Loaded, I choose the time").click()
        page.get_by_label("Token").fill(TOKEN)
        held = []
        page.route("**/check-token", held.append)
        page.get_by_role("button", name="Log in").click()
        page.get_by_role("button", name="Cancel").click()
        page.wait_for_timeout(100)
        held[0].continue_()
        page.wait_for_timeout(300)
        assert house.view_of("washer") is None
        assert page.get_by_role("button", name="Log out").count() == 0


def test_hours_on_the_night_the_clock_changes(browser, tmp_path):
    late = datetime(2026, 3, 28, 20, 0, tzinfo=TZ)
    house = House(tmp_path, [device("washer", ECO)], now=late)
    house.announce("washer")
    house.report("set", "washer", start="06:00")
    with visit(browser, house, at="#house") as page:
        page.locator(".block").wait_for()
        six = page.locator(".hours span", has_text=re.compile("^6$"))
        assert page.locator(".block").bounding_box()["x"] == pytest.approx(
            six.bounding_box()["x"], abs=2
        )


def test_it_keeps_up_and_leaves_a_field_alone(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO), device("dryer", ECO)])
    with visit(browser, house) as page:
        page.get_by_role("heading", name="washer").wait_for()
        house.announce("washer")
        refresh = "document.dispatchEvent(new Event('visibilitychange'))"
        page.evaluate(refresh)
        card(page, "washer").get_by_text("Best start").wait_for()
        unfold(card(page, "dryer"))
        by = card(page, "dryer").get_by_label("Ready by")
        by.fill("19:45")
        unfold(card(page, "washer"))
        card(page, "washer").get_by_role(
            "button", name="It runs already, I started it"
        ).click()
        card(page, "washer").get_by_text("running").wait_for()
        house.report("cancel", "washer")
        with page.expect_response(re.compile("timeline")):
            page.evaluate(refresh)
        page.wait_for_timeout(300)
        assert by.input_value() == "19:45"
        house.now += timedelta(hours=1)
        card(page, "dryer").get_by_role(
            "button", name="Loaded, I choose the time"
        ).click()
        card(page, "dryer").get_by_text("waiting").wait_for()
        assert house.view_of("dryer")["ready_by"] == "2026-07-06T19:45:00+02:00"


def test_contrast(browser, tmp_path):
    """WCAG AA for text (4.5) and controls (3) in both colour schemes."""
    colours = """() => { const s = getComputedStyle(document.documentElement);
      return Object.fromEntries(["ground","surface","ink","quiet-ink","bad","button",
      "on-button","planned","fixed"].map(n => [n, s.getPropertyValue("--"+n).trim()])) }"""

    def light(colour):
        digits = colour[1:]
        if len(digits) == 3:
            digits = "".join(c * 2 for c in digits)
        parts = [int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        r, g, b = (
            p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts
        )
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def contrast(a, b):
        high, low = sorted((light(a), light(b)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    with visit(browser, House(tmp_path, [])) as page:
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme)
            c = page.evaluate(colours)
            for ink in ("ink", "quiet-ink", "bad"):
                for back in ("ground", "surface"):
                    assert contrast(c[ink], c[back]) >= 4.5, (scheme, ink, back)
            assert contrast(c["on-button"], c["button"]) >= 4.5, scheme
            for mark in ("button", "planned", "fixed"):
                assert contrast(c[mark], c["surface"]) >= 3, (scheme, mark)


# -- the whole house -------------------------------------------------------------------------


@pytest.fixture
def whole(tmp_path, monkeypatch):
    """(house, evcc's request): two cars of evcc, one away, one entered by hand that
    misses its goal, a machine, a heat pump, sun and a battery."""
    evcc_says(
        monkeypatch,
        charge_point(charging=True, chargePower=11040),
        charge_point(title="Carport", vehicleTitle="", connected=False),
        network={"externalUrl": "https://evcc.example"},
    )
    house, request = evcc_house(
        tmp_path,
        [device("washer", ECO)],
        now=SEVEN + timedelta(minutes=2),
        fixed_load_names=["Heat pump"],
        **fixed_load(first=28),
    )
    house.solver.battery, house.solver.limit = True, 25000  # all of it at once
    house.actions.plan_car(
        "red-car", name="Red car", energy_wh=18000, max_w=4000, ready_by="11:00"
    )
    house.report("running", "washer", source="home")
    return house, request


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("width", [320, 1200])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_house_with_everything(browser, whole, language, width, scheme):
    house, request = whole
    german = language == "de"
    with visit(browser, house, width=width, language=language, at="#house") as page:
        page.emulate_media(color_scheme=scheme)
        root = page.url.split("#")[0]
        assert httpx.post(f"{root}optimize/charge-schedule", json=request).is_success
        page.reload()
        blue = card(page, "Blue car")
        blue.get_by_text("40 %").wait_for()
        blue.get_by_text("Ziel: 80 % bis" if german else "Goal: 80 % by").wait_for()
        blue.get_by_text("gemessen 07:02" if german else "measured 07:02").wait_for()
        blue.get_by_text(
            "Laut Plan ist das Ziel erreicht"
            if german
            else "By plan the goal is reached"
        ).wait_for()
        link = blue.get_by_role("link")
        assert link.get_attribute("href") == "https://evcc.example"
        assert blue.get_by_role("button").count() == 0
        # the numbers are those of the plan
        (planned,) = [c for c in house.actions.list_cars() if c["id"] == "evcc-0"]
        cost = f"{planned['plan']['costs']['planned']['cost']:.2f}"
        blue.get_by_text(cost.replace(".", ",") if german else cost).first.wait_for()
        away = "nicht angesteckt" if german else "not plugged in"
        card(page, "Carport").get_by_text(away).wait_for()
        red = card(page, "Red car")
        # two minutes of the first step were over when it was planned
        missing = "2,13 kWh fehlen" if german else r"2\.13 kWh will be missing by 11:00"
        red.get_by_text(re.compile(missing)).wait_for()
        now = card(page, "Plan für jetzt" if german else "The plan for now")
        now.get_by_text("lädt mit 2 kW" if german else "charges with 2 kW").wait_for()
        now.get_by_text("55 %").wait_for()
        runs = "washer seit 07:02" if german else "washer since 07:02"
        now.get_by_text(runs).wait_for()
        page.get_by_role("heading", name="Heat pump").wait_for()
        page.get_by_text("Als Tabelle" if german else "As a table").click()
        table = page.locator(".hourly table")
        table.get_by_role("row", name="13:00 - 14:00").wait_for()
        last = house.view.raw_plan["plan"][-1]["SOC_opt"]
        rows = table.get_by_role("row")
        assert f"{100 * last:.0f} %" in rows.last.inner_text()
        wide = page.evaluate("document.documentElement.scrollWidth")
        assert wide <= width


@pytest.mark.parametrize("language, width", [("en", 1200), ("de", 320)])
def test_a_house_with_machines_only_has_none_of_it(browser, tmp_path, language, width):
    house = House(tmp_path, [device("washer", ECO)])
    house.extra = {"pv_power_forecast": [0] * 96}
    german = language == "de"
    with visit(browser, house, language=language, width=width) as page:
        loaded = (
            "Beladen, Zeit wähle ich selbst" if german else "Loaded, I choose the time"
        )
        unfold(page)
        page.get_by_role("button", name=loaded).click()
        page.get_by_text("Bester Start" if german else "Best start").wait_for()
        heads = page.get_by_role("heading").all_inner_texts()
        day = "Die nächsten 24 Stunden" if german else "The next 24 hours"
        assert heads == ["washer"]
        page.get_by_role("link", name="Haus" if german else "House").click()
        page.get_by_role("heading", name=day).wait_for()
        assert page.get_by_role("heading").all_inner_texts() == [day]
        assert page.locator(".flow").count() == 0


def test_a_car_by_hand(browser, tmp_path):
    house = House(tmp_path, [])
    with visit(browser, house, at="#machines") as page:
        page.on("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="Add a car").click()
        page.get_by_label("Name").fill("Blue <b>car</b>")
        page.get_by_label("How much, in").select_option("percent")
        page.get_by_label("Battery (kWh)").fill("60")
        page.get_by_label("Charge now (%)").fill("50")
        page.get_by_text("That is about 20 kWh from the socket").wait_for()
        page.get_by_label("Ready by").fill("16:00")
        page.get_by_role("button", name="Save").click()
        blue = card(page, "Blue <b>car</b>")
        blue.get_by_text("20 kWh still needed by 16:00").wait_for()
        blue.get_by_text("By plan the goal is reached").wait_for(timeout=20000)
        (demand,) = house.actions.list_demands()
        assert (demand.type, demand.source) == ("ev", "household")
        assert demand.energy_target_wh == pytest.approx(20000)
        blue.get_by_role("button", name="Change").click()
        assert page.get_by_label("Ready by").input_value() == "16:00"
        page.get_by_label("Still needs (kWh)").fill("5")
        page.get_by_role("button", name="Save").click()
        blue.get_by_text("5 kWh still needed").wait_for()
        assert house.actions.list_demands()[0].deadline == demand.deadline
        blue.get_by_role("button", name="Not needed any more").click()
        blue.wait_for(state="detached")
        assert house.actions.list_demands() == []


def test_a_car_somebody_else_has_withdrawn_does_not_come_back(browser, tmp_path):
    house = House(tmp_path, [])
    house.actions.plan_car(
        "blue", name="Blue", energy_wh=9000, max_w=4000, ready_by="16:00"
    )
    with visit(browser, house, at="#house") as page:
        card(page, "Blue").get_by_role("button", name="Change").click()
        house.actions.withdraw("blue", "household")
        page.evaluate("import('./page/page.js').then((m) => m.load())")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Somebody else has changed this car").wait_for()
        assert house.actions.list_demands() == []


@pytest.mark.parametrize("language, width", [("en", 1200), ("de", 320)])
def test_cars_with_emhass_down(browser, whole, language, width):
    house, request = whole
    house.driver.answers = "down"
    house.solver.errors = [httpx.ConnectError("no route")] * 99
    german = language == "de"

    def said(english, translated):
        return translated if german else english

    with visit(browser, house, language=language, width=width, at="#house") as page:
        root = page.url.split("#")[0]
        answer = httpx.post(f"{root}optimize/charge-schedule", json=request)
        assert answer.status_code == 500
        page.reload()
        page.get_by_text(said("evcc gets no answer", "evcc bekommt")).wait_for()
        card(page, "Blue car").get_by_text("40 %").wait_for()
        red = card(page, "Red car")
        needs = said("18 kWh still needed by 11:00", "noch 18 kWh bis 11:00 Uhr")
        red.get_by_text(needs).wait_for()
        withdraw = said("Not needed any more", "Nicht mehr nötig")
        red.get_by_role("button", name=withdraw).wait_for()
        alarm = said("EMHASS cannot be reached", "EMHASS ist nicht erreichbar")
        page.get_by_role("alert").get_by_text(alarm).wait_for()


# -- any program ---------------------------------------------------------------------------


def two_programs(path, now, **kw):
    from tests.test_any_program import CHEAP_AT_ELEVEN, house_at

    return house_at(path, now, prices=CHEAP_AT_ELEVEN, **kw)


@pytest.mark.parametrize(
    "language, any_program, best, other",
    [
        ("en", "flexd chooses the program", "Best: classic 11:00", "eco: Latest start 08:00"),
        ("de", "Programm wählt flexd", "Am besten: classic 11:00 Uhr", "eco: Spätester Start 08:00 Uhr"),
    ],
)  # fmt: skip
def test_any_program(browser, tmp_path, language, any_program, best, other):
    house = two_programs(tmp_path, datetime(2026, 7, 6, 8, 0, tzinfo=TZ))
    with visit(browser, house, width=320, language=language) as page:
        unfold(page)
        page.locator("#dishwasher-program").select_option(any_program)
        page.locator("#dishwasher-ready_by").fill("13:00")
        page.locator("#dishwasher-loaded").click()
        page.get_by_text(best).wait_for()
        page.get_by_text(other).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth") <= 320


def test_it_runs_with_the_program_that_was_shown(browser, tmp_path):
    house = two_programs(tmp_path, datetime(2026, 7, 6, 8, 0, tzinfo=TZ))
    with visit(browser, house) as page:
        house.announce("dishwasher", ready_by="13:30", program="any")
        while not house.view_of("dishwasher")[
            "start_at"
        ]:  # a busy machine plans slowly
            page.wait_for_timeout(50)
        page.reload()
        page.get_by_text("Best: classic 11:00").wait_for()
        page.get_by_text("12:00 (in").wait_for()
        schedule = house.planner.schedule  # flexd has planned again meanwhile
        (name,) = schedule.programs
        house.planner.schedule = replace(schedule, programs={name: "eco"})
        unfold(page)
        page.get_by_role("button", name="It runs already, I started it").click()
        page.get_by_text("running").wait_for()
        assert house.view_of("dishwasher")["program"] == "classic"


def test_a_way_out_when_it_is_too_late(browser, tmp_path):
    house = two_programs(tmp_path, datetime(2026, 7, 6, 8, 2, tzinfo=TZ))
    house.announce("dishwasher", ready_by="13:00")
    with visit(browser, house) as page:
        page.get_by_text("Still in time with another program:").wait_for()
        page.get_by_role("button", name="Choose classic, start by 11:30").click()
        page.get_by_text("Best start 11:00").wait_for()
        need = house.view_of("dishwasher")
        assert (need["program"], need["programs"]) == ("classic", [])


def test_the_page_leaves_out_what_flexd_leaves_out():
    text = (FILES / "machines.js").read_text("utf-8")
    (name,) = SMALL_LOADS
    assert f'p.id !== "{name}"' in text


def test_which_programs_any_may_use(browser, tmp_path):
    house = House(tmp_path, [])
    house.actions.save_device("dishwasher", {"type": "dishwasher"})

    def allowed():
        (found,) = house.actions.list_devices()
        return found["any_programs"], found["definition"].get("any_programs")

    with visit(browser, house, at="#machines") as page:

        def save(change):
            page.get_by_role("button", name="Change", exact=True).click()
            change()
            page.get_by_role("button", name="Save").click()
            page.locator("#dishwasher-edit").wait_for()

        save(lambda: page.get_by_label("Name").fill("Kitchen"))
        assert allowed() == (["eco", "auto"], None)  # nobody has said anything
        save(lambda: page.locator("#any2").check())
        assert allowed() == (["eco", "auto", "quick"],) * 2
        save(lambda: page.locator("#any1").uncheck())
        assert allowed() == (["eco", "quick"],) * 2
        page.get_by_text("flexd chooses the program: eco, quick").wait_for()


# -- a machine that runs ---------------------------------------------------------------------


def draws(house, name, curve, begin, minutes):
    """Its meter, until so many minutes after `begin`."""
    until = begin + timedelta(minutes=minutes)
    play(house, name, curve, begin, until=until)
    house.now = until


@pytest.mark.parametrize("language, width", [("en", 1200), ("de", 320)])
def test_a_running_machine_says_how_far_it_is(browser, tmp_path, language, width):
    short = [(4, 60), (22, 2000), (40, 130), (10, 40), (14, 420)]
    house = House(tmp_path, [{"type": "washing-machine", "id": "washer"}])
    draws(house, "washer", [*short, (25, 1)], SEVEN - timedelta(hours=20), 114)
    (learned,) = house.actions.list_devices()[0]["learned"]
    house.actions.name_learned("washer", learned["id"], "short")
    house.restart()
    draws(house, "washer", short, SEVEN, 12)
    german = language == "de"
    with visit(browser, house, language=language, width=width) as page:
        washer = card(page, "Waschmaschine" if german else "Washing machine")
        about = "Fertig etwa 08:30 Uhr" if german else "Ready about 08:30"
        washer.get_by_text(about).wait_for()
        far = "12 min von 1 h 30 min" if german else "12 min of 1 h 30 min"
        washer.get_by_text(far).wait_for()
        washer.get_by_text(re.compile(r"10:30.*\(eco\)")).wait_for()
        bar = washer.get_by_role("progressbar")
        assert bar.get_attribute("max") == "90"
        assert page.evaluate("document.documentElement.scrollWidth") <= width


def test_a_machine_that_is_only_watched(browser, tmp_path):
    house = House(tmp_path, [])
    with visit(browser, house, at="#machines") as page:
        page.get_by_role("button", name="Add a machine").click()
        page.get_by_label("Kind").select_option("washing-machine")
        page.get_by_label("Only watch").check()
        assert page.get_by_label("Use typical programs").count() == 0
        page.get_by_role("button", name="Save").click()
        page.get_by_role("link", name="Today").click()
        washer = card(page, "Washing machine")
        washer.get_by_text("When it runs, flexd says until when").wait_for()
        assert washer.get_by_role("button").count() == 0
        draws(house, "washing-machine", [(60, 700)], SEVEN, 20)
        page.reload()
        washer.get_by_text("flexd does not know yet how long it takes").wait_for()
        washer.get_by_text("Runs since 07:00, 20 min").wait_for()
        assert washer.get_by_role("button").count() == 0


# -- what broke in a family week -----------------------------------------------------------


def test_removing_a_dryers_quiet_night_asks(browser, tmp_path):
    house = House(tmp_path, [])
    house.actions.save_device("dryer", {"type": "dryer", "name": "Dryer"})

    def quiet():
        (dryer,) = house.actions.list_devices()
        return dryer["definition"]["quiet"]

    with visit(browser, house, at="#machines") as page:
        asked, answers = [], [False, True]

        def answer(dialog):
            asked.append(dialog.message)
            dialog.accept() if answers.pop(0) else dialog.dismiss()

        page.on("dialog", answer)
        page.get_by_role("button", name="Change", exact=True).click()
        page.locator("#q0-from").fill("21:00")  # more quiet is no question
        page.get_by_role("button", name="Save").click()
        page.locator("#dryer-edit").click()
        assert quiet() == ["21:00-06:00"] and asked == []
        page.locator("#q0-drop").click()
        page.get_by_role("button", name="Save").click()
        assert "catch fire" in asked[0] and quiet() == ["21:00-06:00"]
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Saved.").wait_for()
        assert quiet() == []


def test_two_people_change_a_machine_at_once(browser, tmp_path):
    house = House(tmp_path, [])
    house.actions.save_device("dryer", {"type": "dryer", "name": "Dryer"})
    with visit(browser, house, at="#machines") as page:
        page.get_by_role("button", name="Change", exact=True).click()
        house.actions.save_device("dryer", {"quiet": ["20:00-07:00"]}, keep=True)
        page.get_by_label("Name").fill("Towels")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("changed by somebody else").wait_for()
        (dryer,) = house.actions.list_devices()
        assert dryer["name"] == "Dryer"
        assert dryer["definition"]["quiet"] == ["20:00-07:00"]


# -- what flexd only guesses, and an editor that outlives the network ---------------------------


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("answer, state", [("yes_finished", "done"), ("never_ran", "cancelled")])  # fmt: skip
def test_nobody_has_said_that_it_ran(browser, tmp_path, language, answer, state):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer")
    house.report("set", "washer", start="08:00")
    house.now = SEVEN + timedelta(hours=9)
    german = language == "de"
    with visit(browser, house, language=language) as page:
        washer = card(page, "washer")
        tag = "gestartet?" if german else "started?"
        washer.get_by_text(tag).wait_for()
        look = "Ist das Gerät gelaufen" if german else "Did it run?"
        washer.get_by_text(look).wait_for()
        page.locator(f"#washer-{answer}").click()
        washer.get_by_text(look).wait_for(state="detached")
        assert house.view_of("washer")["state"] == state


def test_an_editor_can_be_used_again_when_the_network_is_back(browser, tmp_path):
    house = House(tmp_path, [])
    house.actions.save_device("washer", {"type": "washing-machine", "name": "Washer"})
    with visit(browser, house, at="#machines") as page:
        page.locator("#washer-edit").click()
        page.get_by_label("Name").fill("Bosch")
        page.clock.install()
        page.route("**/api/**", lambda route: route.abort())
        page.evaluate("document.activeElement.blur()")
        page.evaluate("import('./page/page.js').then((m) => m.load())")
        page.locator("#save").wait_for()
        assert page.locator("#save").is_disabled()
        page.unroute("**/api/**")
        page.evaluate("import('./page/page.js').then((m) => m.load())")
        page.wait_for_function("!document.getElementById('save').disabled")
        assert page.get_by_label("Name").input_value() == "Bosch"
        page.locator("#save").click()
        page.get_by_text("Bosch").wait_for()


def test_a_change_that_nobody_answers_says_that_flexd_is_away(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        unfold(page)
        page.locator("#washer-loaded").wait_for()
        page.route("**/api/**", lambda route: route.abort())
        page.locator("#washer-loaded").click()
        page.get_by_text("flexd does not answer").wait_for()
        assert page.locator("#washer-loaded").is_disabled()


def test_an_old_card_does_not_call_off_the_next_load(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer")
    house.report("set", "washer", start="08:00")
    house.now = SEVEN + timedelta(hours=9)
    with visit(browser, house) as page:
        page.locator("#washer-never_ran").wait_for()
        house.announce("washer")  # somebody else, a moment ago
        page.locator("#washer-never_ran").click()
        page.locator("#washer-cancel_load").wait_for()
        assert house.view_of("washer")["state"] == "open"


# -- a washing day -------------------------------------------------------------------------


@pytest.mark.parametrize("language, width", [("en", 1200), ("de", 320)])
def test_a_washing_day(browser, tmp_path, language, width):
    washer = {"type": "washing-machine", "id": "washer", "name": "Washer"}
    dryer = {"type": "dryer", "id": "dryer", "name": "Dryer"}
    house = House(tmp_path, [washer, dryer], worth_waiting=0.10)
    german = language == "de"

    def said(en, de):
        return de if german else en

    more = said("One more load", "Noch eine Ladung")
    add = said("Add this load", "Diese Ladung dazu")
    what = said("What is it", "Was ist es")
    with visit(browser, house, language=language, width=width) as page:
        first = card(page, "Washer")
        unfold(first)
        first.get_by_role(
            "button",
            name=said("Loaded, I choose the time", "Beladen, Zeit wähle ich selbst"),
        ).click()
        first.locator("#washer-take_time").wait_for()
        unfold(first)
        for load in (MARKUP, "sports kit"):
            if not first.get_by_label(what).is_visible():
                first.get_by_text(more).click()
            first.get_by_label(what).fill(load)
            first.get_by_role("button", name=add).click()
            first.get_by_text(re.compile(re.escape(load))).wait_for()
        queue = first.locator("ol.queue li")
        assert queue.count() == 2
        kit = queue.filter(has_text="sports kit")
        kit.get_by_role("button", name=said("Move to the front", "Vorziehen")).click()
        first.get_by_role("heading", name=re.compile("sports kit")).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        # the dryer takes over a load that is not washed yet
        second = card(page, "Dryer")
        unfold(second)
        after = second.get_by_label(
            said("Loaded with what comes out of", "Wird beladen mit dem")
        )
        after.select_option(label=f"Washer: {MARKUP}")
        second.get_by_role(
            "button",
            name=said("Loaded, I choose the time", "Beladen, Zeit wähle ich selbst"),
        ).click()
        second.get_by_text(said("waits its turn", "kommt noch dran")).wait_for()


def test_a_timer_is_cut_short_for_the_next_load(browser, tmp_path):
    house = House(tmp_path, [{"type": "washing-machine", "id": "washer"}])
    house.announce("washer", program="cotton")
    house.report("set", "washer", start="11:00")
    with visit(browser, house) as page:
        washer = card(page, "Washing machine")
        assert washer.get_by_text("an earlier start is possible").count() == 0
        unfold(washer)
        washer.get_by_text("One more load").click()
        washer.get_by_role("button", name="Add this load").click()
        washer.get_by_text("an earlier start is possible").wait_for()


def test_what_waiting_saves(browser, tmp_path):
    house = House(tmp_path, [{"type": "dishwasher"}], worth_waiting=0.05)
    with visit(browser, house) as page:
        dishwasher = card(page, "dishwasher")
        unfold(dishwasher)
        dishwasher.get_by_role("button", name="Loaded, I choose the time").click()
        dishwasher.get_by_text(re.compile("Waiting saves about 0")).wait_for()


# -- fewer presses -------------------------------------------------------------------------------


@pytest.mark.parametrize("language, width", [("en", 1200), ("de", 320)])
def test_wash_then_dry(browser, tmp_path, language, width):
    washer = {"type": "washing-machine", "id": "washer", "name": "Washer"}
    house = House(tmp_path, [washer, {"type": "dryer", "id": "dryer", "name": "Dryer"}])
    german = language == "de"
    with visit(browser, house, language=language, width=width) as page:
        first = card(page, "Washer")
        unfold(first)
        first.locator("#washer-then").select_option(label="Dryer")
        first.locator("#washer-loaded_take").click()
        first.get_by_text(
            "Zeit vorgemerkt" if german else "time noted"
        ).first.wait_for()
        assert house.view_of("dryer")["after"] == house.view_of("washer")["id"]
        house.report("running", "washer", source="home")
        house.now += timedelta(hours=5)
        page.reload()
        done = "Stimmt das?" if german else "Is that so?"
        first.get_by_text(done).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        first.locator("#washer-moved_over").click()
        first.get_by_text(done).wait_for(state="detached")
        assert house.view_of("dryer")["state"] == "running"


def test_what_the_timer_can_do(browser, tmp_path):
    house = House(tmp_path, [])
    with visit(browser, house, at="#machines") as page:
        page.get_by_role("button", name="Add a machine").click()
        page.get_by_label("Its own timer").select_option("ready-in")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Saved.").wait_for()
        house.actions.save_device("dishwasher", {"attended": "end"}, keep=True)
        page.reload()
        page.get_by_role("button", name="Change", exact=True).click()
        page.get_by_label("Name").fill("Dishes")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Saved.").wait_for()
        saved = house.actions.list_devices()[0]["definition"]
        assert (saved["delay"], saved["attended"]) == ("ready-in", "end")
        page.get_by_role("link", name="Today").click()
        dishes = card(page, "Dishes")
        dishes.get_by_role("button", name="Loaded, use flexd's time").click()
        dishes.get_by_text(
            re.compile("Set its timer now: ready in|Start it now")
        ).wait_for()


@pytest.mark.parametrize("language", ["en", "de"])
def test_today_is_different(browser, tmp_path, language):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house, language=language) as page:
        page.locator("#different-open").click()
        page.locator("#until-quiet").fill("10:00")
        page.locator("#set-quiet").click()
        page.locator("#end-quiet").wait_for()
        assert house.actions.exceptions()["quiet"]["until"].startswith(
            "2026-07-06T10:00"
        )
        page.locator("#end-quiet").click()
        page.locator("#set-quiet").wait_for()
        assert house.actions.exceptions() == {}


def test_a_reserve_for_the_car(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)], solve_without_demands=True)
    with visit(browser, house, at="#machines") as page:
        page.get_by_role("button", name="Add a car").click()
        page.get_by_label("Name").fill("Blue car")
        page.locator("#car-energy").fill("20")
        page.get_by_label("Of it first").fill("5")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Of it 5 kWh first").wait_for()
