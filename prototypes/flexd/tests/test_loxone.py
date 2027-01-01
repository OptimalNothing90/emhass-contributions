"""The files for Loxone Config (C2): they are what it exports itself, and every address in them
answers."""

import xml.etree.ElementTree as ET
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from flexd.errors import Invalid
from flexd.transports import loxone
from tests.house import ECO, SEVEN, House, device

NAME = 'Müller & Sohn "Eco" <1>\x07'
TWO = {"programs": [{"id": p, "energy_wh": 900, "duration_min": 60} for p in "ab"]}
# attributes in templates Loxone Config has exported, see flexd.transports.loxone
KNOWN = {
    "VirtualInHttp": "Title Comment Address HintText PollingTime",
    "VirtualInHttpCmd": "Title Comment Check Signed Analog SourceValLow DestValLow "
    "SourceValHigh DestValHigh DefVal MinVal MaxVal Unit HintText",
    "VirtualOut": "Title Comment Address CmdInit HintText CloseAfterSend CmdSep",
    "VirtualOutCmd": "Title Comment CmdOnMethod CmdOffMethod CmdOn CmdOnHTTP CmdOnPost "
    "CmdOff CmdOffHTTP CmdOffPost CmdAnswer HintText Analog Repeat RepeatRate "
    "SourceValHigh DestValHigh",
    "Info": "templateType minVersion",
}


def the_house(path, *machines, **config):
    house = House(path, list(machines or [device("dishwasher", ECO)]), **config)
    return house, TestClient(house.flexd.web_app())


def file(web, kind, name="dishwasher", whose=None, **params):
    params = {"address": "http://192.168.1.5:8321"} | params
    answer = web.get(
        f"/api/v1/{whose or f'devices/{name}'}/loxone/{kind}.xml", params=params
    )
    assert answer.status_code == 200, answer.text
    text = answer.content.decode("utf-8")
    assert text.startswith('\ufeff<?xml version="1.0" encoding="utf-8"?>')
    root = ET.fromstring(text.removeprefix("\ufeff"))
    for element in root.iter():
        assert set(element.attrib) <= set(KNOWN[element.tag].split())
    return root


def shown(web, root, name="dishwasher") -> dict[str, float]:
    """What a Miniserver has after a poll: the number behind each search text."""
    text = web.get(root.get("Address").removeprefix("http://192.168.1.5:8321")).text
    found = {}
    for command in root.iter("VirtualInHttpCmd"):
        look_for = command.get("Check").removesuffix("\\v")
        number = float(text.split(look_for, 1)[1].split("\n")[0])
        assert float(command.get("MinVal")) <= number <= float(command.get("MaxVal"))
        found[look_for.rstrip("=")] = number
    return found


def press(web, root, title, value=None, off=False):
    (command,) = [
        c for c in root.iter("VirtualOutCmd") if c.get("Title").endswith(title)
    ]
    which = "Off" if off else "On"
    path = command.get(f"Cmd{which}").replace("<v>", str(value))
    answer = web.request(command.get(f"Cmd{which}Method"), path)
    assert answer.status_code in (200, 201), answer.text


def test_from_loading_to_finished_with_nothing_but_the_files(tmp_path):
    house, web = the_house(tmp_path, {"id": "m"} | TWO, worth_waiting=100)
    reads, buttons = file(web, "read", "m"), file(web, "press", "m")
    nothing = shown(web, reads)
    assert nothing == {
        **{"start_now": 0, "start_now_for_s": 0, "program": 1, "waiting": 0},
        **{f"{at}_in_min": -1 for at in ("start_at", "latest_start", "ready_at")},
        "running": 0,
    }
    press(web, buttons, "Program", 2)
    press(web, buttons, "Loaded")
    house.cycle()
    now = shown(web, reads)
    assert now["program"] == 2 and now["waiting"] == 1
    assert now["start_now"] == 1 and now["start_now_for_s"] > 0
    press(web, buttons, "It runs already, I started it")
    assert shown(web, reads)["running"] == 1 and shown(web, reads)["start_now"] == 0
    press(web, buttons, "It is finished")
    assert shown(web, reads) == nothing | {"program": 2}


