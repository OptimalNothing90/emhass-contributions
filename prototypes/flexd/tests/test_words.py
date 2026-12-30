"""What flexd says to people, in English and in German: messages, and the files for Home
Assistant and Node-RED."""

import asyncio
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from flexd.config import FlexdConfig
from flexd.household import ANSWERS
from flexd.transports.mqtt_bridge import MqttBridge
from flexd.words import TEXT, Words
from tests.client_words import CLIENTS, FILES, shown, written
from tests.house import SEVEN, House, served
from tests.test_mqtt_bridge import FakePublisher
from tests.test_page import browser, client, visit  # noqa: F401

WASHER = {"type": "washing-machine", "id": "washer"}
DRYER = {"type": "dryer", "id": "dryer"}
BY_HAND = {"type": "dishwasher", "id": "dishes", "delay": "none"}


def told(house):
    """What somebody reads, the same over every door that hands it on."""
    web, broker = client(house), FakePublisher()
    bridge = MqttBridge(client=broker, actions=house.actions, base_topic="flexd")
    with ThreadPoolExecutor() as pool:  # Playwright has a loop in this thread
        pool.submit(lambda: asyncio.run(bridge.send_messages())).result()
    ((topic, payload, retain),) = broker.published
    assert (topic, retain) == ("flexd/plan/messages", True)
    (said,) = json.loads(payload)
    assert web.get("/api/v1/messages").json() == [said]
    assert web.get("/api/v1/messages/news?client=phone").json()["new"] == [said]
    return said["title"], said["text"], [a["label"] for a in said["answers"]]


def washed(path, language, *others, load=None, known=True):
    house = House(path, [WASHER, *others], **language)
    then = {"then": others[0]["id"]} if others else {}
    house.actions.announce("washer", source="page", load=load, **then)
    house.actions.running("washer", source="page")
    house.now += timedelta(hours=3, minutes=30)
    if known:
        house.actions.done("washer")
    house.now += timedelta(hours=1)
    return house


ENGLISH, GERMAN = {}, {"language": "de"}  # nothing said is English


@pytest.mark.parametrize(
    "language, expected",
    [
        (ENGLISH, ("washer", "Washing is done since 10:30. Please take it out.", ["Taken out", "In 20 min"])),
        (GERMAN, ("Waschmaschine", "Wäsche: fertig seit 10:30 Uhr. Bitte ausräumen.", ["Ausgeräumt", "In 20 min"])),
    ],
)  # fmt: skip
def test_washing_is_done(tmp_path, language, expected):
    house = washed(tmp_path, language)
    assert told(house) == expected


@pytest.mark.parametrize(
    "language, expected",
    [
        (ENGLISH, ("washer", "towels should be done since 10:30. Next: dryer.", ["Moved over, I have started dryer", "Taken out", "In 20 min"])),
        (GERMAN, ("Waschmaschine", "towels: müsste fertig sein seit 10:30 Uhr. Danach: Trockner.", ["Umgeladen, Trockner gestartet", "Ausgeräumt", "In 20 min"])),
    ],
)  # fmt: skip
def test_washing_and_then_the_dryer(tmp_path, language, expected):
    assert (
        told(washed(tmp_path, language, DRYER, load="towels", known=False)) == expected
    )


@pytest.mark.parametrize(
    "language, program, expected",
    [
        (ENGLISH, "quick", ("dishes", "Please start it now (plates, quick).", ["It runs already, I started it", "Cancel this load"])),
        (GERMAN, "quick", ("Geschirrspüler", "Bitte jetzt starten (plates, Kurz).", ["Läuft schon, habe ich gestartet", "Diese Ladung streichen"])),
        (GERMAN, "eco", ("Geschirrspüler", "Bitte jetzt starten (plates, eco).", ["Läuft schon, habe ich gestartet", "Diese Ladung streichen"])),
    ],
)  # fmt: skip
def test_start_it_now(tmp_path, language, program, expected):
    house = House(tmp_path, [BY_HAND], **language)
    house.actions.announce("dishes", source="page", program=program, load="plates")
    house.actions.set_start("dishes", "now")
    assert told(house) == expected


@pytest.mark.parametrize(
    "language, text",
    [
        (ENGLISH, "flexd has found no time for it. Please decide yourself when it starts, at the latest Tue 02:30."),
        (GERMAN, "flexd hat keine Zeit dafür gefunden. Bitte entscheide selbst, wann es startet, spätestens Di 02:30 Uhr."),
    ],
)  # fmt: skip
def test_no_time(tmp_path, language, text):
    house = House(tmp_path, [WASHER | {"attended": "no"}], **language)
    ready = "2026-07-07T06:00:00+02:00"
    house.actions.announce("washer", source="page", take=True, ready_by=ready)
    house.now += timedelta(minutes=20)
    assert told(house)[1] == text


