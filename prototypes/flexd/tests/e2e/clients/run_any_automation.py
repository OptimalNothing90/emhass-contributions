"""Every example of docs/clients/any-automation.md against flexd on a real port and a real
broker with the rules of the bundled one. Under a minute.

    python tests/e2e/clients/run_any_automation.py
"""

import subprocess
import tempfile
import time
from pathlib import Path

import run_discovery
from run_discovery import SECRETS, broker
from stand import MINUTE, stand_in, wait_for

from tests import any_automation
from tests.house import served

# its own, beside the stand of Home Assistant
run_discovery.BROKER, run_discovery.BROKER_PORT = "flexd-stand-any", 18885
stand_in.STEP = 15 * MINUTE  # the guide's day is the one of the suite
CLIENT = ("-u", "client", "-P", SECRETS["client"])


def mosquitto(program: str, *args: str) -> str:
    there = ["docker", "exec", run_discovery.BROKER, f"mosquitto_{program}"]
    done = subprocess.run([*there, *args, *CLIENT], capture_output=True, text=True)
    return done.stdout.strip()


def on(name: str) -> str:
    return mosquitto("sub", "-t", name, "-C", "1", "-W", "3")


def publish(args: list[str]) -> None:
    mosquitto("pub", *args)
    time.sleep(1.5)  # for flexd to say what comes of it


def main() -> None:
    mqtt = {"enabled": True, "host": "127.0.0.1", "port": run_discovery.BROKER_PORT}
    mqtt["password"] = SECRETS["flexd"]
    with tempfile.TemporaryDirectory() as folder, broker():
        house = any_automation.the_house(Path(folder) / "flexd", mqtt=mqtt)
        with served(house) as flexd:
            online = lambda: on("flexd/availability") == "online"  # noqa: E731
            wait_for("flexd is on the broker", online)

            ran = any_automation.run(flexd, publish, on)
    print(f"any automation OK: {ran}")


if __name__ == "__main__":
    main()
