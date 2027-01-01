"""What the plan says for the house (flexd/plan/house/...) through a broker that hangs up, in real
time, against a real EMHASS and a real Mosquitto (release gate, not pytest; about 20 minutes).

An automation with a battery, the sun and two loads asks through /emhass. Then, without a new
plan: the broker is away while a step ends; flexd is killed and comes back; nobody asks any more.
What a client reads that has just connected is compared with EMHASS's own plan.

  python tests/e2e/check_house_values.py 3.1.1      # or 5; needs Docker
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import paho.mqtt.client as paho

HERE = Path(__file__).parent
STEP = timedelta(minutes=5)
N = 48
TOKEN = "house-values-token-0123456789"
SIGNED_IN = {"Authorization": f"Bearer {TOKEN}"}
COLUMNS = {
    "battery_w": ("P_batt", 1),
    "sun_w": ("P_PV", 1),
    "house_w": ("P_Load", 1),
    "grid_w": ("P_grid", 1),
    "load_0_w": ("P_deferrable0", 1),
    "load_1_w": ("P_deferrable1", 1),
    "charge_pct": ("SOC_opt", 100),
}


def docker(*args: str) -> str:
    env = os.environ | {"MSYS_NO_PATHCONV": "1"}
    done = subprocess.run(["docker", *args], capture_output=True, text=True, env=env)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def until(true, seconds: float, what: str):
    end = time.monotonic() + seconds
    while not (found := true()):
        assert time.monotonic() < end, f"not within {seconds:.0f} s: {what}"
        time.sleep(0.5)
    return found


class Stand:
    """EMHASS, a broker and flexd, each in a container, as in a house."""

    def __init__(self, folder: Path, protocol: str):
        self.folder, self.protocol = folder, protocol
        at = 1 if protocol == "5" else 0  # both can run at once
        self.net, self.image = f"flexd-hv{at}", f"flexd-hv{at}:check"
        self.broker, self.flexd_name = f"{self.net}-broker", f"{self.net}-flexd"
        self.port = 18850 + at
        self.emhass = f"http://127.0.0.1:{15110 + at}"
        self.flexd = f"http://127.0.0.1:{18330 + at}"

    def run(self, name: str, image: str, port: str, file: str, to: str, *env: str):
        docker(
            *("run", "-d", "--name", f"{self.net}-{name}", "--network", self.net),
            *("--network-alias", name, "-p", f"127.0.0.1:{port}"),
            *("-v", f"{self.folder.as_posix()}/{file}:{to}:ro"),
            *(part for one in env for part in ("-e", one)),
            image,
        )

    def up(self) -> None:
        config = json.loads((HERE / "one-address/config.json").read_text("utf-8"))
        config["optimization_time_step"] = STEP.seconds // 60
        (self.folder / "config.json").write_text(json.dumps(config), "utf-8")
        broker = "listener 1883\nallow_anonymous true\npersistence true\n"
        broker += "persistence_location /mosquitto/data/\n"
        (self.folder / "mosquitto.conf").write_text(broker, "utf-8")
        text = "emhass_url: http://emhass:5000\ntimezone: Europe/Berlin\n"
        text += "fixed_load_names: [Heating, Hot water]\n"
        text += f"mqtt: {{enabled: true, host: broker, protocol: '{self.protocol}'}}\n"
        (self.folder / "flexd.yaml").write_text(text, "utf-8")
        docker("build", "-q", "-t", self.image, str(HERE.parents[1]))
        docker("network", "create", self.net)
        self.run(
            *("emhass", "ghcr.io/davidusb-geek/emhass:v0.21.0"),
            *(f"{self.emhass.split(':')[-1]}:5000", "config.json"),
            *("/share/config.json", "SUPERVISOR_TOKEN=", f"EMHASS_API_TOKEN={TOKEN}"),
        )
        self.run(
            *("broker", "eclipse-mosquitto:2", f"{self.port}:1883"),
            *("mosquitto.conf", "/mosquitto/config/mosquitto.conf"),
        )
        until(lambda: self.answers(f"{self.emhass}/get-config"), 90, "EMHASS")
        self.run(
            *("flexd", self.image, f"{self.flexd.split(':')[-1]}:8321", "flexd.yaml"),
            *("/config/flexd.yaml", "FLEXD_CONFIG=/config/flexd.yaml"),
            *(f"FLEXD_EMHASS_TOKEN={TOKEN}",),
        )
        until(lambda: self.answers(f"{self.flexd}/healthz"), 60, "flexd")

    def down(self) -> None:
        for name in ("flexd", "broker", "emhass"):
            name = f"{self.net}-{name}"
            subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)
        subprocess.run(["docker", "network", "rm", self.net], capture_output=True)
        subprocess.run(["docker", "rmi", self.image], capture_output=True)

    @staticmethod
    def answers(url: str) -> bool:
        try:
            return httpx.get(url, headers=SIGNED_IN, timeout=5).is_success
        except httpx.HTTPError:
            return False

    def ask(self) -> None:
        """The automation: every step of its lists is another one."""
        body = {
            "method_ts_round": "first",
            "prediction_horizon": N,
            "pv_power_forecast": [900 + 130 * (k % 7) for k in range(N)],
            "load_power_forecast": [300 + 11 * k for k in range(N)],
            "load_cost_forecast": [0.2 + 0.01 * (k * 7 % 13) for k in range(N)],
            "prod_price_forecast": [0.08] * N,
            "outdoor_temperature_forecast": [4.0] * N,
            "soc_init": 0.4,
            "operating_hours_of_each_deferrable_load": [1, 0.5],
            "def_load_config": [{}, {}],
        }
        answer = httpx.post(
            f"{self.flexd}/emhass/action/naive-mpc-optim",
            json=body,
            headers=SIGNED_IN,
            timeout=180,
        )
        assert answer.status_code == 200, answer.text

    def planned(self) -> dict[str, int]:
        """EMHASS's own plan for now."""
        url = f"{self.emhass}/api/v1/plan"
        rows = httpx.get(url, headers=SIGNED_IN, timeout=10).json()["plan"]
        now = datetime.now(UTC)
        (row,) = [
            r
            for r in rows
            if timedelta(0) <= now - datetime.fromisoformat(r["timestamp"]) < STEP
        ]
        return {k: round(by * row[column]) for k, (column, by) in COLUMNS.items()}

    def over_http(self) -> dict[str, int]:
        text = httpx.get(f"{self.flexd}/simple/house/values", timeout=10).text
        return {k: int(v) for k, v in (line.split("=") for line in text.split())}

    def over_mqtt(self) -> dict[str, str]:
        """What somebody gets who connects now."""
        found: dict[str, str] = {}
        client = paho.Client(paho.CallbackAPIVersion.VERSION2)
        client.on_connect = lambda c, *_: c.subscribe("flexd/#")
        client.on_message = lambda c, _, m: found.update({m.topic: m.payload.decode()})
        client.connect("127.0.0.1", self.port)
        client.loop_start()
        time.sleep(1.5)
        client.loop_stop()
        client.disconnect()
        house = {
            k.removeprefix("flexd/plan/house/"): v
            for k, v in found.items()
            if k.startswith("flexd/plan/house/")
        }
        return house | {"availability": found.get("flexd/availability", "")}

    def check(self, what: str) -> None:
        """All three say what EMHASS has planned for this step."""
        plan, http, mqtt = self.planned(), self.over_http(), self.over_mqtt()
        assert mqtt.pop("availability") == "online", what
        assert http.pop("valid") == 1 and mqtt.pop("valid") == "1", (what, http, mqtt)
        until_then = datetime.fromisoformat(mqtt.pop("valid_until"))
        left = (until_then - datetime.now(UTC)).total_seconds()
        assert abs(http.pop("valid_for_s") - left) < 5, what
        assert http == plan, (what, http, plan)
        assert {k: int(v) for k, v in mqtt.items()} == plan, (what, mqtt, plan)
        print(f"{datetime.now():%H:%M:%S} {what}: {plan}", flush=True)


