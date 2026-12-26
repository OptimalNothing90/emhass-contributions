"""Machines that appear in a real Home Assistant by themselves, through a real broker with
the rules of the bundled one: from an empty installation to the first message, renamed,
everything started again, removed. About eight minutes.

    python tests/e2e/clients/run_discovery.py [de]
"""

import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import yaml

sys.path.insert(0, str(Path(__file__).parent))
from run_home_assistant import HERE, HomeAssistant
from stand import (
    HOST,
    LANGUAGE,
    ROOT,
    House,
    container,
    logs,
    say,
    stand_in,
    wait_for,
    words,
)

BROKER, BROKER_PORT = "flexd-stand-broker", 18884
SECRETS = {"flexd": "stand-in-for-flexd", "client": "stand-in-for-clients"}
BREAD = {
    "name": "Bread maker",
    "programs": [
        {"id": "white", "profile_w": [1000], "step_min": 1},
        {"id": "dough", "profile_w": [300], "step_min": 1},
    ],
}
ENTITIES = {
    "button.flexd_bread_loaded",
    "button.flexd_bread_set",
    "button.flexd_bread_running",
    "button.flexd_bread_cancel",
    "select.flexd_bread_program",
    "sensor.flexd_bread_state",
    "sensor.flexd_bread_recommended_program",
    "sensor.flexd_bread_best_start",
    "sensor.flexd_bread_latest_start",
    "sensor.flexd_bread_ready",
    "binary_sensor.flexd_bread_start_now",
}
SIGNAL = "binary_sensor.flexd_bread_start_now"


def filled(form: list[dict], given: dict) -> dict:
    """What somebody sends who enters `given` and leaves the rest as it is."""
    out = {}
    for f in form:
        if f.get("type") == "expandable":
            out[f["name"]] = filled(f["schema"], given)
        elif f["name"] in given or "default" in f:
            out[f["name"]] = given.get(f["name"], f.get("default"))
        elif f["required"]:
            choices = f["selector"].get("select", {}).get("options")
            out[f["name"]] = choices[0] if choices else False
    return out


def broker():
    """As docker-compose.yml starts it, with its rules."""
    bundle = yaml.safe_load((ROOT / "docker-compose.yml").read_text("utf-8"))
    service = bundle["services"]["mosquitto"]
    command = service["command"][0].replace("$$", "$")
    config = ROOT / "mosquitto"
    return container(
        BROKER,
        *("-p", f"127.0.0.1:{BROKER_PORT}:1883"),
        *("-v", f"{config}/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro"),
        *("-v", f"{config}/acl:/mosquitto/config/acl:ro"),
        *("-e", f"FLEXD_MQTT_PASSWORD={SECRETS['flexd']}"),
        *("-e", f"FLEXD_MQTT_CLIENT_PASSWORD={SECRETS['client']}"),
        *("--entrypoint", "/bin/sh", service["image"], "-c", command),
    )


class Assistant(HomeAssistant):
    """An empty one, with a phone that is a stand-in."""

    name = "flexd-stand-ha-mqtt"

    def configure(self, folder: Path, flexd: str) -> None:
        super().configure(folder, flexd)
        text = (HERE / "configuration.yaml").read_text("utf-8")
        # nothing of the way over REST
        kept = [x for x in text.splitlines() if not x.startswith("rest_command")]
        kept += ["config:", ""]  # what the settings of its page go through
        (folder / "configuration.yaml").write_text("\n".join(kept), "utf-8")

    def state(self, entity: str) -> str | None:
        answer = self.http.get(f"/api/states/{entity}")
        return answer.json()["state"] if answer.is_success else None

    def set_state(self, entity: str, state: str, **attributes) -> None:
        body = {"state": state, "attributes": attributes}
        self.http.post(f"/api/states/{entity}", json=body).raise_for_status()

    def of_flexd(self, name: str = "bread") -> dict[str, str]:
        every = self.http.get("/api/states").json()
        mine = f".flexd_{name}_"
        return {s["entity_id"]: s["state"] for s in every if mine in s["entity_id"]}

    def add_the_broker(self) -> None:
        """Settings, Devices & services, Add integration, MQTT."""
        flow = "/api/config/config_entries/flow"
        begin = lambda: self.http.post(flow, json={"handler": "mqtt"})  # noqa: E731
        step = wait_for("MQTT can be added", lambda: begin().raise_for_status().json())
        given = {"broker": HOST, "port": BROKER_PORT}
        given |= {"username": "client", "password": SECRETS["client"]}
        while step["type"] in ("form", "menu"):
            if step["type"] == "menu":
                given_now = {"next_step_id": "broker"}
            else:
                assert not step["errors"], step
                given_now = filled(step["data_schema"], given)
            path = f"{flow}/{step['flow_id']}"
            answer = self.http.post(path, json=given_now)
            assert answer.is_success, (step, given_now, answer.text)
            step = answer.json()
        assert step["type"] == "create_entry", step

    def add_automation(self, name: str, blueprint: str, **given) -> None:
        body = {
            "alias": name,
            "use_blueprint": {"path": f"flexd/{blueprint}.yaml", "input": given},
        }
        path = f"/api/config/automation/config/{name}"
        self.http.post(path, json=body).raise_for_status()
        on = lambda: self.state(f"automation.{name}") == "on"  # noqa: E731
        wait_for(f"the automation {name}", on)


