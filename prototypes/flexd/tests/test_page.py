"""The page at `/`: its files here, the way of a person through it in a real browser. The
browser tests need `pip install -e ".[browser]"` and an installed Chrome or Edge."""

import os
import re
from contextlib import contextmanager
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from flexd.overview import PROBLEMS
from flexd.transports.page import FILES
from tests.house import ECO, TZ, House, device, served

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
    text = (FILES / "text.js").read_text("utf-8")
    english, german = text.split("\n  de: {")
    # a key stands at the start of a line or behind a comma
    key = re.compile(r'(?:^\s*|", )"?([\w-]+)"?: "', re.M)
    known, translated = set(key.findall(english)), set(key.findall(german))
    from_api = {f"{part}_{code}" for part in ("text", "fix") for code in PROBLEMS}
    assert len(known) > 100
    assert translated == known | from_api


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


def add_dishwasher(page):
    page.get_by_role("link", name="Machines").click()
    page.get_by_role("button", name="Add a machine").click()
    page.get_by_label("Kind").select_option("dishwasher")
    page.get_by_role("button", name="Save").click()


def load_and_run(page):
    page.get_by_role("link", name="Today").click()
    dishwasher = card(page, "Dishwasher")
    dishwasher.get_by_role("button", name="It is loaded").click()
    dishwasher.get_by_text("Best start").wait_for(timeout=20000)
    dishwasher.get_by_role("button", name="I set this time").click()
    dishwasher.get_by_text("time taken").wait_for()
    dishwasher.get_by_role("button", name="It runs").click()
    dishwasher.get_by_text("running").wait_for()


@pytest.mark.parametrize("width", [320, 1200])
def test_from_a_new_machine_to_a_running_one(browser, tmp_path, width):
    house = House(tmp_path, [])
    with visit(browser, house, width=width) as page:
        page.get_by_text("No machine yet.").wait_for()
        add_dishwasher(page)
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
        washer.get_by_role("button", name="It is loaded").click()
        page.get_by_label("Token").fill(TOKEN)
        page.keyboard.press("Enter")
        washer.get_by_text("Best start").wait_for()  # the button did its work after all


