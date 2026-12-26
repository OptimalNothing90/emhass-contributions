"""The examples of docs/clients/any-automation.md, taken out of it and run in their order:
a command, and after it what the reader gets to see."""

import json
import re
import shlex
import subprocess
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

from tests.house import SEVEN, House

GUIDE = Path(__file__).parents[1] / "docs/clients/any-automation.md"


def the_house(path: Path, **config) -> House:
    """What the guide's answers are about: 16:00 on the audit's day."""
    now = SEVEN + timedelta(hours=9)
    house = House(path, [{"type": "dishwasher"}], now=now, **config)
    house.cycle()
    return house


def examples() -> list[tuple[list[str], str]]:
    text = GUIDE.read_text("utf-8")
    blocks = re.findall(r"^```(\w+)\n(.*?)^```$", text, re.M | re.S)
    found = []
    for i, (kind, body) in enumerate(blocks):
        if kind == "bash":
            following = blocks[i + 1] if i + 1 < len(blocks) else ("bash", "")
            answer = "" if following[0] == "bash" else following[1]
            found.append((shlex.split(body.replace("\\\n", " ")), answer))
    return found


def curl(command: list[str], flexd: str, answer: str) -> None:
    """With the reader's own curl."""
    there = [arg.replace("http://localhost:8321", flexd) for arg in command]
    done = subprocess.run([*there, "-s"], capture_output=True, text=True, check=True)
    if not answer.startswith("{"):
        assert done.stdout.strip() == answer.strip(), command
        return
    said, wanted = json.loads(done.stdout), json.loads(answer)
    assert {k: said.get(k) for k in wanted} == wanted, (command, said)


def run(flexd: str, publish: Callable, topic: Callable[[str], str]) -> dict[str, int]:
    """`publish` takes the arguments of mosquitto_pub, `topic` says what is on one."""
    ran = {"curl": 0, "mosquitto_pub": 0}
    for (program, *args), answer in examples():
        ran[program] += 1
        if program == "curl":
            curl([program, *args], flexd, answer)
        else:
            publish(args)
            for line in answer.splitlines():
                name, value = line.split(" ", 1)
                assert topic(name) == value, (args, name)
    return ran
