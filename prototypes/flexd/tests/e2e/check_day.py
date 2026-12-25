"""25 hours of a house in fast motion against a real EMHASS (release gate, not pytest).

The night the clocks go back: a car, a heat pump, a house battery and eight machines, two of
them washers with a dryer behind each. flexd is restarted once and EMHASS is away for an
hour. The household does what flexd says and nothing else; what it gets is checked at the
end. flexd's own parts run in this process on the house's clock, EMHASS solves on its own,
so only the timestamps of its answers are moved (check_machines.OnAnotherDay).

  docker run --rm -d --name flexd-day -p 127.0.0.1:15099:5000 -e SUPERVISOR_TOKEN= \\
    -e EMHASS_API_TOKEN=<token> -v <path>/tests/e2e/evcc/emhass-config.json:/share/config.json \\
    ghcr.io/davidusb-geek/emhass:v0.21.0
  python tests/e2e/check_day.py http://127.0.0.1:15099 <token>
"""

import random
import sys
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2]))

from tests.conftest import make_demand  # noqa: E402
from tests.e2e.check_machines import OnAnotherDay  # noqa: E402
from tests.house import ECO, STEP, TZ, House, device, forecasts  # noqa: E402

BEGIN = datetime(2026, 10, 24, 20, 0, tzinfo=TZ)
STEPS = 100  # until 20:00 on the day with 25 hours
RESTART, AWAY = 22, range(34, 38)
QUARTER_H = STEP / timedelta(hours=1)
GRID_W, BATTERY_WH, BATTERY_ETA = 12000, 10000, 0.95
CAR_WH, CAR_W, CAR_MIN_W = 30000, 7400, 1400
HEAT_WH, HEAT_W = 20000, 2500

COTTON = [2000, 2000, 300, 150, 150, 500, 200, 400]
DRY = [2400, 2400, 2200, 2000, 1500, 300]
MACHINES = [
    device("dishwasher", ECO, quiet=["22:00-00:30"]),
    device("washer", COTTON),
    device("dryer", DRY),
    device("bread", [600, 100, 60, 60, 60, 60, 700, 700]),
    device("dishwasher-top", ECO),
    device("washer-top", COTTON),
    device("dryer-top", DRY),
    device("sauna", [6000, 6000, 3000]),
]
# flexd may choose a shorter one that needs more
MACHINES[4]["programs"] = [
    MACHINES[4]["programs"][0] | {"id": "eco"},
    {"id": "auto", "profile_w": [2200, 2200, 900, 1500], "step_min": 15},
]
GROUPS = [
    {"id": "cellar", "max_power_w": 3700, "members": ["washer", "dryer", "dishwasher"]},
    {"id": "tap", "one_at_a_time": True, "members": ["washer-top", "dishwasher-top"]},
]
ANNOUNCED = {  # at this step: (machine, wishes)
    0: [("dishwasher", {"ready_by": "07:00"}), ("washer", {"ready_by": "07:00"})],
    1: [
        ("dryer", {"ready_by": "10:00", "after": "washer"}),
        ("bread", {"ready_by": "06:30", "not_before": "03:00"}),
    ],
    56: [("washer-top", {"ready_by": "15:00"}), ("dishwasher", {"ready_by": "18:00"})],
    57: [("dryer-top", {"ready_by": "18:00", "after": "washer-top"})],
    60: [
        ("dishwasher-top", {"ready_by": "18:30", "program": "any"}),
        ("sauna", {"ready_by": "19:00"}),
    ],
}