@pytest.mark.parametrize(
    "language, text",
    [
        (ENGLISH, "EMHASS cannot be reached, so there are no new plans. Check that EMHASS is running and that emhass_url is its address."),
        (GERMAN, "EMHASS ist nicht erreichbar, deshalb gibt es keine neuen Pläne. Prüfe, ob EMHASS läuft und ob emhass_url seine Adresse ist."),
    ],
)  # fmt: skip
def test_a_fault_for_the_keeper(tmp_path, language, text):
    house = House(tmp_path, [], **language)
    house.scheduler.last_result = "down"
    house.actions.tick()
    house.now += timedelta(hours=1, minutes=1)
    assert told(house) == ("flexd", text, [])


MADE_UP = {
    "90min-900wh": "1 h 30 min mit 0,9 kWh",
    "120min-1300wh--2": "2 h mit 1,3 kWh (2)",
    "45min-300wh": "45 min mit 0,3 kWh",
    "90min-800wh-mine": "90min-800wh-mine",  # somebody's own
    "quick": "Kurz",
    "classic": "classic",
}


def test_a_program_has_one_name_on_the_phone_and_the_page(browser, tmp_path):  # noqa: F811
    assert [Words("de").program(name) for name in MADE_UP] == [*MADE_UP.values()]
    assert [Words().program(name) for name in MADE_UP] == [*MADE_UP]
    with visit(browser, House(tmp_path, []), language="de") as page:
        called = "names => import('./page/page.js').then((m) => names.map(m.called))"
        assert page.evaluate(called, [*MADE_UP]) == [*MADE_UP.values()]


def test_two_machines_of_a_kind_without_names(tmp_path):
    two = [
        DRYER,
        DRYER | {"id": "dryer-2"},
        WASHER,
        WASHER | {"id": "b", "name": "Bosch"},
    ]
    names = House(tmp_path, two, language="de").devices.catalog.names()
    assert names == {
        "dryer": "Trockner (dryer)",
        "dryer-2": "Trockner (dryer-2)",
        "washer": "Waschmaschine",
        "b": "Bosch",
    }


def test_the_setting(tmp_path):
    assert FlexdConfig().language == "en"
    with pytest.raises(ValueError, match="language"):
        House(tmp_path, [], language="fr")


def test_every_answer_has_words():
    for words in map(Words, TEXT):
        assert all(words(*said, "") for said in ANSWERS.values())


# -- the files that people copy ------------------------------------------------------------


@pytest.mark.parametrize("name", FILES)
def test_a_file_has_the_texts_of_flexd(name):
    """When this fails: python -m tests.client_words"""
    assert len(FILES) == 6
    assert (CLIENTS / name).read_text("utf-8") == written(name)


@pytest.mark.parametrize("name", [n for n in FILES if n.endswith(".yaml")])
def test_nothing_in_a_message_is_written_beside_them(name):
    text = shown(name)
    said = re.findall(r"(?:message|title): (?!>-)(.+)", text)
    said += re.findall(r"message: >-\n((?: {12,}.*\n)+)", text)
    assert said
    for part in said:
        left = re.sub(r"\{\{.*?\}\}|\{%.*?%\}", "", part, flags=re.S)
        assert not re.search(r"[A-Za-z]{2}", left.split("data:")[0]), part


def test_both_languages_have_the_same_places():
    for key, english in TEXT["en"].items():
        places = set(re.findall(r"\{\d\}", TEXT["de"][key]))
        assert places <= set(re.findall(r"\{\d\}", english)), key


def test_a_day_of_the_week(tmp_path):
    late = SEVEN - timedelta(days=1)
    assert Words("de").at(late, SEVEN) == "So 07:00 Uhr"
    assert Words().at(late, SEVEN) == "Sun 07:00"
    assert Words().at(SEVEN, SEVEN) == "07:00"


def test_what_a_car_gets_later():
    """A text of the page that has nothing to do with messages."""
    assert TEXT["en"]["later"].startswith("Another {0} are needed")
    assert TEXT["de"]["later"].startswith("Weitere {0} sind")


def test_the_page_waits_for_its_texts(browser, tmp_path):  # noqa: F811
    with served(House(tmp_path, [WASHER])) as address:
        page = browser.new_page(locale="de")
        page.clock.install()
        page.route("**/text.json", lambda r: r.fulfill(status=502, body="<html>"))
        page.goto(address)
        page.get_by_text("flexd antwortet nicht").wait_for()
        page.unroute("**/text.json")
        page.clock.fast_forward(6000)
        page.get_by_role("heading", name="Waschmaschine").wait_for()
        assert page.locator("#message").inner_text() == ""
        page.close()
