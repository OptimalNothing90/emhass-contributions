"""Simulated evcc against a recorder or against flexd and EMHASS. No real hardware.

    python tests/e2e/evcc/run.py record             one request per situation
    python tests/e2e/evcc/run.py surplus two ...    scenarios, each in its own containers
    python tests/e2e/evcc/run.py report surplus     the table of a finished run

evcc's slots are 15 minutes of real time, so a scenario takes one to two and a half hours;
several run side by side. Each writes sim-log.csv, summary.md and the logs to out/<name>.
Manual, like test_compose_smoke.sh: needs docker compose, not part of pytest CI.
"""

import csv
import json
import os
import subprocess
import sys
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

HERE = Path(__file__).parent
# a second run beside another one: SIM_RUN=1
RUN = int(os.environ.get("SIM_RUN", "0"))
OUT = Path(os.environ.get("SIM_OUT", HERE / f"out{RUN or ''}")).resolve()
SLOT = 900
TOKEN = "flexd-e2e-api-5b0d2f9e7c314a68"  # test value, no secret

# Everything is counted in slots from the start of the run. `goals` is (percent, slot) per car,
# every car starts at 40 % of 60 kWh; one slot at 11 kW is 4.1 %.
SCENARIOS = {
    # evcc alone would wait for slots 8 and 9: a charger that starts earlier follows EMHASS
    "flexd-killed": {
        "sim": "--cheap 1,3,5,7,20-40 --evcc-cheap 8,9",
        "goals": [(56, 10)],
        "boiler": True,
        "events": [(4.07, "kill", "flexd")],
        "end": 10,
    },
    # 3 kW of surplus, 4.1 kW is the least the charger can do; slot 3 brings less than forecast
    "surplus": {
        "sim": "--cheap 20-40 --pv 0,3400,3400,3400,3400 --pv-real 3=1500",
        "battery": False,
        "goals": [(45, 6)],
        "end": 6,
    },
    # the same sun for a charger that can switch to one phase, and one cheap slot for all three
    "phases": {
        "sim": "--cheap 5,20-40 --pv 0,3400,3400,3400,3400",
        "battery": False,
        "phases": True,
        "goals": [(49, 6)],
        "end": 6,
    },
    # EMHASS has 12 kW, two cars want 22
    "two": {
        "sim": "--cheap 1,3,20-40",
        "goals": [(44, 5), (44, 5)],
        "end": 5,
    },
    "leaves": {
        "sim": "--cheap 1,3,5,20-40",
        "goals": [(48, 8)],
        "events": [(1.5, "set", "car=0&plug=0"), (3.3, "set", "car=0&plug=1")],
        "end": 6,
    },
    # the second car charges at once and leaves no room for the first one in the cheap slot 1
    "now": {
        "limit_w": 12000,
        "sim": "--cheap 1,3,20-40",
        "goals": [(44, 5), None],
        "events": [
            (0.8, "post", "loadpoints/2/mode/now"),
            (2.5, "post", "loadpoints/2/mode/smart"),
        ],
        "end": 5,
    },
}


def evcc_config(battery=True, phases=False, cars=1, limit_w=None) -> str:
    text = (HERE / "evcc.yaml").read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    if not battery:
        del doc["site"]["meters"]["battery"]
        doc["meters"] = [m for m in doc["meters"] if m["name"] != "battery"]
    if phases:
        uri = "http://sim:9000/set?car=0&phases=${phases}"
        doc["chargers"][0] |= {
            "phases1p3p": {"source": "http", "uri": uri},
            "tos": True,
        }
        doc["loadpoints"][0]["phases"] = 0
    if limit_w:  # load management, as the guide wants it for several cars
        doc["circuits"] = [{"name": "main", "maxPower": limit_w, "meter": "grid"}]
        doc["loadpoints"][0]["circuit"] = "main"
    if cars == 2:
        meter = next(m for m in doc["meters"] if m["name"] == "wallbox-meter")
        for kind, first in (
            ("chargers", doc["chargers"][0]),
            ("meters", meter),
            ("vehicles", doc["vehicles"][0]),
            ("loadpoints", doc["loadpoints"][0]),
        ):
            twin = json.dumps(first).replace("cars[0]", "cars[1]")
            twin = json.loads(twin.replace("car=0", "car=1"))
            names = {"name", "title", "charger", "meter", "vehicle"} & twin.keys()
            doc[kind].append(twin | {k: f"{twin[k]}2" for k in names})
    return yaml.safe_dump(doc, sort_keys=False)