def test_every_command_answers(tmp_path):
    washer = {"id": "w", "type": "washing-machine"}
    house, web = the_house(tmp_path, washer, worth_waiting=100)
    buttons = file(web, "press", "w")
    titles = [c.get("Title").split(": ")[1] for c in buttons.iter("VirtualOutCmd")]
    assert len(titles) == len(set(titles)) == 9
    press(web, buttons, "Loaded")
    house.cycle()
    for title in (
        "I set it",
        "It runs already, I started it",
        "It is finished",
        "Taken out",
        "Loaded",
    ):
        press(web, buttons, title)
    press(web, buttons, "Cancel this load")
    press(web, buttons, "Program", "2.000")
    press(web, buttons, "Program", 0)
    press(web, buttons, "Power (kW)", 1.5)


def test_started_at_the_machine_as_a_signal(tmp_path):
    house, web = the_house(tmp_path)
    buttons = file(web, "press")
    press(web, buttons, "Runs (signal)")
    assert house.view_of("dishwasher")["state"] == "running"
    press(web, buttons, "Runs (signal)", off=True)
    assert house.view_of("dishwasher")["state"] == "done"
    press(web, buttons, "Loaded")
    press(web, buttons, "Runs (signal)", off=True)  # it rests, and that ends nothing
    assert house.view_of("dishwasher")["state"] == "open"


def test_any_name_and_any_language(tmp_path):
    house, web = the_house(tmp_path, language="de")
    house.actions.save_device("m", TWO | {"name": NAME})
    for kind in ("read", "press"):
        root = file(web, kind, "m")
        assert root.get("Title") == 'Müller & Sohn "Eco" <1> (flexd)'
        titles = [c.get("Title") for c in root if c.tag != "Info"]
        assert all(t.startswith('Müller & Sohn "Eco" <1>') for t in titles)
    assert any(t.endswith("Beladen") for t in titles)


def test_a_machine_that_is_only_watched_has_no_plan(tmp_path):
    machine = {"id": "w", "type": "washing-machine", "watch_only": True}
    house, web = the_house(tmp_path, machine)
    assert set(shown(web, file(web, "read", "w"))) == set(loxone.OF_A_WATCHED_ONE)
    commands = list(file(web, "press", "w").iter("VirtualOutCmd"))
    assert [c.get("CmdOn").split("?")[0].split("/")[-1] for c in commands] == [
        *("taken-out", "running", "power")
    ]


def test_what_flexd_does_not_know_is_off_and_no_error(tmp_path):
    _, web = the_house(tmp_path)
    text = web.get("/simple/devices/nothing/values").text
    assert "start_now=0\n" in text and "start_at_in_min=-1\n" in text
    assert web.get("/api/v1/devices/nothing/loxone/read.xml").status_code == 404


def test_no_value_is_found_in_the_name_of_another():
    """An input takes the first place where its text stands."""
    text = "".join(f"{name}=1\n" for name in loxone.VALUES)
    for name in loxone.VALUES:
        first = text.index(f"{name}=")
        assert first == 0 or text[first - 1] == "\n"


def test_off_for_a_plan_that_is_too_old(tmp_path):
    house, web = the_house(tmp_path, {"id": "m"} | TWO, worth_waiting=100)
    reads = file(web, "read", "m")
    house.actions.announce("m", source="page")
    house.cycle()
    assert shown(web, reads)["start_now"] == 1
    held = shown(web, reads)["start_now_for_s"]
    house.now += timedelta(seconds=held)
    assert shown(web, reads)["start_now"] == 0


# -- programs as numbers ---------------------------------------------------------------------


def test_a_program_keeps_its_number(tmp_path):
    house, web = the_house(tmp_path)

    def saved(*names):
        programs = [{"id": n, "energy_wh": 900, "duration_min": 60} for n in names]
        house.actions.save_device("m", {"programs": programs, "any_programs": [*names]})
        return {name: n for n, name in house.devices.catalog.numbered("m").items()}

    first = saved("eco", "quick")
    assert first == {"eco": 1, "quick": 2, "any": 3}
    assert saved("auto", "quick") == {"auto": 4, "quick": 2, "any": 3}
    assert saved("auto", "quick", "eco") == first | {"auto": 4}
    house.actions.remove_device("m")
    again = House(tmp_path, [], now=SEVEN)
    program = {"id": "new", "energy_wh": 900, "duration_min": 60}
    again.actions.save_device("m", {"programs": [program]})
    assert again.devices.catalog.numbered("m") == {5: "new"}
    with pytest.raises(Exception, match="no program 1; it has 5 = new"):
        again.devices.catalog.program_of("m", 1)


