"""What the client guides tell people to copy, as far as it needs no other program. The
flows for Home Assistant and Node-RED run in tests/e2e/clients."""

import json
import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from tests.house import ECO, House, device

GUIDES = Path(__file__).parents[1] / "docs" / "clients"


def test_loxone_from_loading_to_finished_and_with_the_door_opened(tmp_path):
    house = House(tmp_path, [device("dishwasher", ECO)])
    web = TestClient(house.flexd.web_app())
    text = (GUIDES / "loxone.md").read_text("utf-8")
    posts = re.findall(r"^POST (/simple/devices/\S+)$", text, re.M)
    gets = re.findall(r"^GET (/simple/devices/\S+)$", text, re.M)

    def panel():
        return {p.rsplit("/", 1)[1]: web.get(p).text for p in gets}

    announce, take, runs, done, cancel = posts
    assert panel() == {
        "state": "none",
        "start_at_in_min": "-1",
        "latest_start_in_min": "-1",
        "start_at": "-",
        "program": "-",
    }
    assert web.post(announce).text == "1"
    assert web.post(take).status_code == 409  # no time yet
    house.cycle()
    shown = panel()
    assert shown["state"] == "open" and int(shown["start_at_in_min"]) > 0
    assert int(shown["latest_start_in_min"]) == 9 * 60  # 18:00 minus two hours
    assert web.post(take).text == "1"
    assert panel() == shown | {"state": "set"}
    assert web.post(runs).text == "1" and panel()["state"] == "running"
    assert web.post(done).text == "1" and panel()["state"] == "done"
    web.post(announce)
    house.cycle()
    web.post(take)
    assert web.post(cancel).text == "1" and panel()["state"] == "cancelled"


@pytest.mark.parametrize("file", sorted((GUIDES / "node-red").glob("*.json")))
def test_node_red_flows_can_be_imported(file):
    nodes = json.loads(file.read_text("utf-8"))
    ids = {n["id"] for n in nodes}
    assert len(ids) == len(nodes)
    for node in nodes:
        assert all(to in ids for wire in node.get("wires", []) for to in wire)
        assert node.get("z", nodes[0]["id"]) == nodes[0]["id"]


def test_both_node_red_flows_talk_to_flexd_alike():
    """They are imported one by one, so each has its own copy."""
    common = set()
    for file in (GUIDES / "node-red").glob("*.json"):
        (code,) = [
            n["func"] for n in json.loads(file.read_text("utf-8")) if "func" in n
        ]
        both = re.findall(r"^function (?:flexd|tell)\(.*?^}$", code, re.M | re.S)
        common.add(tuple(both))
    assert len(common) == 1 and len(both) == 2


@pytest.mark.parametrize("file", sorted((GUIDES / "home-assistant").glob("*.yaml")))
def test_blueprints_use_every_input(file):
    text = file.read_text("utf-8")
    yaml.SafeLoader.add_constructor("!input", lambda loader, node: node.value)
    inputs = yaml.safe_load(text)["blueprint"]["input"]
    assert inputs.keys() == set(re.findall(r"!input (\w+)", text))


def test_no_guide_switches_a_machine():
    """Examples that switch something use a load that may be switched."""
    machines, switching = [], []
    for file in GUIDES.rglob("*.*"):
        text = file.read_text("utf-8")
        assert not re.search(r"smart.?plug|steckdose", text, re.I), file
        first, _, rest = text.partition("## Loads that may be switched at any time")
        machines.append(first)
        switching.append(rest)
    assert not re.search(r"\brelay\b", "".join(machines), re.I)
    assert not re.search("dishwasher|washing|dryer", "".join(switching))