def test_why_this_time(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        page.get_by_role("button", name="It is loaded").click()
        page.get_by_text("Why then?").click()
        page.get_by_role("row", name="At this time").get_by_text("0.11").wait_for()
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
        washer.get_by_role("button", name="It is loaded").click()
        # the last moment needs no EMHASS, and the household decides anyway
        washer.get_by_text("Latest start 14:00").wait_for()
        washer.get_by_text("No time yet.").wait_for()
        washer.get_by_label("Start at").fill("10:30")
        washer.get_by_role("button", name="I set this time").click()
        washer.get_by_text("Starts 10:30").wait_for()
        washer.get_by_role("button", name="It runs").click()
        washer.get_by_text("running").wait_for()
        page.get_by_role("link", name="Is it working?").click()
        page.get_by_text("does not answer").wait_for()


def test_the_card_says_how_long_and_until_when(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        page.get_by_role("button", name="It is loaded").click()
        page.get_by_text("Best start 10:45").wait_for()
        page.get_by_text("Ready 12:45").wait_for()
        page.get_by_text("Program: default, 2 h").wait_for()


@pytest.mark.parametrize("sun", [True, False])
def test_costs_with_and_without_own_sun(browser, tmp_path, sun):
    house = House(tmp_path, [device("washer", ECO)])
    if not sun:
        house.extra = {"pv_power_forecast": [0] * 96}

    def with_same_cost(route):  # what `explain` adds when many starts cost the same
        answer = route.fetch()
        body = answer.json()
        same = {"from": body["start_at"], "until": body["latest_start"]}
        body["costs"]["same_cost"] = same
        route.fulfill(response=answer, json=body)

    with visit(browser, house) as page:
        if not sun:
            page.route("**/explain", with_same_cost)
        page.get_by_role("button", name="It is loaded").click()
        page.get_by_text("Why then?").click()
        page.get_by_role("row", name="At this time").wait_for()
        assert page.get_by_text("Own sun").count() == sun
        assert page.get_by_text("costs the same").count() == (not sun)


def test_another_time_with_its_price(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        page.get_by_role("button", name="It is loaded").click()
        page.get_by_text("Other times").click()
        rows = page.locator("#washer-other_times tbody tr")
        rows.first.wait_for()
        assert rows.first.locator("td").nth(1).inner_text() not in ("", "?")
        rows.last.get_by_role("button", name="I set this time").click()
        page.get_by_text("time taken").wait_for()
        assert house.view_of("washer")["state"] == "set"


def test_other_times_grow_old(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        page.get_by_role("button", name="It is loaded").click()
        page.get_by_text("Best start").wait_for()
        page.locator("#washer-other_times-open").focus()
        page.keyboard.press("Enter")
        rows = page.locator("#washer-other_times tbody tr")
        rows.first.wait_for()
        assert page.evaluate("document.activeElement.id") == "washer-other_times-open"
        before = rows.get_by_role("button").count()
        house.now += timedelta(minutes=16)  # the suggestion stays, "now" is over
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(500)
        assert rows.get_by_role("button").count() == before - 1


def test_other_times_that_cannot_be_worked_out(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    with visit(browser, house) as page:
        page.get_by_role("button", name="It is loaded").click()
        page.get_by_text("Best start").wait_for()
        tries = []

        def busy(route):
            tries.append(1)
            route.fulfill(status=503, json={"detail": "EMHASS is busy"})

        page.route("**/choices", busy)
        page.get_by_text("Other times").click()
        page.get_by_text("EMHASS is busy").wait_for()
        page.get_by_role("button", name="Deutsch").click()  # draws everything again
        page.wait_for_timeout(300)
        assert len(tries) == 1
        page.unroute("**/choices")
        page.get_by_role("button", name="Noch einmal").click()
        page.locator("#washer-other_times tbody tr").first.wait_for()


def test_a_dryer_that_waits_for_the_washing(browser, tmp_path):
    washer = device("washer", ECO) | {"name": "Washing"}
    house = House(tmp_path, [washer, device("dryer", ECO)])
    with visit(browser, house) as page:
        assert page.get_by_label("Takes over the load of").count() == 0
        card(page, "Washing").get_by_role("button", name="It is loaded").click()
        card(page, "Washing").get_by_text("Best start").wait_for()
        dryer = card(page, "dryer")
        dryer.get_by_label("Takes over the load of").select_option("Washing")
        dryer.get_by_label("Ready by").fill("21:00")
        dryer.get_by_role("button", name="It is loaded").click()
        dryer.get_by_text("Only when Washing is done").wait_for()
        dryer.get_by_text("Best start").wait_for()
        assert house.start("dryer") > house.start("washer")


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
        page.get_by_role("button", name="It is loaded").wait_for()

        def tab_to(name):
            for _ in range(30):
                page.keyboard.press("Tab")
                if page.evaluate("document.activeElement.textContent") == name:
                    return page.keyboard.press("Enter")
            raise AssertionError(f"{name} cannot be reached")

        tab_to("It is loaded")
        page.get_by_text("Best start").wait_for()
        tab_to("I set this time")
        page.get_by_text("time taken").wait_for()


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
            card(page, name).get_by_role("button", name="I set this time").click()
            card(page, name).get_by_text("time taken").wait_for()
            assert abs(house.start(name) - house.now) <= timedelta(seconds=10)


def test_an_old_card_does_not_touch_a_new_run(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer")
    with visit(browser, house) as page:
        page.get_by_role("button", name="Not today").wait_for()
        house.report("running", "washer", source="agent")
        house.report("done", "washer")
        house.announce("washer")
        page.get_by_role("button", name="Not today").click()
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
        page.get_by_label("Program").select_option("bread")
        page.get_by_role("button", name="It runs").click()
        page.get_by_text("running").wait_for()
        assert house.view_of("oven")["requirement"]["program"] == "bread"


def test_a_flexd_that_went_away_is_said_until_it_is_back(browser, tmp_path):
    with visit(browser, House(tmp_path, []), at="#health") as page:
        page.clock.install()
        page.reload()
        page.get_by_text("Everything is working.").wait_for()
        page.route("**/api/**", lambda route: route.abort())
        page.clock.run_for(40000)
        page.get_by_text("flexd does not answer").wait_for()
        assert page.get_by_text("Everything is working.").count() == 0
        page.unroute("**/api/**")
        page.clock.run_for(20000)
        page.get_by_text("Everything is working.").wait_for()
        assert page.get_by_text("flexd does not answer").count() == 0


def test_a_cancelled_login_does_nothing(browser, tmp_path):
    house = House(tmp_path, [device("washer", ECO)], api_token=TOKEN)
    with visit(browser, house) as page:
        page.get_by_role("button", name="It is loaded").click()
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
    with visit(browser, house) as page:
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
        by = card(page, "dryer").get_by_label("Ready by")
        by.fill("19:45")
        card(page, "washer").get_by_role("button", name="It runs").click()
        card(page, "washer").get_by_text("running").wait_for()
        house.report("cancel", "washer")
        with page.expect_response(re.compile("timeline")):
            page.evaluate(refresh)
        page.wait_for_timeout(300)
        assert by.input_value() == "19:45"
        house.now += timedelta(hours=1)
        card(page, "dryer").get_by_role("button", name="It is loaded").click()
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
