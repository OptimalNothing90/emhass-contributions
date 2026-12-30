"""A household on the audit's July day: flexd's own parts around a stand-in for EMHASS."""

import asyncio
import contextlib
import json
import math
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import uvicorn

from tests.parts import load_config
from flexd.emhass_driver import NoSolution, PlanRejected
from flexd.main import Flexd

TZ = ZoneInfo("Europe/Berlin")
SEVEN = datetime(2026, 7, 6, 7, 0, tzinfo=TZ)
STEP = timedelta(minutes=15)
HORIZON = 96
# the audit's 2 h program, 1.31 kWh (audits/2026-12-25-appliance-model.md)
ECO = [2100, 600, 100, 100, 100, 100, 2100, 50]
PRICE = [22, 21, 20, 19, 20, 24, 31, 36, 34, 29, 25, 22]
PRICE += [20, 19, 21, 25, 31, 38, 41, 39, 34, 30, 27, 24]
SELL = 0.08
EVCC = Path(__file__).parent / "fixtures" / "evcc"  # what evcc has sent


def device(name, watts, step_min=15, **kw):
    program = {"profile_w": list(watts), "step_min": step_min}
    return {"id": name, "programs": [program], **kw}


def fixed_load(first=20):
    """Settings for a load of 1.5 kW that EMHASS plans itself, two hours from step
    `first`."""
    lists = {
        "nominal_power_of_deferrable_loads": [1500],
        "operating_hours_of_each_deferrable_load": [2],
        "treat_deferrable_load_as_semi_cont": [True],
        "start_timesteps_of_each_deferrable_load": [first],
        "end_timesteps_of_each_deferrable_load": [60],
    }
    return {"fixed_loads": 1, "extra_runtime_params": lists}


def forecasts(anchor, noise=None, horizon=HORIZON):
    clock = [(anchor + i * STEP).astimezone(TZ) for i in range(horizon)]
    hours = [t.hour + t.minute / 60 for t in clock]
    sun = [3000 * math.sin(math.pi * (h - 8) / 9) if 8 <= h <= 17 else 0 for h in hours]
    if noise is not None:
        sun = [s * noise.uniform(0.85, 1.15) for s in sun]
    return {
        "pv_power_forecast": sun,
        "load_power_forecast": [1200.0 if 17 <= h < 22 else 300.0 for h in hours],
        "load_cost_forecast": [PRICE[int(h)] / 100 for h in hours],
        "prod_price_forecast": [SELL] * horizon,
    }


def bill(grid, prices):
    pairs = zip(grid, prices, strict=True)
    return sum(g * (p if g > 0 else SELL) for g, p in pairs) / 4000