@pytest.mark.parametrize(
    "broken", ["{", '{"m": {"a": 1, "b": 1}}', '{"m": {"a": 0}}', "[]"]
)
def test_numbers_nobody_can_read_are_not_given_to_others(tmp_path, broken):
    house = House(tmp_path, [{"id": "m"} | TWO])
    assert house.devices.catalog.numbered("m") == {1: "a", 2: "b", 3: "any"}
    file = house.cfg.data_dir / "program_numbers.json"
    file.write_text(broken, "utf-8")
    again = House(tmp_path, [{"id": "m"} | TWO, {"id": "n"} | TWO])
    now = again.devices.catalog.numbered("m")
    assert [*now.values()] == ["a", "b", "any"] and min(now) > 1000
    with pytest.raises(Invalid, match="no program 1;"):
        again.devices.catalog.program_of("m", 1)
    # nor to another machine that is asked about later
    third = House(tmp_path, [{"id": "m"} | TWO, {"id": "n"} | TWO])
    assert third.devices.catalog.numbered("m") == now
    assert min(third.devices.catalog.numbered("n")) > 1000


def test_a_program_that_runs_and_is_not_there_any_more(tmp_path):
    house, web = the_house(tmp_path)
    house.actions.save_device("m", TWO)
    file(web, "read", "m")
    house.actions.running("m", source="page", program="b")
    one = {"programs": [TWO["programs"][0]]}
    house.actions.save_device("m", one)
    assert "program=2\n" in web.get("/simple/devices/m/values").text


def test_a_number_that_is_none(tmp_path):
    _, web = the_house(tmp_path, {"id": "m"} | TWO)
    where = "/simple/devices/m/program"
    for query in ("", "?program=", "?number=1.6", "?number=2&program=a"):
        assert web.post(where + query).status_code == 400, query
    assert web.post(where + "?number=9").status_code == 422


def test_a_rest_does_not_confirm_a_run_nobody_has_seen(tmp_path):
    """Its own timer was set, it never started, and the signal goes off."""
    house, web = the_house(tmp_path, {"id": "m"} | TWO)
    house.actions.announce("m", source="page")
    house.actions.set_start("m", "09:00")
    house.now += timedelta(hours=4)
    assert house.view_of("m")["state"] == "unconfirmed"
    press(web, file(web, "press", "m"), "Runs (signal)", off=True)
    assert house.view_of("m")["state"] == "unconfirmed"


# -- the address and the token -----------------------------------------------------------------


def test_no_token_unless_somebody_asks_for_it(tmp_path):
    house, web = the_house(tmp_path, api_token="s3cret/+x-and-long-enough")
    signed = {"Authorization": "Bearer s3cret/+x-and-long-enough"}
    where = "/api/v1/devices/dishwasher/loxone/press.xml?address=http://10.0.0.2:8321"
    assert "s3cret" not in web.get(where, headers=signed).text
    wrong = {"Authorization": "Bearer another"}  # reading is open, and it is no token
    assert web.get(where + "&with_token=true", headers=wrong).status_code == 422
    # reading is open here, and must not give the token away
    refused = web.get(where + "&with_token=true")
    assert refused.status_code == 422 and "s3cret" not in refused.text
    text = web.get(where + "&with_token=true", headers=signed).text
    assert "http://flexd:s3cret%2F%2Bx-and-long-enough@10.0.0.2:8321" in text


BAD = ["flexd:8321", "ftp://x", "http://a b", "http://u:p@x", "http://[::1"]
BAD += ["http://a.lan:abc", "http://a.lan:99999", "http://a.lan?x=1"]


@pytest.mark.parametrize("bad", BAD)
def test_an_address_that_is_none(tmp_path, bad):
    _, web = the_house(tmp_path)
    where = "/api/v1/devices/dishwasher/loxone/read.xml"
    assert web.get(where, params={"address": bad}).status_code == 422
