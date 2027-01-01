"""One day of a house whose own automation asks EMHASS through flexd, against a real EMHASS
(release gate, not pytest).

The automation is the one of EMHASS's cookbook (transport_nodered_mpc_orchestration.md): it
sends prices, forecasts, the battery and what the heat pump and the hot water need, and reads
`/api/v1/plan`. Nothing in it knows flexd but the address. Behind its two loads come a car
from evcc, a dishwasher and a washing machine. The clock is the house's (check_machines).

  docker run --rm -d --name flexd-one -p 127.0.0.1:15098:5000 -e SUPERVISOR_TOKEN= \\
    -e EMHASS_API_TOKEN=<token> -v <path>/tests/e2e/one-address/config.json:/share/config.json \\
    ghcr.io/davidusb-geek/emhass:v0.21.0
  python tests/e2e/check_one_address.py http://127.0.0.1:15098 <token>
"""

import copy
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parents[2]))

from fastapi.testclient import TestClient  # noqa: E402

from tests.e2e.check_machines import OnAnotherDay  # noqa: E402
from tests.house import ECO, STEP, TZ, charge_point, evcc_house, evcc_says  # noqa: E402
from tests.house import device, forecasts  # noqa: E402

BEGIN = datetime(2026, 12, 22, 23, 45, 5, tzinfo=TZ)
STEPS = 96
QUARTER_H = STEP / timedelta(hours=1)
ANNOUNCED = {
    2: ("dishwasher", "07:00"),
    38: ("washer", "17:00"),
    74: ("dishwasher", "23:30"),
}
RESTART, AWAY, WRONG, HOPELESS = 40, 50, 52, 54
STEPS_KEY = "operating_timesteps_of_each_deferrable_load"
CAR_GOAL_WH, ROOM = 48000, 20.0
SAME = ("P_deferrable0", "P_deferrable1", "P_batt", "P_grid")


class Automation:
    """The cookbook's: what the house measures goes in, the first row of the plan comes out."""

    def __init__(self):
        self.soc, self.room_c, self.water_steps = 0.5, 20.5, 8

    def request(self, now: datetime, anchor: datetime) -> dict:
        n = STEPS
        end = max(
            1, round((BEGIN + timedelta(hours=20) - now) / STEP)
        )  # hot water by 19:45
        water = min(self.water_steps, end) if end < n else self.water_steps
        heat = {
            "heating_rate": 3.0,
            "cooling_constant": 0.05,
            "overshoot_temperature": 24.0,
            "start_temperature": round(self.room_c, 2),
            "desired_temperatures": [ROOM] * n,
            "sense": "heat",
        }
        return {
            "prediction_horizon": n,
            **forecasts(anchor),
            "outdoor_temperature_forecast": [4.0] * n,
            "soc_init": round(self.soc, 4),
            STEPS_KEY: [0, water],
            "start_timesteps_of_each_deferrable_load": [0, 0],
            "end_timesteps_of_each_deferrable_load": [n, min(end, n)],
            "def_load_config": [{"thermal_config": heat}, {}],
        }

    def follow(self, plan: list[dict]) -> None:
        now, then = plan[0], plan[1]
        self.soc = now["SOC_opt"]
        self.room_c = then["predicted_temp_heater0"]
        self.water_steps -= now["P_deferrable1"] > 100