def main() -> None:
    folder = Path(tempfile.mkdtemp(prefix="flexd-client-"))
    mqtt = {"enabled": True, "host": "127.0.0.1", "port": BROKER_PORT}
    mqtt |= {"password": SECRETS["flexd"]}
    house = House(
        Path(tempfile.mkdtemp(prefix="flexd-stand-")),
        [],
        timestep_min=1,
        horizon_steps=60,
        stale_after_cycles=10,
        at_home=["00:00-00:00"],
        language=LANGUAGE,
        mqtt=mqtt,
    )
    ha = Assistant()
    ha.configure(folder, "")
    ports = ("-p", f"127.0.0.1:{ha.port}:{ha.inside}")
    with broker(), container(ha.name, *ports, "-v", f"{folder}:/config", ha.image):
        try:
            scenarios(house, ha)
        except BaseException:
            print(logs(ha.name)[-6000:], logs(BROKER)[-2000:])
            raise
        allowed = (
            "mqtt",
            "standin",
            "home_connect does not generate",
        )  # it says when the broker is away
        wrong = [e for e in ha.errors(logs(ha.name)) if not any(a in e for a in allowed)]  # fmt: skip
        if wrong:
            raise SystemExit("FAIL: errors in the log\n" + "\n".join(wrong))
    print(f"{ha.name} OK")


class Flexd:
    def __init__(self, house: House):
        self.house = house
        self.start()

    def start(self) -> None:
        self._served = stand_in.served(self.house, cycles=True)
        self.address = self._served.__enter__()

    def stop(self) -> None:
        self._served.__exit__(None, None, None)

    def start_again(self) -> None:
        self.house.restart()
        self.start()