class Stack:
    """One set of containers with its own ports and output folder."""

    def __init__(self, name: str, number: int, sim: str = "", flexd=True, **house):
        self.name, self.out = name, OUT / name
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "evcc.yaml").write_text(evcc_config(**house), encoding="utf-8")
        emhass = json.loads((HERE / "emhass-config.json").read_text(encoding="utf-8"))
        emhass["set_use_battery"] = house.get("battery", True)
        config = json.dumps(emhass, indent=2)
        (self.out / "emhass-config.json").write_text(config, encoding="utf-8")
        ports = {"SIM": 19010, "EVCC": 17080, "FLEXD": 18400}
        self.url = {
            k: f"http://127.0.0.1:{p + number + 20 * RUN}" for k, p in ports.items()
        }
        self._env = os.environ | {
            f"{k}_PORT": str(p + number + 20 * RUN) for k, p in ports.items()
        }
        self._env |= {"SIM_OUT": self.out.as_posix(), "SIM_ARGS": sim}
        self._files = ["-p", f"flexd-evcc{RUN or ''}-{name}", "-f", "compose.yml"]
        self.flexd = flexd
        if flexd:
            self._files += ["-f", "compose.flexd.yml"]
            self._env["OPTIMIZER_URI"] = f"http://evcc:{TOKEN}@flexd:8321"
            self._env["FLEXD_API_TOKEN"] = TOKEN
            self._env["SIM_ARGS"] += " --flexd http://flexd:8321"

    def dc(self, *args: str, **kw):
        command = ["docker", "compose", *self._files, *args]
        return subprocess.run(command, cwd=HERE, env=self._env, check=True, **kw)

    def call(self, service: str, path: str, method="GET") -> str:
        url = f"{self.url[service]}/{path}"
        data = b"" if method == "POST" else None
        auth = {"Authorization": f"Bearer {TOKEN}"} if service == "FLEXD" else {}
        request = urllib.request.Request(url, data=data, method=method, headers=auth)
        with urllib.request.urlopen(request, timeout=20) as reply:
            return reply.read().decode()

    def post(self, path: str, method="POST") -> None:
        self.call("EVCC", f"api/{path}", method)

    def set(self, query: str) -> None:
        self.call("SIM", f"set?{query}")

    def kill(self, service: str) -> None:
        self.dc("kill", service)

    def wait_for(self, service: str, path: str) -> None:
        for _ in range(60):
            try:
                self.call(service, path)
                return
            except OSError:
                time.sleep(1)
        raise SystemExit(f"{self.name}: no answer from {service}")

    def say(self, text: str) -> None:
        print(f"{datetime.now(timezone.utc):%H:%M:%S} {self.name}: {text}", flush=True)

    def up(self) -> None:
        self.dc("up", "-d", "--quiet-pull", "sim", "evcc")
        self.wait_for("SIM", "healthz")
        self.wait_for("EVCC", "api/state")
        time.sleep(2)
        # evcc must have created its tables; it must not run while they are filled
        self.dc("stop", "evcc")
        self.dc("run", "--rm", "seed")
        if self.flexd:
            self.dc("up", "-d", "emhass", "flexd")
            self.wait_for("FLEXD", "healthz")
        self.dc("start", "evcc")
        self.wait_for("EVCC", "api/state")
        time.sleep(12)
        # written while it runs: a shutdown of the machine must not cost the logs
        for service in ("evcc", "flexd", "emhass") if self.flexd else ("evcc",):
            log = (self.out / f"{service}.log").open("w", encoding="utf-8")
            follow = ["logs", "-f", "--no-log-prefix", service]
            command = ["docker", "compose", *self._files, *follow]
            subprocess.Popen(
                command, cwd=HERE, env=self._env, stdout=log, stderr=subprocess.STDOUT
            )
        self.post("config/experimental/true")
        self.post("config/optimizer/true")

    def down(self) -> None:
        self.dc("--profile", "seed", "down", "-v")


def rfc(ts: float) -> str:
    return f"{datetime.fromtimestamp(ts, timezone.utc):%Y-%m-%dT%H:%M:%SZ}"