class Day:
    def __init__(self, path: Path, emhass: str, token: str):
        machines = [
            device("dishwasher", ECO),
            device("washer", ECO),
            device("oven", ECO),
        ]
        self.house, self.evcc = evcc_house(path, machines, now=BEGIN)
        self.driver = self.house.driver = OnAnotherDay(emhass, token=token)
        self.driver.house = self.house
        self.emhass, self.token = emhass, {"Authorization": f"Bearer {token}"}
        self.automation, self.runs, self.results = Automation(), [], Counter()
        self.car_wh, self.took = 0.0, []
        self.start()

    def start(self) -> None:
        self.house.restart()
        self.house.scheduler._provider = None
        self.web = TestClient(self.house.flexd.web_app(), headers=self.token)
        self.sent: list[dict] = []
        cycle = self.driver.__class__.run_cycle

        async def noted(payload):
            self.sent.append(payload)
            return await cycle(self.driver, payload)

        self.driver.run_cycle = noted

    def direct(self, path: str, body: dict) -> httpx.Response:
        """The same without flexd."""
        url = f"{self.emhass}/{path}"
        return httpx.post(url, json=body, headers=self.token, timeout=300)

    def step(self, k: int) -> None:
        house = self.house
        house.now = BEGIN + k * STEP
        if k in ANNOUNCED:
            name, ready_by = ANNOUNCED[k]
            house.announce(name, ready_by=ready_by)
        if k == HOPELESS:  # two hours, and one is left
            soon = (house.now + timedelta(hours=1)).isoformat()
            house.announce("oven", ready_by=soon)
        if k == RESTART:
            self.start()
        body = self.automation.request(house.now, house.anchor())
        if k == WRONG:
            self.wrong(body)
        if k == AWAY:
            self.away(body)
        waits = bool(house.registry.snapshot(house.now).live) or bool(
            house.registry.list_active(now=house.now)
        )
        self.sent.clear()
        before = time.monotonic()
        answer = self.web.post("/emhass/action/naive-mpc-optim", json=body)
        self.took.append(time.monotonic() - before)
        assert answer.status_code == 200 and "executed" in answer.text, answer.text
        result = house.scheduler.last_result
        assert result == "ok", (house.now, house.scheduler.last_reason)
        plan = self.web.get("/emhass/api/v1/plan").json()["plan"]
        self.results["with needs" if waits else "alone"] += 1
        self.compare(body, plan, waits)
        self.values(plan[0])
        self.automation.follow(plan)
        self.act()
        self.charge(k)

    def compare(self, body: dict, plan: list[dict], waits: bool) -> None:
        sent = self.sent[-1]
        if not waits:
            assert sent == body
            own = self.direct("api/v1/dry-run/naive-mpc-optim", body).json()["plan"]
            for name in SAME:
                gap = max(
                    abs(a[name] - b[name]) for a, b in zip(plan, own, strict=True)
                )
                assert gap < 1e-6, (self.house.now, name, gap)
            return
        for name, value in body.items():
            if name == STEPS_KEY:
                hours = [n * QUARTER_H for n in value]
                assert sent["operating_hours_of_each_deferrable_load"][:2] == hours
            elif isinstance(value, list) and len(value) == 2:
                assert sent[name][:2] == value, name
            else:
                assert sent[name] == value, name
        assert sent["nominal_power_of_deferrable_loads"][:2] == [2500, 2000]
        assert sent["def_minimum_on_time"][:2] == [0, 2]
        assert sent["deferrable_load_groups"][0]["max_power"] == 4000
        loads = sent["number_of_deferrable_loads"]
        assert all(f"P_deferrable{i}" in plan[0] for i in range(loads))
        planned = len(self.house.registry.list_active(now=self.house.now))
        starts = self.house.planner.schedule
        placed = {**starts.starts, **starts.commitments}
        assert loads == 2 + planned + len(placed), (loads, planned, placed)

    def values(self, row: dict) -> None:
        """What another program reads one by one is the first row of EMHASS's plan."""
        lines = self.web.get("/simple/house/values").text.split()
        said = {k: int(v) for k, v in (line.split("=") for line in lines)}
        assert said.pop("valid") == 1 and said.pop("valid_for_s") > 1500
        columns = {"battery_w": "P_batt", "sun_w": "P_PV", "house_w": "P_Load"}
        columns |= {"grid_w": "P_grid", "load_0_w": "P_deferrable0"}
        columns |= {"load_1_w": "P_deferrable1"}
        planned = {name: round(row[column]) for name, column in columns.items()}
        assert said == planned | {"charge_pct": round(100 * row["SOC_opt"])}

    def wrong(self, body: dict) -> None:
        """What EMHASS refuses it refuses here, too, in its own words."""
        for change in (
            {"load_cost_forecast": "cheap"},
            {"soc_init": 7},
            {"heat_topology": {"nodes": "x"}},
        ):
            bad = copy.deepcopy(body) | change
            here = self.web.post("/emhass/action/naive-mpc-optim", json=bad)
            there = self.direct("action/naive-mpc-optim", bad)
            assert here.status_code == there.status_code, (
                change,
                here.text,
                there.text,
            )

    def away(self, body: dict) -> None:
        base, self.driver._base = self.driver._base, "http://127.0.0.1:9"
        assert (
            self.web.post("/emhass/action/naive-mpc-optim", json=body).status_code
            == 502
        )
        self.driver._base = base

    def act(self) -> None:
        house = self.house
        for need in house.registry.snapshot(house.now).live:
            at = not need.is_fixed and house.start(need.device)
            if at and at <= house.now:
                self.runs.append(house.report("running", need.device, source="home"))
        oven = house.view_of("oven")
        if oven and oven["state"] in ("open", "missed"):
            assert oven["start_at"] is None and oven["reason"]
            if oven["state"] == "missed":
                house.report("cancel", "oven")

    def charge(self, k: int) -> None:
        """evcc asks a minute later, in the same step, as it does every five."""
        car = self.evcc["batteries"][0]
        if k >= 28 or self.car_wh >= CAR_GOAL_WH - 24000:
            return
        self.house.now += timedelta(seconds=55)
        car["s_initial"] = 24000 + self.car_wh
        answer = self.web.post("/optimize/charge-schedule", json=self.evcc)
        assert answer.status_code == 200, answer.text
        wh = answer.json()["batteries"][0]["charging_power"][0]
        self.car_wh += wh * self.evcc["eta_c"]
        car["s_goal"] = [*car["s_goal"][1:], 0]

    def check(self) -> None:
        names = Counter(n.device for n in self.runs)
        assert names == Counter(name for name, _ in ANNOUNCED.values()), names
        for need in self.runs:
            assert need.end <= need.ready_by + timedelta(minutes=1), need
        assert self.car_wh >= 0.97 * (CAR_GOAL_WH - 24000), self.car_wh
        assert self.automation.water_steps == 0
        assert self.automation.room_c >= ROOM - 0.6
        assert self.results["alone"] >= 20, self.results


def main(emhass: str, token: str) -> None:
    patch = pytest.MonkeyPatch()
    evcc_says(patch, charge_point())
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        day = Day(Path(tmp), emhass, token)
        for k in range(STEPS):
            day.step(k)
    for need in day.runs:
        start, end = (t.astimezone(TZ) for t in (need.start, need.end))
        by = need.ready_by.astimezone(TZ)
        print(f"  {need.device:11} {start:%H:%M} to {end:%H:%M}, due {by:%H:%M}")
    print(
        f"plans: {dict(day.results)}; the automation waited {max(day.took):.1f} s at most, "
        f"{sum(day.took) / len(day.took):.1f} s on average\ncar {day.car_wh:.0f} Wh, room "
        f"{day.automation.room_c:.1f} °C, battery at {day.automation.soc:.0%}"
    )
    day.check()
    print("ONE ADDRESS OK")


if __name__ == "__main__":
    main(*sys.argv[1:])
