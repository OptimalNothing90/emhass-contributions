"""B3 on the page. Apart from the other tests: the browser keeps an event loop open."""

from concurrent.futures import ThreadPoolExecutor

from tests.test_late_is_better import BY_SIX, DISHWASHER, WEEKEND, home, pressed, seen
from tests.test_page import browser, unfold, visit  # noqa: F401


def test_the_page_says_that_it_is_late(browser, tmp_path):  # noqa: F811
    with ThreadPoolExecutor() as apart:  # from the loop of the browser
        house = apart.submit(pressed, tmp_path, "2026-07-10T03:45").result()
    with visit(browser, house, language="de") as page:
        page.get_by_text("Fertig 06:15 Uhr, also nach 06:00 Uhr.").wait_for()
        assert page.get_by_text("Spätester Start").count() == 0


def test_days_at_a_rule_on_the_page(browser, tmp_path):  # noqa: F811
    house = home(tmp_path, "2026-07-09T22:00")
    own = DISHWASHER | {"deadline_rules": [BY_SIX, WEEKEND]}
    house.actions.save_device("saved", own | {"id": "saved", "name": "Saved"})
    with visit(browser, house, language="de", at="#machines") as page:
        page.get_by_text("fertig bis Sa-So 07:00").wait_for()
        page.get_by_role("region", name="Saved").get_by_role(
            "button", name="Ändern"
        ).click()
        assert page.locator("#r1-days").input_value() == "sat-sun"
        page.locator("#r0-days").select_option("mon-fri")
        page.get_by_role("button", name="Speichern").click()
        page.get_by_text("fertig bis Mo-Fr 06:00").wait_for()
    (saved,) = [d for d in house.actions.list_devices() if d["id"] == "saved"]
    rules = saved["definition"]["deadline_rules"]
    assert [r["finish_by"] for r in rules] == ["mon-fri 06:00", "sat-sun 07:00"]


def test_the_page_sends_no_program_that_nobody_has_chosen(browser, tmp_path):  # noqa: F811
    house = home(tmp_path, "2026-07-10T01:30")
    with visit(browser, house, language="de") as page:
        unfold(page)
        page.get_by_role("button", name="Beladen, Zeit wähle ich selbst").click()
        page.get_by_text("Am besten: auto").wait_for()
    assert not seen(house)[4]


def test_the_page_while_a_late_one_has_no_time_yet(browser, tmp_path):  # noqa: F811
    house = home(tmp_path, "2026-07-10T01:30")
    house.solver.errors = [OSError("away")] * 99
    house.announce("dishwasher", program="eco")
    with visit(browser, house, language="de") as page:
        page.get_by_text("Automatik: Spätester Start 03:30").wait_for()