def scenarios(house: House, ha: Assistant) -> None:
    flexd = Flexd(house)

    def device(id: str, **more) -> None:
        body = BREAD | more
        httpx.put(f"{flexd.address}/api/v1/devices/{id}", json=body).raise_for_status()

    def press(what: str, name: str = "bread") -> None:
        say(f"  press: {what}")
        ha.call("button.press", entity_id=f"button.flexd_{name}_{what}")

    def shows(entity: str, value: str, seconds: float = 30) -> None:
        wait_for(f"{entity}: {value}", lambda: ha.state(entity) == value, seconds)

    def known(state: str, name: str = "bread", seconds: float = 30) -> None:
        def look():
            need = house.view_of(name)
            return need and need["state"] == state

        wait_for(f"flexd: {name} {state}", look, seconds)

    def friendly() -> str:
        return ha.template("{{ state_attr('%s', 'friendly_name') }}" % SIGNAL)

    say("1. from an empty Home Assistant: the broker, one blueprint, the phone")
    ha.log_in()
    ha.add_the_broker()
    ha.add_automation("messages", "flexd_messages")

    say("2. a machine of a free kind, made over REST")
    device("bread")
    wait_for("its entities", lambda: ha.of_flexd().keys() == ENTITIES, 60)
    # each is there a moment before it hears that flexd is online
    wait_for("its states", lambda: "unavailable" not in ha.of_flexd().values(), 30)
    say(f"  {sorted(ha.of_flexd().items())}")
    assert friendly().startswith("Bread maker")
    unknown = {k for k, v in ha.of_flexd().items() if v == "unknown"}
    assert {f"sensor.flexd_bread_{k}" for k in ("best_start", "latest_start", "ready", "recommended_program")} <= unknown  # fmt: skip

    say("3. loaded by a press, the signal, the first message")
    at = house.cheap_in(3)
    ha.call("select.select_option", entity_id="select.flexd_bread_program", option="dough")  # fmt: skip
    shows("select.flexd_bread_program", "dough")
    press("loaded")
    known("open")
    shows("sensor.flexd_bread_state", words("open"))
    best = lambda: ha.state("sensor.flexd_bread_best_start") or ""  # noqa: E731
    wait_for("the best start", lambda: best()[:16] == f"{at:%Y-%m-%dT%H:%M}")
    say(f"  best start {best()}, {ha.state('sensor.flexd_bread_recommended_program')}")
    assert ha.state(SIGNAL) == "off"
    shows(SIGNAL, "on", 240)
    off = (datetime.now(UTC) - at).total_seconds()
    say(f"  start now: on, {off:.0f} s after the planned start")
    assert -1 <= off <= 20, off
    shown = ha.message(words("start_yourself").strip("()."))
    say(f"  phone: {shown['title']}: {shown['message']}")
    assert "dough" in shown["message"]
    ha.tap(shown, words("it_runs"))
    known("running")
    shows(SIGNAL, "off")
    shows("sensor.flexd_bread_state", words("running"))

    say("4. another name")
    entities = ha.of_flexd().keys()
    device("bread", name="{{ 1 + 1 }} Brotkasten")
    wait_for("the new name", lambda: friendly().startswith("{{ 1 + 1 }} Brotkasten"))
    assert ha.of_flexd().keys() == entities
    known("probably-done", seconds=150)
    house.report("done", "bread")
    shows("sensor.flexd_bread_state", words("done"), 90)

    say("5. everything starts again")
    same = lambda: ha.of_flexd() == before  # noqa: E731
    before = ha.of_flexd()
    subprocess.run(["docker", "restart", BROKER], check=True, capture_output=True)
    time.sleep(3)
    wait_for("the same after the broker", same, 120)
    say("  the broker: the same")
    subprocess.run(["docker", "restart", ha.name], check=True, capture_output=True)
    wait_for("the same after Home Assistant", same, 240)
    say("  Home Assistant: the same")
    flexd.stop()
    shows(SIGNAL, "unavailable")
    say("  flexd is stopped: the signal is not on")
    flexd.start_again()
    wait_for("the same after flexd", same, 60)
    say("  flexd: the same")

    say("6. the signal goes off when flexd is stopped")
    house.cheap_in(0)
    press("loaded")
    shows(SIGNAL, "on", 120)
    flexd.stop()
    wait_for("not on", lambda: ha.state(SIGNAL) != "on", 20)
    flexd.start_again()
    wait_for("flexd is back", lambda: ha.state(SIGNAL) not in (None, "unavailable"), 60)
    press("cancel")
    known("cancelled")

    say("7. started at the machine, and nobody has announced anything")
    ha.set_state("sensor.oven", "idle")
    ha.set_state("sensor.oven_program", "Kneten")
    ha.set_state("sensor.kettle", "0", unit_of_measurement="kW")
    of = ha.template("{{ device_id('%s') }}" % SIGNAL)
    ha.add_automation(
        "by_state",
        "flexd_started",
        machine=of,
        entity="sensor.oven",
        program_entity="sensor.oven_program",
        program_names={"Kneten": "dough"},
    )
    ha.set_state("sensor.oven", "run")
    known("running")
    assert house.view_of("bread")["program"] == "dough"
    ha.set_state("sensor.oven", "pause")
    ha.set_state("sensor.oven", "run")
    ha.set_state("sensor.oven", "unavailable")
    ha.set_state("sensor.oven", "error")  # no end that anybody has seen
    time.sleep(3)
    known("running")
    ha.set_state("sensor.oven", "run")
    ha.set_state("sensor.oven", "finished")
    known("done")
    say("  from a state, with its program")
    device("kettle", name="Kettle", programs=BREAD["programs"][:1])
    wait_for("the kettle", lambda: ha.of_flexd("kettle"), 60)
    of = ha.template("{{ device_id('binary_sensor.flexd_kettle_start_now') }}")
    ha.add_automation("by_power", "flexd_started", machine=of, entity="sensor.kettle")
    for k in range(8):  # what a sensor does, some watts up and down
        ha.set_state("sensor.kettle", str(2 + k / 100), unit_of_measurement="kW")
        time.sleep(10)
    known("running", "kettle", 60)
    say(f"  from its power: since {house.view_of('kettle')['actual_start']}")

    say("8. removed, and nothing is left")
    house.report("cancel", "kettle")
    for name in ("bread", "kettle"):
        path = f"{flexd.address}/api/v1/devices/{name}"
        httpx.delete(path).raise_for_status()
        wait_for(f"{name} is gone", lambda: not ha.of_flexd(name), 60)
        gone = ha.template("{{ device_id('binary_sensor.flexd_%s_start_now') }}" % name)
        assert gone == "None", gone
    wait_for("the broker is empty", lambda: not left(), 60)
    flexd.stop()


def left() -> list[str]:
    """Topics of machines the broker still keeps."""
    secret = SECRETS["client"]
    command = f"mosquitto_sub -u client -P {secret} -t '#' -W 3 -F '%r %t'"
    said = subprocess.run(
        ["docker", "exec", BROKER, "sh", "-c", command],
        capture_output=True,
        encoding="utf-8",
    ).stdout
    topics = [x[2:] for x in said.splitlines() if x.startswith("1 ")]
    return [t for t in topics if "bread" in t or "kettle" in t]


if __name__ == "__main__":
    main()
