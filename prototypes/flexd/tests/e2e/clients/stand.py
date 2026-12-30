"""What the client tests share: flexd, the real one, planning in steps of a minute with the
stand-in for EMHASS from tests/house.py, where the test says which minute is cheap; and
the scenarios every client has to pass, from loading to finished. With `de` as an argument
all of it speaks German.
"""

import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from flexd.words import TEXT  # noqa: E402
from tests import house as stand_in  # noqa: E402

LANGUAGE = sys.argv[1] if len(sys.argv) > 1 else "en"

MINUTE = timedelta(minutes=1)
stand_in.STEP = MINUTE
BASIN = "basin"  # with washing that nobody has taken out
DRYER = "heat-dryer"  # an id with a hyphen, as `washing-machine` has one
# where a container finds the programs on this machine
HOST = "host.docker.internal"


class House(stand_in.House):
    """Lives in the present."""

    now = property(lambda self: datetime.now(UTC), lambda self, value: None)
    cheap: datetime = datetime.now(UTC)

    async def fetch(self, now, first_step_start):
        times = [first_step_start + i * MINUTE for i in range(60)]
        return {
            "pv_power_forecast": [0] * 60,
            "load_power_forecast": [300] * 60,
            "load_cost_forecast": [0.1 if t == self.cheap else 0.3 for t in times],
            "prod_price_forecast": [0.05] * 60,
        }

    def cheap_in(self, minutes: int) -> datetime:
        self.cheap = datetime.now(UTC).replace(second=0, microsecond=0)
        self.cheap += minutes * MINUTE
        return self.cheap


def make_house(*machines: str) -> House:
    devices = [stand_in.device(name, [1000], step_min=1) for name in machines]
    # flexd chooses between two programs of the first one
    programs = {"auto": 3000, "eco": 1000}
    devices[0]["programs"] = [
        {"id": k, "profile_w": [w], "step_min": 1} for k, w in programs.items()
    ]
    path = Path(tempfile.mkdtemp(prefix="flexd-stand-"))
    config = {"timestep_min": 1, "horizon_steps": 60, "stale_after_cycles": 10}
    # somebody is there, whenever this runs
    config["at_home"] = ["00:00-00:00"]
    config["language"] = LANGUAGE
    return House(path, devices, **config)


def words(key: str) -> str:
    """What a message with this text has in any case, or the text of a button."""
    return max(re.split(r"\{\d\}", TEXT[LANGUAGE][key]), key=len).strip()