class Solver:
    """EMHASS as flexd needs it: puts the sequences where the house pays least, within
    windows, availability, groups and the grid limit, leaving out those with a reward
    when it has to. Exact for a few loads; for many the best of NODES tries."""

    NODES = 4000

    def __init__(self, limit=17000):
        self.limit = limit
        self.status = "Optimal"
        self.payloads: list[dict] = []
        self.errors: list = []  # raised by the next calls, None for a normal answer
        self.meanwhile = None  # called while a solve is under way
        self.anchor = None
        self.spoil = lambda records: records
        self.battery = False  # 10 kWh, half full: charges for an hour, gives for two

    async def dry_run(self, payload, *, timeout_s):
        self.payloads.append(payload)
        if self.meanwhile is not None:
            self.meanwhile()
        if error := self.errors.pop(0) if self.errors else None:
            raise error
        return self.spoil(self.solve(payload))

    def solve(self, p):
        n = p["prediction_horizon"]
        base = [
            a - b
            for a, b in zip(
                p["load_power_forecast"], p["pv_power_forecast"], strict=True
            )
        ]
        prices = p["load_cost_forecast"]
        loads = p["nominal_power_of_deferrable_loads"]
        rewards = p.get("deferrable_load_max_cost") or [0] * len(loads)
        masks = p.get("def_availability") or [None] * len(loads)
        limits, alone = [], []
        for group in p.get("deferrable_load_groups") or []:
            if group.get("mutual_exclusion"):
                alone.append(group["names"])
                continue
            most = group["max_power"]
            most = most if isinstance(most, list) else [most] * n
            limits.append((group["names"], most))
        limits.append((None, self.limit))
        options = []
        for i, watts in enumerate(loads):
            first = p["start_timesteps_of_each_deferrable_load"][i]
            end = p["end_timesteps_of_each_deferrable_load"][i]
            if not isinstance(watts, list):  # a demand: the first steps of its window
                hours = p["operating_hours_of_each_deferrable_load"][i]
                on = math.ceil(hours * 4 - 1e-9)
                options.append([(first, [watts] * on)])
                continue
            mask = masks[i] or [1] * n
            places = [
                (k, watts)
                for k in range(first, end - len(watts) + 1)
                if all(mask[k : k + len(watts)])
            ]
            options.append(places)
        best = [math.inf, None]
        nodes = 0

        def fits(chosen, i, k, watts):
            for names in alone:
                for j, place in chosen.items():
                    if place and {f"deferrable{i}", f"deferrable{j}"} <= {*names}:
                        if k < place[0] + len(place[1]) and place[0] < k + len(watts):
                            return False
            for names, most in limits:
                if names is not None and f"deferrable{i}" not in names:
                    continue
                for t, w in enumerate(watts, start=k):
                    drawn = w
                    for j, place in chosen.items():
                        if place and (names is None or f"deferrable{j}" in names):
                            offset = t - place[0]
                            if 0 <= offset < len(place[1]):
                                drawn += place[1][offset]
                    allowed = most[t] if names is not None else most - max(0, base[t])
                    if drawn > allowed + 0.01:
                        return False
            return True

        def go(i, chosen, grid, penalty):
            nonlocal nodes
            nodes += 1
            if i == len(loads):
                cost = bill(grid, prices) + penalty
                if cost < best[0] - 1e-9:
                    best[:] = [cost, dict(chosen)]
                return
            tries = []
            for k, watts in options[i]:
                if fits(chosen, i, k, watts):
                    after = list(grid)
                    for t, w in enumerate(watts, start=k):
                        after[t] += w
                    tries.append((bill(after, prices) + penalty, k, watts, after))
            tries.sort(key=lambda t: t[:2])
            if rewards[i]:
                out = penalty + rewards[i]
                tries.append((bill(grid, prices) + out, None, None, grid))
            for bound, k, watts, after in tries:
                if bound >= best[0] - 1e-9 or (
                    nodes > self.NODES and best[1] is not None
                ):
                    continue
                chosen[i] = None if k is None else (k, watts)
                go(i + 1, chosen, after, penalty + (rewards[i] if k is None else 0))
                del chosen[i]

        go(0, {}, base, 0.0)
        if best[1] is None:
            raise NoSolution("EMHASS found no plan (Infeasible)")
        records = []
        for t in range(n):
            row = {
                "timestamp": (self.anchor() + t * STEP).isoformat(),
                "optim_status": self.status,
                "unit_load_cost": prices[t],
                "unit_prod_price": SELL,
            }
            grid = base[t]
            row["P_PV"] = p["pv_power_forecast"][t]
            row["P_Load"] = p["load_power_forecast"][t]
            if self.battery:
                row["P_batt"] = -2000.0 if t < 4 else 1000.0 if t < 12 else 0.0
                charged = 500 * min(t + 1, 4) - 250 * min(max(t - 3, 0), 8)
                row["SOC_opt"] = 0.5 + charged / 10000
                grid -= row["P_batt"]
            for i, place in best[1].items():
                inside = place and 0 <= t - place[0] < len(place[1])
                row[f"P_deferrable{i}"] = (
                    float(place[1][t - place[0]]) if inside else 0.0
                )
                grid += row[f"P_deferrable{i}"]
            records.append(row | {"P_grid": grid})
        return records