def scenario(name: str) -> None:
    spec = SCENARIOS[name]
    house = {k: spec[k] for k in ("battery", "phases", "limit_w") if k in spec}
    goals = spec["goals"]
    number = list(SCENARIOS).index(name)
    battery = int(house.get("battery", True))
    sim = f"{spec['sim']} --cars {len(goals)} --battery {battery}"
    stack = Stack(name, number, sim, cars=len(goals), **house)
    try:
        stack.up()
        t0 = json.loads(stack.call("SIM", "state"))["t0"]
        stack.post("config/optimizerautomatic/full")
        if spec.get("boiler"):  # another flexible load, so EMHASS has more to plan
            what = "source=e2e&id=boiler&power_w=2000&energy_wh=2000&deadline_in_h=10"
            stack.call("FLEXD", f"simple/demands/register?{what}", "POST")
        for car in range(len(goals)):
            stack.set(f"car={car}&plug=1")
        time.sleep(25)
        for vehicle, goal in zip(("car", "car2"), goals):
            if goal:
                percent, slot = goal
                due = rfc(t0 + slot * SLOT)
                stack.post(f"vehicles/{vehicle}/plan/soc/{percent}/{due}")
                stack.say(f"{vehicle}: {percent} % by {due}")
        for at, action, what in [
            *spec.get("events", []),
            (spec["end"] + 0.02, "say", "done"),
        ]:
            time.sleep(max(0.0, t0 + at * SLOT - time.time()))
            stack.say(f"slot {at}: {action} {what}")
            getattr(stack, action)(what)
        stack.dc("stop")
    finally:
        stack.down()
    report(name)


def report(name: str) -> None:
    """Average power of plan and charger per slot, and how often they agree. No planned power counts as 0."""
    with (OUT / name / "sim-log.csv").open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    lines = []
    for car in range(len(SCENARIOS[name]["goals"])):
        slots = defaultdict(list)
        for row in rows:
            slots[int(row["slot"])].append(row)
        lines += [
            f"{name}, car {car}",
            "",
            "| Slot | Price | PV | Grid | Plan | Charger | Phases | SoC | as planned, to one ampere |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for slot, seen in slots.items():
            planned = [r for r in seen if r[f"plan_w{car}"] != ""]
            same = [
                r
                for r in seen
                if abs(float(r[f"plan_w{car}"] or 0) - float(r[f"w{car}"])) < 700
            ]

            def mean(key, part):
                return (
                    f"{sum(float(r[key]) for r in part) / len(part):.0f} W"
                    if part
                    else "none"
                )

            phases = "/".join(sorted({r[f"phases{car}"] for r in seen}))
            lines.append(
                f"| {slot} | {seen[0]['price']} | {mean('pv_w', seen)} | {mean('grid_w', seen)} "
                f"| {mean(f'plan_w{car}', planned)} | {mean(f'w{car}', seen)} | {phases} "
                f"| {seen[-1][f'soc{car}']} % | {len(same)} of {len(seen)} |"
            )
        lines.append("")
    text = "\n".join(lines)
    (OUT / name / "summary.md").write_text(text, encoding="utf-8")
    print(text)


def record() -> None:
    stack = Stack("record", 9, flexd=False)
    seven = (
        datetime.now().astimezone().replace(hour=7, minute=0, second=0, microsecond=0)
    )
    due = rfc((seven + timedelta(days=1)).timestamp())

    def take(name: str) -> None:
        for _ in range(5):
            # changing the automatic level forces a request at once; below `full` evcc sends
            # its own planner's schedule instead of the goal
            stack.post("config/optimizerautomatic/battery")
            time.sleep(2)
            stack.set(f"scenario={name}")
            stack.post("config/optimizerautomatic/full")
            time.sleep(3)
            if (stack.out / f"{name}.json").exists():
                return stack.say(f"recorded {name}")
        raise SystemExit(f"no request for {name}")

    try:
        stack.up()
        take("unplugged")
        stack.set("plug=1")
        time.sleep(22)
        take("plugged-no-plan")
        stack.post(f"vehicles/car/plan/soc/80/{due}")
        time.sleep(12)
        take("plan-0700")
        stack.post("vehicles/car/plan/soc", "DELETE")
        stack.post("loadpoints/1/mode/now")
        time.sleep(25)
        take("mode-now")
        stack.post("loadpoints/1/mode/smart")
        stack.post("loadpoints/1/vehicle/nosoc")
        time.sleep(25)
        take("soc-unknown")
        stack.post(f"loadpoints/1/plan/energy/20/{due}")
        time.sleep(12)
        take("soc-unknown-energy-plan")
    finally:
        stack.down()


if __name__ == "__main__":
    names = sys.argv[1:]
    if names == ["record"]:
        record()
    elif names[:1] == ["report"]:
        for name in names[1:]:
            report(name)
    elif names and set(names) <= SCENARIOS.keys():
        Stack(names[0], 0).dc("build", "flexd")
        left = SLOT - time.time() % SLOT
        if left < 300:  # starting up takes two minutes of slot 0
            time.sleep(left + 5)
        with ThreadPoolExecutor(len(names)) as pool:
            for done in [pool.submit(scenario, name) for name in names]:
                done.result()
    else:
        sys.exit(f"{__doc__}\nScenarios: {', '.join(SCENARIOS)}")
