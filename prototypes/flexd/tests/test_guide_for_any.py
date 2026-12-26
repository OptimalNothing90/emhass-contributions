"""Whoever follows the guide for any automation word by word gets what it says."""

import argparse
import asyncio
import re

import pytest

from flexd.transports.mqtt_bridge import MqttBridge
from tests import any_automation
from tests.house import served
from tests.test_q1_review import Broker


def test_every_example_does_what_the_guide_says(tmp_path):
    """The broker is a stand-in here; tests/e2e/clients/run_any_automation.py has a real
    one."""
    house, broker = any_automation.the_house(tmp_path), Broker()
    bridge = MqttBridge(client=broker, base_topic="flexd", actions=house.actions)
    options = argparse.ArgumentParser(add_help=False)
    for name in "htm":
        options.add_argument(f"-{name}", dest=name)

    def publish(args):
        said = options.parse_args(args)
        asyncio.run(bridge.handle_message(said.t, said.m))
        assert not [t for _, t, _ in broker.log if t.endswith("/error")]
        asyncio.run(bridge.send_devices())

    with served(house) as flexd:
        ran = any_automation.run(flexd, publish, broker.kept.get)
    assert ran == {"curl": 11, "mosquitto_pub": 4}


@pytest.mark.parametrize("step", ["Announce", "Report", "Finished"])
def test_each_step_is_there_for_every_door(step):
    text = any_automation.GUIDE.read_text("utf-8")
    part = re.split(r"^## ", text.split(f"\n## {step}\n")[1], flags=re.M)[0]
    for door in ("/api/v1/devices/", "/simple/devices/", "mosquitto_pub"):
        assert door in part