class LiveDriver:
    """The live solve and the dry run on one Solver."""

    def __init__(self, solver, house):
        self.solver, self.house = solver, house
        self.live: list[dict] = []
        self.live_errors: list = []
        self.token_problem = None
        self.answers = "ok"

    async def dry_run(self, payload, *, timeout_s):
        assert timeout_s > 0
        return await self.solver.dry_run(payload, timeout_s=timeout_s)

    async def reach(self):
        return self.answers

    async def healthy(self):
        return self.answers == "ok"

    async def run_cycle(self, payload):
        self.live.append(payload)
        if error := self.live_errors.pop(0) if self.live_errors else None:
            raise error
        try:
            records = await self.solver.dry_run(payload, timeout_s=300)
        except NoSolution as exc:
            raise PlanRejected(str(exc)) from exc
        finally:
            self.solver.payloads.pop()  # so that `payloads` are the dry runs
        return {"generated_at": self.house.now.isoformat(), "plan": records}


class House:
    """flexd with its data directory; restart() is a new process on the same files."""

    def __init__(self, path, devices, now=SEVEN, solver=None, **config):
        import yaml

        path.mkdir(exist_ok=True)
        self.path, self.now, self.noise = path, now, None
        self.extra: dict = {}  # more runtime parameters
        self.solver = solver or Solver()
        self.solver.anchor = self.anchor
        self.driver = LiveDriver(self.solver, self)
        text = {"timezone": str(TZ), "timestep_min": 15, "data_dir": str(path)}
        # most tests are about the cheapest start
        text["worth_waiting"] = 0
        file = path / "flexd.yaml"
        file.write_text(yaml.safe_dump(text | {"devices": devices} | config), "utf-8")
        self.cfg = load_config(file)
        self.restart()

    def anchor(self):
        # whole seconds, like EMHASS (aggregator.grid_anchor)
        stamp = round(int(self.now.timestamp()) / STEP.total_seconds())
        return datetime.fromtimestamp(stamp * STEP.total_seconds(), UTC)

    def restart(self):
        self.flexd = flexd = Flexd(self.cfg, self.driver)
        self.actions, self.scheduler = flexd.actions, flexd.scheduler
        self.registry, self.view = self.actions.registry, self.actions.view
        self.devices, self.planner = self.actions.devices, self.scheduler.planner
        self.device_view = self.actions.device_view
        self.actions.clock = self.scheduler._clock = lambda: self.now
        self.scheduler._clock_injected = True
        self.scheduler._provider = self
        self.asked = 0  # how often a new solve was asked for
        self.scheduler.notify_change = self.devices._on_change = self.notify

    def notify(self):
        self.asked += 1

    async def fetch(self, now, first_step_start):  # the runtime params provider
        return forecasts(first_step_start, self.noise) | self.extra

    def cycle(self, **how):
        return asyncio.run(self.scheduler.run_once(**how))

    def announce(self, *names, **kw):
        for name in names:
            self.devices.announce(name, source="home", now=self.now, **kw)

    def report(self, what, name, **kw):
        return getattr(self.devices, what)(name, now=self.now, **kw)

    def at(self, hour, minute=0, day=6, second=0):
        self.now = datetime(2026, 7, day, hour, minute, second, tzinfo=TZ)

    def view_of(self, name):
        return self.device_view.newest(name, self.now)

    def start(self, name):
        at = self.view_of(name)["start_at"]
        return None if at is None else datetime.fromisoformat(at)

    def runs(self):
        """name -> (start, end) of everything that is live and has a time."""
        found = {}
        for need in self.actions.list_needs():
            if need.get("start_at"):
                times = (need["start_at"], need["ready_at"])
                found[need["device"]] = tuple(map(datetime.fromisoformat, times))
        return found

    def sent(self, payload=None):
        """The sequences of the last live payload as (first step, end, powers)."""
        p = payload or self.driver.live[-1]
        rows = zip(
            p["start_timesteps_of_each_deferrable_load"],
            p["end_timesteps_of_each_deferrable_load"],
            p["nominal_power_of_deferrable_loads"],
            strict=True,
        )
        return [row for row in rows if isinstance(row[2], list)]