class Day:
    def __init__(self, path: Path, emhass: str, token: str):
        heat = {
            "id": "heat-pump",
            "nominal_power_w": HEAT_W,
            "daily_energy_wh": HEAT_WH,
        }
        self.house = house = House(
            path,
            MACHINES,
            now=BEGIN,
            power_groups=GROUPS,
            solve_without_demands=True,  # for the battery
            standing_demands=[heat | {"window": "00:30-23:30"}],
        )
        self.emhass = house.driver = OnAnotherDay(emhass, token=token)
        house.driver.house, house.noise = house, random.Random(11)
        house.restart()
        self.soc, self.car_wh, self.heat_wh = 0.5, float(CAR_WH), 0.0
        self.runs: list = []  # the needs that were started
        self.grid: list[float] = []
        self.moved, self.results = Counter(), Counter()
        self.shown: dict[str, datetime] = {}

    def step(self, k: int) -> None:
        house = self.house
        at = BEGIN.astimezone(UTC) + k * STEP + timedelta(seconds=5)
        house.now = at.astimezone(TZ)
        house.extra = {
            "soc_init": round(self.soc, 4),
            "soc_final": 0.5,
            "optimization_time_step": 15,
        }
        for name, wishes in ANNOUNCED.get(k, ()):
            house.announce(name, **wishes)
        if k >= 2 and self.car_wh > 50:
            self.declare_car()
        if k == RESTART:
            before = {n: house.start(n) for n in self.waiting()}
            house.restart()
            assert before == {n: house.start(n) for n in self.waiting()}
        if k == AWAY.start:
            self.emhass._base, self.base = "http://127.0.0.1:9", self.emhass._base
        if k == AWAY.stop:
            self.emhass._base = self.base
        result = house.cycle()
        self.results[result] += 1
        wanted = "down" if k in AWAY else "ok"
        assert result == wanted, (house.now, result, house.scheduler.last_reason)
        self.act()

    def declare_car(self) -> None:
        due = datetime(2026, 10, 25, 7, 0, tzinfo=TZ)
        if self.house.now < due:
            demand = make_demand(
                id="car",
                source="car",
                type="ev",
                nominal_power_w=CAR_W,
                p_min_w=CAR_MIN_W,
                energy_target_wh=self.car_wh,
                modulating=True,
                deadline=due,
                expires_at=due + timedelta(hours=1),
            )
            self.house.registry.upsert(demand, now=self.house.now)

    def waiting(self) -> list[str]:
        live = [
            n for n in self.house.registry.program_needs(self.house.now) if n.is_live
        ]
        return [n.device for n in live if not n.is_fixed]

    def act(self) -> None:
        """Start what is due, then a quarter of an hour passes."""
        house, now = self.house, self.house.now
        for name in self.waiting():
            at = house.start(name)
            known = self.shown.get(name)
            if known and at != known and at != now:
                self.moved[name] += 1
            if at:
                self.shown[name] = at
            if at and at <= now:
                self.runs.append(house.report("running", name, source="home"))
                self.shown.pop(name)
        watts = {i: self.setpoint(i) for i in ("car", "heat-pump")}
        watts["car"] = min(watts["car"], self.car_wh / QUARTER_H)
        self.car_wh -= watts["car"] * QUARTER_H
        self.heat_wh += watts["heat-pump"] * QUARTER_H
        machines = sum(
            n.program.draws(n.start, house.anchor(), STEP).get(0, 0.0)
            for n in self.runs
        )
        battery = self.battery()
        flow = battery / BATTERY_ETA if battery > 0 else battery * BATTERY_ETA
        self.soc -= flow * QUARTER_H / BATTERY_WH
        given = forecasts(house.anchor(), horizon=1)
        house_w = given["load_power_forecast"][0] - given["pv_power_forecast"][0]
        self.grid.append(house_w + machines + sum(watts.values()) - battery)

    def setpoint(self, demand_id: str) -> float:
        dv, _ = self.house.actions.setpoint(demand_id, self.house.now)
        return dv.setpoint_w if dv else 0.0

    def battery(self) -> float:
        now = self.house.now
        for start, end, watts in self.house.view.column("P_batt", now):
            if start <= now < end:
                return watts
        return 0.0

    def check(self) -> None:
        assert Counter(n.device for n in self.runs) == Counter(
            name for wishes in ANNOUNCED.values() for name, _ in wishes
        )
        spans = {}
        for need in self.runs:
            assert need.end <= need.ready_by + timedelta(seconds=10), need
            opens = need.not_before or need.start
            assert need.start >= opens - timedelta(seconds=10), need
            spans.setdefault(need.device, []).append((need.start, need.end))
        for washer, dryer in (("washer", "dryer"), ("washer-top", "dryer-top")):
            assert spans[dryer][0][0] >= spans[washer][0][1] + timedelta(minutes=14)
        (a, b), (c, d) = spans["washer-top"][0], spans["dishwasher-top"][0]
        assert b <= c or d <= a
        for minute in range(STEPS * 15):
            at = BEGIN.astimezone(UTC) + timedelta(minutes=minute)
            drawn = sum(
                n.program.draws(n.start, at, timedelta(minutes=1)).get(0, 0.0)
                for n in self.runs
                if n.device in GROUPS[0]["members"]
            )
            assert drawn <= GROUPS[0]["max_power_w"] * 1.01, (at, drawn)
        assert self.car_wh <= 0.01 * CAR_WH, f"the car lacks {self.car_wh:.0f} Wh"
        assert self.heat_wh >= 0.97 * HEAT_WH, f"heat pump: {self.heat_wh:.0f} Wh"
        assert 0.09 <= self.soc <= 1.01
        assert max(self.grid) <= GRID_W * 1.02, max(self.grid)


def main(emhass: str, token: str) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        day, began = Day(Path(tmp), emhass, token), time.monotonic()
        for k in range(STEPS):
            day.step(k)
        took = time.monotonic() - began
    for need in day.runs:
        start, end = (t.astimezone(TZ) for t in (need.start, need.end))
        by = need.ready_by.astimezone(TZ)
        print(
            f"  {need.device:15} {start:%a %H:%M%z} to {end:%H:%M}, due {by:%H:%M}, "
            f"{need.program.id}"
        )
    print(
        f"cycles: {dict(day.results)}, {took / STEPS:.1f} s each; suggestions that moved: "
        f"{dict(day.moved)}\ncar {CAR_WH - day.car_wh:.0f} Wh, heat pump {day.heat_wh:.0f} "
        f"Wh, battery at {day.soc:.0%}, grid at most {max(day.grid):.0f} W"
    )
    day.check()
    print("DAY OK")


if __name__ == "__main__":
    main(*sys.argv[1:])