def seconds_to_the_next_step() -> float:
    return STEP.total_seconds() - time.time() % STEP.total_seconds()


def main(protocol: str) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        stand = Stand(Path(tmp), protocol)
        try:
            run(stand)
        except BaseException:
            subprocess.run(["docker", "logs", "--tail", "40", stand.flexd_name])
            raise
        finally:
            stand.down()
    print(f"HOUSE VALUES OK over MQTT {protocol}")


def run(stand: Stand) -> None:
    broker, flexd = stand.broker, stand.flexd_name
    stand.up()
    until(lambda: stand.over_mqtt()["availability"] == "online", 30, "the broker")
    assert stand.over_mqtt()["valid"] == "0"
    if seconds_to_the_next_step() < 60:
        time.sleep(seconds_to_the_next_step() + 1)
    stand.ask()
    time.sleep(1)
    stand.check("a new plan")
    for _ in range(2):
        docker("restart", "-t", "0", broker)
        until(lambda: stand.over_mqtt()["availability"] == "online", 40, "back")
    stand.check("the broker was away for seconds, twice")
    time.sleep(max(0, seconds_to_the_next_step() - 8))
    docker("stop", "-t", "0", broker)
    time.sleep(seconds_to_the_next_step() + 5)
    docker("start", broker)
    until(lambda: stand.over_mqtt()["availability"] == "online", 40, "back")
    stand.check("a step has ended meanwhile")
    stand.ask()
    time.sleep(1)
    stand.check("the next plan")
    docker("kill", flexd)
    until(lambda: stand.over_mqtt()["availability"] == "offline", 90, "the last will")
    docker("start", flexd)
    until(lambda: stand.over_mqtt()["availability"] == "online", 40, "back")
    stand.check("flexd was killed")
    time.sleep(seconds_to_the_next_step() + 1)
    stand.check("the timer at the end of the step")
    left = stand.over_http()["valid_for_s"]
    print(f"nobody asks any more; {left} s to go", flush=True)
    time.sleep(left + 2)
    http, mqtt = stand.over_http(), stand.over_mqtt()
    assert set(http.values()) == {0} and set(http) > set(COLUMNS), http
    assert mqtt == {"availability": "online", "valid": "0"}, mqtt


if __name__ == "__main__":
    main(*sys.argv[1:])