def spread(curve, rng, much):
    """Another run of the same program: heating takes as long as the water is cold, the
    rest varies little, and so does the power."""
    out = []
    for minutes, watts in curve:
        much_here = much if watts >= 1000 else much / 3
        minutes *= rng.uniform(1 - much_here, 1 + much_here)
        out.append((minutes, watts * rng.uniform(0.95, 1.05)))
    return out


def by_minute(curve, step=5):
    """The curve's mean watts per `step` minutes."""
    fine = [w for minutes, w in curve for _ in range(round(minutes * 10))]
    size = step * 10
    parts = [fine[i : i + size] for i in range(0, len(fine), size)]
    return [round(sum(p) / size, 1) for p in parts]


def charge_point(**more):
    """One of evcc's `loadpoints` as in its /api/state, a car at 40 % that shall have 80 %."""
    return {
        "title": "Garage",
        "connected": True,
        "charging": False,
        "chargePower": 0,
        "vehicleName": "db:1",
        "vehicleTitle": "Blue car",
        "vehicleSoc": 40,
        "effectivePlanSoc": 80,
        **more,
    }


def evcc_says(monkeypatch, *points, **more):
    """What evcc's /api/state answers from now on."""
    battery = {"devices": [{"name": "battery", "controllable": False}]}
    vehicles = {"db:1": {"title": "Blue car", "capacity": 60}}
    state = {"battery": battery, "vehicles": vehicles, "loadpoints": [*points]} | more

    async def read(self, url):
        return state

    monkeypatch.setattr("flexd.transports.evcc_optimizer.EvccState._read", read)


def recorded(name: str) -> tuple[dict, datetime]:
    """(a request evcc has sent, when)."""
    doc = json.loads((EVCC / f"{name}.json").read_text("utf-8"))
    return doc["request"], datetime.fromisoformat(doc["received_at"])


def evcc_house(path, devices=(), now=None, **config):
    """(house, evcc's request for 80 % by 07:00, as recorded). The request has no date:
    at another `now` the goal lies eight and a quarter hours after it."""
    request, received_at = recorded("plan-0700")
    enabled = {"evcc_optimizer": {"enabled": True}}
    house = House(path, [*devices], now=now or received_at, **enabled, **config)
    return house, request


@contextlib.contextmanager
def served(house, port=0, cycles=False):
    """The house's flexd on a real port, with its own reaction to changes, and with
    `cycles` also planning by the clock, and on its broker when it has one. Yields the
    address."""
    scheduler = house.scheduler
    # as in production: a change is solved, only sooner
    del scheduler.notify_change
    house.devices._on_change = scheduler.notify_change
    scheduler.debounce_s = 0.05
    app = house.flexd.web_app()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )

    async def serve():
        scheduler.bind_loop(asyncio.get_running_loop())
        jobs = [scheduler.run_forever()] if cycles else []
        if house.cfg.mqtt.enabled:
            jobs += [house.flexd.mqtt.run(), house.flexd.watch_meters()]
        tasks = [asyncio.create_task(job) for job in jobs]
        await server.serve()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # what aiomqtt needs on Windows
    how = {"loop_factory": asyncio.SelectorEventLoop}
    thread = threading.Thread(target=lambda: asyncio.run(serve(), **how), daemon=True)
    thread.start()
    while not server.started:
        assert thread.is_alive(), "the server did not start"
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(10)