def say(text: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {text}", flush=True)


def wait_for(what: str, check, seconds: float = 60):
    """The first answer of `check` that is not empty."""
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            if found := check():
                return found
        except (KeyError, OSError, httpx.HTTPError):
            pass
        time.sleep(0.5)
    raise SystemExit(f"FAIL: {what}")


@contextmanager
def container(name: str, *args: str):
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    subprocess.run(
        ["docker", "run", "-d", "--name", name, "--cpus", "4", *args],
        check=True,
        capture_output=True,
    )
    try:
        yield
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def logs(name: str) -> str:
    done = subprocess.run(
        ["docker", "logs", name],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    return done.stdout + done.stderr


def block(guide: str, language: str, containing: str) -> str:
    """The code block of a client guide that contains a text: what people copy is what
    is tested."""
    text = (ROOT / "docs" / "clients" / guide).read_text("utf-8")
    parts = text.split(f"```{language}\n")[1:]
    (found,) = [p.split("```")[0] for p in parts if containing in p.split("```")[0]]
    return found


class Client:
    """What a test needs of the program it runs."""

    name, image, volume = "", "", ""
    port, inside = 0, 0
    silent = "phone_silent"  # when flexd is away
    waits, runs, finished = "delayedstart", "run", "finished"  # the machine's words

    def configure(self, folder: Path, flexd: str) -> None: ...

    def ready(self) -> None: ...

    def hand(self, machine: str, does: str) -> None: ...

    def operation(self, machine: str) -> str: ...

    def loaded(self) -> None:
        """Somebody presses "loaded" for the dryer."""

    def message(self, containing: str) -> dict:
        """A new message on the phone."""

    def tap(self, message: dict, label: str) -> None: ...

    def is_gone(self, need: str) -> bool:
        """The message about this need has disappeared from the phones, where it can."""
        return True

    def errors(self, log: str) -> list[str]: ...


def run(client: Client) -> None:
    house = make_house("dishwasher", "washer", DRYER, BASIN)
    house.devices.catalog.definitions[BASIN].attended = "end"
    folder = Path(tempfile.mkdtemp(prefix="flexd-client-"))
    flexd = stand_in.served(house, cycles=True)
    address = flexd.__enter__().replace("127.0.0.1", HOST)
    ports = ("-p", f"127.0.0.1:{client.port}:{client.inside}")
    volume = ("-v", f"{folder}:{client.volume}")
    client.configure(folder, address)
    with container(client.name, *ports, *volume, client.image):
        try:
            client.ready()
            scenarios(house, client, flexd)
        except BaseException:
            print(logs(client.name)[-6000:])
            raise
        if wrong := client.errors(logs(client.name)):
            raise SystemExit("FAIL: errors in the log\n" + "\n".join(wrong))
    print(f"{client.name} OK")


def scenarios(house: House, client: Client, flexd) -> None:
    def hand(machine: str, does: str) -> None:
        say(f"  by hand: {machine} {does}")
        client.hand(machine, does)

    def message(key: str) -> dict:
        shown = client.message(words(key))
        say(f"  phone: {shown['title']}: {shown['message']}")
        return shown

    def tap(shown: dict, key: str) -> None:
        say(f"  tap: {words(key)}")
        client.tap(shown, words(key))

    def doing(machine: str, word: str, seconds: float = 60) -> None:
        what = f"{machine}: {word}"
        wait_for(what, lambda: client.operation(machine) == word, seconds)

    def known(machine: str, word: str) -> None:
        def state():
            need = house.view_of(machine)
            return need and need["state"] == word

        wait_for(f"flexd: {machine} {word}", state, 20)

    def started_on_time(machine: str, at: datetime) -> None:
        doing(machine, client.runs, 240)
        off = (datetime.now(UTC) - at).total_seconds()
        say(f"  {machine} runs, {off:.0f} s after the planned start")
        assert -31 <= off <= 31, off  # machines count in minutes

    machines = ("dishwasher", "washer")
    say("1. two machines at once, from loading to finished")
    at = house.cheap_in(2)
    for machine in machines:
        hand(machine, "arm")
    for machine in machines:
        doing(machine, client.waits)
        known(machine, "set")
        need = house.view_of(machine)
        say(f"  flexd: {machine} set to {need['start_at']}, {need['program']}")
    assert house.view_of("dishwasher")["program"] == "eco"  # and not the default
    for machine in machines:
        started_on_time(machine, at)
        known(machine, "running")
    for machine in machines:
        doing(machine, client.finished, 90)
        known(machine, "done")
    say("  both finished, flexd knows")

    say("2. washing that nobody has taken out: one message for the household")
    began = datetime.now(UTC) - timedelta(hours=2)
    how = {"source": "page", "now": house.now, "started_at": began}
    need = house.devices.running(BASIN, **how).id
    shown = message("take_out")
    tap(shown, "taken_out")
    wait_for("it is empty", lambda: not house.devices.full(house.now), 20)
    assert not house.actions.messages()
    wait_for("the message is gone", lambda: client.is_gone(need), 20)

    say("3. the door is opened while the machine waits")
    at = house.cheap_in(3)
    for machine in machines:
        hand(machine, "arm")
        doing(machine, client.waits)
        known(machine, "set")
        hand(machine, "open")
        message("phone_disarmed")
        known(machine, "cancelled")
        hand(machine, "close")
    hand("dishwasher", "arm")
    doing("dishwasher", client.waits)
    known("dishwasher", "set")
    say("  armed again, set again")

    say("4. any machine: a message with three answers")
    client.loaded()
    tap(message("phone_set_delay"), "phone_set")
    known(DRYER, "set")
    say(f"  flexd: dryer set to {house.view_of(DRYER)['start_at']}")
    house.report("cancel", DRYER)
    client.loaded()
    tap(message("latest_start"), "phone_i_start")
    shown = message("phone_start_and_tell")
    time.sleep(1)
    known(DRYER, "open")  # asking is not running
    tap(shown, "it_runs")
    known(DRYER, "running")
    client.tap(shown, words("cancel_load"))  # an old button does nothing
    time.sleep(1)
    known(DRYER, "running")
    time.sleep(70)  # both look once a minute whether something runs
    house.report("done", DRYER)
    message("phone_finished")
    client.loaded()
    tap(message("latest_start"), "cancel_load")
    known(DRYER, "cancelled")

    say("5. flexd is stopped after the delay was set")
    flexd.__exit__(None, None, None)
    client.loaded()
    message(client.silent)
    started_on_time("dishwasher", at)
    doing("dishwasher", client.finished, 90)
    say("  the dishwasher ran and finished on its own timer")
