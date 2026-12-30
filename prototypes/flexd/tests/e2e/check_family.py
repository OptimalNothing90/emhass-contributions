"""A week of an invented family of five: does the washing get done, and what does it take?

55 loads, a car, a heat pump, a house battery. The household is played minute by minute:
`told` does what flexd says and nothing else, `people` behave like people (nobody presses
anything, a door is opened, a drum stays full), `alone` are the same people without flexd, and
`once` starts every machine at once. Along the way flexd is restarted, EMHASS is away for an evening, the router for
an afternoon, and there is a power cut. flexd's own parts run in this process on the
house's clock. audits/2026-12-25-family-week.md has what this found first.

  docker run --rm -d --name flexd-family -p 127.0.0.1:15098:5000 -e SUPERVISOR_TOKEN= \\
    -e EMHASS_API_TOKEN=<token> -v <path>/tests/e2e/evcc/emhass-config.json:/share/config.json \\
    ghcr.io/davidusb-geek/emhass:v0.21.0
  python tests/e2e/check_family.py told 1 http://127.0.0.1:15098 <token>     # 10 minutes

Without an address the small solver of the tests stands in for EMHASS; `--days 2` is what
tests/test_family_week.py runs.
"""

import argparse
import asyncio
import json
import logging
import math
import random
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

logging.basicConfig(level=logging.CRITICAL)
sys.path.insert(0, str(Path(__file__).parents[2]))
from flexd.config import FlexdConfig  # noqa: E402
from flexd.device_types import DEVICE_TYPES  # noqa: E402
from flexd.errors import Refused  # noqa: E402
from flexd.localtime import match_rule, rule_times  # noqa: E402
from tests.conftest import make_demand  # noqa: E402
from tests.e2e.check_machines import OnAnotherDay  # noqa: E402
from tests.house import PRICE, SELL, STEP, TZ, House  # noqa: E402

BEGIN = datetime(2026, 10, 19, tzinfo=TZ)  # a Monday; the clocks go back at the end
MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)
STEP_H = STEP / HOUR
KIND = {"washer": "washing-machine", "dryer": "dryer", "dishwasher": "dishwasher"}
MACHINES = [{"type": kind, "id": name} for name, kind in KIND.items()]
GROUPS = [{"id": "cellar", "max_power_w": 3500, "members": ["washer", "dryer"]}]
HEAT = {
    "id": "heat-pump",
    "nominal_power_w": 2500,
    "daily_energy_wh": 20000,
    "window": "00:30-23:30",
}
# what they choose, and how often
PROGRAMS = {
    "washer": {"cotton": 0.45, "eco": 0.25, "quick": 0.30},
    "dryer": {"cupboard": 0.7, "quick": 0.3},
    "dishwasher": {"eco": 0.6, "auto": 0.2, "quick": 0.2},
}
PEOPLE = {
    "told": 30,
    "no_press": 14,  # starts it without a word
    "double": 4,  # presses twice
    "early": 8,  # does not want to wait
    "late": 8,  # forgets it for some hours
    "remember": 8,  # reads the time, presses nothing
    "off_hour": 5,  # sets the delay an hour wrong
    "other_program": 5,  # says another one than it starts
    "pause": 5,  # opens the door on the way
    "abort": 4,  # stops it
    "drum_left": 6,  # empties it hours later
    "empty_press": 3,
}


def on(day: datetime, hour: int, minute: int = 0) -> datetime:
    return day.replace(hour=hour, minute=minute)


def in_real_time(at: datetime, later: timedelta) -> datetime:
    """The clock change is in this week, and one hour comes twice."""
    return (at.astimezone(UTC) + later).astimezone(TZ)


def is_night(at: datetime) -> bool:
    """Nobody touches a machine."""
    return not 6 <= at.astimezone(TZ).hour < 23


def awake(at: datetime) -> datetime:
    """`at`, or the next morning."""
    while is_night(at):
        at += 15 * MINUTE
    return at


class World:
    """Weather and prices of each day. On `wrong` the forecast says sun, and it rains."""

    def __init__(self, seed: int, wrong):
        self.seed, self.wrong = seed, wrong

    def _day(self, date) -> tuple[float, float, float]:
        draw = random.Random(f"{self.seed}/{date.toordinal()}")
        sun = draw.choice([1.0, 0.75, 0.4, 0.15])
        return sun, draw.uniform(0.8, 1.3), draw.choice([1.0, 1.0, 0.5, 0.1])

    def sun(self, at: datetime, *, real: bool = False) -> float:
        t = at.astimezone(TZ)
        share = self._day(t.date())[0]
        if t.date() == self.wrong:
            share = 0.1 if real else 1.0
        h = t.hour + t.minute / 60
        return 6000 * share * math.sin(math.pi * (h - 8) / 9) if 8 <= h <= 17 else 0.0

    def price(self, at: datetime) -> float:
        t = at.astimezone(TZ)
        _, level, midday = self._day(t.date())
        return PRICE[t.hour] / 100 * level * (midday if 11 <= t.hour < 15 else 1)

    def house(self, at: datetime) -> float:
        return 1200.0 if 17 <= at.astimezone(TZ).hour < 22 else 350.0

    def cost(self, at: datetime, grid_w: float, hours: float = STEP_H) -> float:
        return grid_w * hours / 1000 * (self.price(at) if grid_w > 0 else SELL)

    def forecasts(self, anchor: datetime, steps: int = 96) -> dict:
        times = [anchor + i * STEP for i in range(steps)]
        return {
            "pv_power_forecast": [self.sun(t) for t in times],
            "load_power_forecast": [self.house(t) for t in times],
            "load_cost_forecast": [round(self.price(t), 4) for t in times],
            "prod_price_forecast": [SELL] * steps,
        }


@dataclass
class Load:
    """What somebody wants to have done."""

    id: str
    wanted: datetime
    device: str
    program: str
    dries: str | None = None  # the wash load it takes over
    manner: str = "told"
    state: str = "waiting"  # loaded, running, finished, emptied
    need: str | None = None
    ready_by: datetime | None = None
    put_in: datetime | None = None
    begins: datetime | None = None  # when somebody means to start it, or its timer does
    start: datetime | None = None
    end: datetime | None = None
    empty_at: datetime | None = None
    emptied: datetime | None = None
    course: list[float] = field(default_factory=list)  # W per minute
    cut: bool = False
    again: datetime | None = None  # flexd did not answer; they try once more
    shown: list[datetime] = field(default_factory=list)  # suggestions


def make_week(seed: int, days: int) -> list[Load]:
    draw, loads, n = random.Random(f"loads/{seed}"), [], 0

    def pick(device: str) -> str:
        return draw.choices([*PROGRAMS[device]], [*PROGRAMS[device].values()])[0]

    for d in range(days):
        day = BEGIN + timedelta(days=d)
        weekend = day.weekday() >= 5

        def some(hour: int, spread: int = 45) -> datetime:
            return on(day, hour) + draw.randrange(spread) * MINUTE

        washes = draw.choice([4, 5, 6] if weekend else [2, 3, 4, 4, 5])
        times = sorted(some(h) for h in draw.sample([6, 9, 12, 15, 16, 18, 20], washes))
        dried = set(draw.sample(range(washes), min(draw.choice([2, 2, 3]), washes)))
        for i, when in enumerate(times):
            n += 1
            loads.append(Load(f"w{n}", when, "washer", pick("washer")))
            if i in dried:
                then = when + 5 * MINUTE
                loads.append(Load(f"d{n}", then, "dryer", pick("dryer"), f"w{n}"))
        for hour in [9, 19] if weekend or draw.random() < 0.5 else [19]:
            n += 1
            when = some(hour, 60)
            loads.append(Load(f"s{n}", when, "dishwasher", pick("dishwasher")))
    return sorted(loads, key=lambda x: x.wanted)


class Home(House):
    """flexd in a world of its own. `emhass`: (address, token), None for the stand-in."""

    def __init__(self, path: Path, world: World, emhass: tuple[str, str] | None, worth):
        self.world, more = world, {}
        # one for all: on Windows each takes local ports, and a few weeks at once use them up
        self.loop = asyncio.Runner()
        if known := FlexdConfig.model_fields.get("worth_waiting"):  # since 0.4.0
            more["worth_waiting"] = known.default if worth is None else worth
        super().__init__(
            path,
            MACHINES,
            now=BEGIN,
            power_groups=GROUPS,
            standing_demands=[HEAT],
            solve_without_demands=True,
            **more,
        )
        self.real = None
        if emhass:
            self.real = self.driver = OnAnotherDay(emhass[0], token=emhass[1])
            self.real.house, self.address = self, self.real._base
        self.restart()

    async def fetch(self, now, first_step_start):
        return self.world.forecasts(first_step_start) | self.extra

    def emhass_is(self, away: bool) -> None:
        if self.real:
            self.real._base = "http://127.0.0.1:9" if away else self.address

    def solve(self) -> str:
        self.asked = 0
        return self.loop.run(self.scheduler.run_once())


class Week:
    def __init__(self, path: Path, manner, seed, days, emhass, worth, meter=False):
        self.manner, self.seed, self.days = manner, seed, days
        self.end = on(BEGIN + timedelta(days=days + 1), 0)
        self.draw = random.Random(
            f"people/{'family' if manner in ('people', 'alone') else manner}/{seed}"
        )
        self.world = World(seed, wrong=(BEGIN + timedelta(days=2)).date())
        self.home = Home(path, self.world, emhass, worth)
        self.loads = make_week(seed, days)
        self.asks = manner in ("told", "people")
        if manner in ("people", "alone"):
            for load in self.loads:
                ways = [*PEOPLE], [*PEOPLE.values()]
                load.manner = self.draw.choices(*ways)[0]
        self.by_id = {load.id: load for load in self.loads}
        self.inside: dict[str, Load | None] = dict.fromkeys(KIND)
        self.presses, self.cycles, self.wrong = Counter(), Counter(), Counter()
        self.pressed = Counter()
        self.charge, self.car = 0.5, None
        # "one more load", since 0.4.0
        self.can_queue = hasattr(self.home.actions, "go_first")
        # "I follow flexd", "taken out" and messages, the same
        self.follows = hasattr(self.home.actions, "taken_out")
        self.meter, self.told = meter, []  # the day of each message

    def luck(self, load: "Load", what: str) -> random.Random:
        """The same person does the same with the same load, whatever flexd is like."""
        return random.Random(f"{self.seed}/{load.id}/{what}")

    # -- buttons -----------------------------------------------------------------------
    def press(self, what: str, action, *args, **more):
        now = self.home.now
        self.presses[now.date()] += 1
        self.pressed[what] += 1
        gone = BEGIN + timedelta(days=5)  # the router
        if on(gone, 12) <= now < on(gone, 15):
            return None
        try:
            return action(*args, **more)
        except Refused as exc:
            self.wrong[f"refused {what}: {str(exc)[:60]}"] += 1
            return None

    def seen(self, load: Load) -> dict | None:
        """Its need, as long as flexd's newest one is about this load."""
        need = self.home.view_of(load.device)
        return need if need and need["id"] == load.need else None

    def suggestion(self, load: Load) -> datetime | None:
        need = self.seen(load)
        if not need or need["state"] != "open" or not need["start_at"]:
            return None
        return datetime.fromisoformat(need["start_at"])

    def take(self, load: Load, start: datetime) -> bool:
        flexd = self.home.actions
        if self.meter and self.manner == "told":
            return True  # they set the timer, and the meter sees the start
        took = self.press("set", flexd.set_start, load.need, start.isoformat())
        return took is not None

    def says_it_runs(self, load: Load) -> None:
        flexd = self.home.actions
        self.press("running", flexd.running, load.need, source="page")

    def drier_of(self, load: Load) -> Load | None:
        found = [x for x in self.loads if x.dries == load.id and x.state == "waiting"]
        return found[0] if found and not found[0].need else None

    def with_dryer(self, load: Load, wishes: dict) -> Load | None:
        """Wash, then dry: one press for both."""
        dryer = self.drier_of(load) if self.follows else None
        if dryer:
            wishes["then"] = "dryer"
        return dryer

    # -- the life of a load --------------------------------------------------------------
    def put_in(self, load: Load, now: datetime) -> None:
        """Somebody stands at the machine with it."""
        first = self.by_id.get(load.dries)
        too_early = first is not None and first.state == "waiting"
        if self.inside[load.device] is not None or too_early or is_night(now):
            asks = self.asks and load.manner != "no_press"
            waits = load.need or is_night(now) or load.again and now < load.again
            if self.can_queue and asks and not waits:
                load.again = now + HOUR
                self.queue_up(load, first)
            return
        if self.can_queue and self.manner == "told":
            self.correct(load.device)
            if load.need and self.seen(load) is None:
                return  # its turn has not come
        self.inside[load.device] = load
        load.state, load.put_in = "loaded", now
        load.ready_by = self.due(now, load)
        if load.manner == "no_press":
            load.begins = awake(
                now + self.luck(load, "begins").choice([5, 30, 120]) * MINUTE
            )
        elif not self.asks:
            late = self.luck(load, "late").choice([90, 180, 360])
            late *= load.manner == "late"
            load.begins = awake(now + late * MINUTE)
        elif self.follows and load.need and load.device != "dryer":
            if self.meter and self.manner == "told":  # it sees the start
                self.decide(load, now)
            else:
                self.is_in(load, now)
        elif load.need:
            need = self.home.actions.need(load.need)
            if need["ready_by"]:
                load.ready_by = datetime.fromisoformat(need["ready_by"])
            self.solve()
            self.decide(load, now)
        else:
            self.announce(load, first, now)

    def correct(self, device: str) -> None:
        """flexd names a load that is not in there any more: they say that it is done."""
        need = self.home.view_of(device)
        known = (
            ("open", "set", "missed")
            if self.meter
            else ("open", "set", "missed", "running")
        )
        if need and need["state"] in known:
            shown = [x for x in self.loads if x.need == need["id"]]
            if shown and shown[0].state == "emptied":
                self.press("done", self.home.actions.done, need["id"])

    def queue_up(self, load: Load, first: Load | None) -> None:
        """One more load, before the machine is free."""
        wishes = {"source": "page", "program": load.program, "load": load.id}
        if first is not None:
            if first.need is None:
                return
            wishes["after"] = first.need
        flexd, dryer = self.home.actions, self.with_dryer(load, wishes)
        got = self.press("queue", flexd.announce, load.device, another=True, **wishes)
        if got is None:
            return
        load.need = got[0]["id"]
        if dryer:
            dryer.need = got[0]["then"]
        inside, view = self.inside[load.device], self.home.view_of(load.device)
        if inside and inside.state == "loaded" and view["id"] == inside.need:
            if view["better_now"]:  # they stand beside it
                self.says_it_runs(inside)
                inside.begins = self.home.now

    def announce(self, load: Load, first: Load | None, now: datetime) -> None:
        home, flexd = self.home, self.home.actions
        wishes = {"source": "page", "program": load.program}
        if load.manner == "other_program":
            others = [p for p in PROGRAMS[load.device] if p != load.program]
            wishes["program"] = others[0]
        waits = self.seen(first) if first else None
        if waits and waits["state"] in ("open", "set", "running"):
            wishes["after"] = waits["id"]
        known = self.home.view_of(load.device)
        if self.can_queue and not (
            self.follows and (known is None or known["ended_at"])
        ):
            wishes["another"] = True
        if self.follows and load.manner not in ("early", "late", "remember"):
            wishes["take"] = True
        dryer = self.with_dryer(load, wishes)
        got = self.press("announce", flexd.announce, load.device, **wishes)
        if got is None and "after" in wishes:
            del wishes["after"]
            got = self.press("announce", flexd.announce, load.device, **wishes)
        if load.manner == "double":
            home.now = now + MINUTE / 20
            self.press("announce", flexd.announce, load.device, **wishes)
        if got is None:
            load.begins = awake(now + 30 * MINUTE)
            return
        need, new = got
        if not new:
            self.wrong["flexd still had the load before"] += 1
            load.begins = awake(now + 10 * MINUTE)
            return
        load.need = need["id"]
        if dryer:
            dryer.need = need["then"]
        if need["ready_by"]:
            load.ready_by = datetime.fromisoformat(need["ready_by"])
        self.solve()  # they wait for the answer
        self.decide(load, now)

    def decide(self, load: Load, now: datetime) -> None:
        home, start = self.home, self.suggestion(load)
        if self.can_queue and self.seen(load) is None:
            if self.manner != "told":  # flexd believes another load in there
                load.begins = now
                return
            self.press("first", home.actions.go_first, load.need)
            self.solve()
            start = self.suggestion(load)
        if self.can_queue and load.dries:
            return  # they look again when they move it over
        need = self.home.actions.need(load.need)
        if need["state"] == "set":  # flexd has taken it for them
            load.begins = max(datetime.fromisoformat(need["chosen_start"]), now)
            load.shown.append(load.begins)
            if load.manner == "off_hour":
                off = self.luck(load, "hour").choice([-60, 60]) * MINUTE
                load.begins = max(load.begins + off, now + 5 * MINUTE)
            return
        if start is None:
            self.wrong["no time after announcing"] += 1
            return
        load.shown.append(start)
        if load.manner == "early":
            load.begins = now + 5 * MINUTE
        elif load.manner == "late":
            load.begins = awake(
                start + self.luck(load, "late").choice([90, 180, 360]) * MINUTE
            )
        elif load.manner == "remember":
            load.begins = start
        elif start <= home.now:
            load.begins = home.now
        elif self.take(load, start):
            load.begins = start
            if load.manner == "off_hour":
                start += self.luck(load, "hour").choice([-60, 60]) * MINUTE
                load.begins = max(start, now + 5 * MINUTE)

    def look_after(self, now: datetime) -> None:
        for load in sorted(filter(None, self.inside.values()), key=lambda x: x.device):
            if load.state == "loaded":
                self.wait_or_start(load, now)
            elif load.state == "running" and now >= load.end:
                self.is_finished(load, now)
            elif load.state == "finished":
                if now >= load.empty_at or self.is_in_the_way(load, now):
                    self.take_out(load, now)

    def wait_or_start(self, load: Load, now: datetime) -> None:
        first = self.by_id.get(load.dries)
        if load.begins is None:  # no time yet: they look again, and give up at last
            if (
                self.can_queue
                and first
                and (
                    first.state not in ("finished", "emptied")
                    or first.end + 15 * MINUTE > now
                    or is_night(now)
                )
            ):
                return
            if start := self.suggestion(load):
                if load.again and now < load.again:
                    return
                load.shown.append(start)
                if start <= now or self.take(load, start):
                    load.begins = max(start, now)
                elif self.can_queue:
                    load.again = now + HOUR
            elif now - load.put_in > 2 * HOUR:
                self.wrong["no time for two hours"] += 1
                load.begins = awake(now)
            return
        if now < load.begins:
            return
        if first:  # it has to be moved over
            if first.state not in ("finished", "emptied") or is_night(now):
                return
            if first.end + 15 * MINUTE > now:
                return
            if first.emptied is None:
                self.take_out(first, now)
            if self.next_one_too(load, now):
                return
        self.start(load, now)

    def next_one_too(self, load: Load, now: datetime) -> bool:
        """What was washed goes into the dryer, and the next one into the washer: one press."""
        if not self.follows or self.manner != "told" or self.meter:
            return False
        need = self.home.view_of("washer")
        (then,) = [x for x in self.loads if need and x.need == need["id"]] or [None]
        if not then or then.state != "waiting" or self.inside["washer"]:
            return False
        self.inside["washer"], then.state, then.put_in = then, "loaded", now
        then.ready_by = self.due(now, then)
        both = {"source": "page", "moved_over": True}
        self.start(load, now, says=False)
        self.is_in(then, now, **both)
        return True

    def is_in(self, load: Load, now: datetime, **more) -> None:
        """A load that waited, and they do what flexd says."""
        more = {"source": "page"} | more
        self.press("is in", self.home.actions.loaded, load.need, **more)
        self.solve()
        need = self.home.actions.need(load.need)
        if need["state"] == "set":
            load.begins = max(datetime.fromisoformat(need["chosen_start"]), now)
            load.shown.append(load.begins)

    def start(self, load: Load, now: datetime, says=True) -> None:
        if load.dries and load.need:  # its time counts from when there is washing
            if by := (self.seen(load) or {}).get("ready_by"):
                load.ready_by = datetime.fromisoformat(by)
        programs = DEVICE_TYPES[KIND[load.device]]
        (program,) = [p for p in programs if p.id == load.program]
        luck = self.luck(load, "run")
        more = luck.uniform(0.9, 1.1)
        course = [
            w * more for w in program.profile_w for _ in range(int(program.step_min))
        ]
        if load.manner == "pause":
            half = len(course) // 2
            rest = [3.0] * luck.choice([10, 30, 45])
            course = course[:half] + rest + course[half:]
        if load.manner == "abort":
            course = course[: luck.choice([20, 35])]
        load.state, load.start, load.course = "running", now, course
        load.end = now + len(course) * MINUTE
        says &= load.manner in ("told", "double", "pause", "early", "late")
        if says and load.need and not self.meter:
            thorough = luck.random() < 0.5 and load.manner != "told"
            need = self.seen(load)
            if self.can_queue:
                need = self.home.actions.need(load.need)
            if need and (thorough or need["state"] in ("open", "queued")):
                self.says_it_runs(load)

    def is_finished(self, load: Load, now: datetime) -> None:
        load.state = "finished"
        if load.manner in ("told", "double", "pause") and load.need:
            luck = self.luck(load, "after")
            presses = luck.random() < (0.9 if self.manner == "told" else 0.5)
            if presses and not self.follows:
                self.press("done", self.home.actions.done, load.need)
        wait = self.luck(load, "wait").choice([5, 10, 20, 60])
        if load.manner == "drum_left":
            wait = self.luck(load, "wait").choice([180, 300, 480])
        elif any(
            x.dries == load.id and x.state in ("waiting", "loaded") for x in self.loads
        ):
            wait = 180  # it is moved over when the dryer starts
        load.empty_at = awake(now + wait * MINUTE)

    def is_in_the_way(self, load: Load, now: datetime) -> bool:
        """Washing they had left for the dryer, which will not run within the hour, or
        while flexd says that the next load can go in."""
        if load.manner == "drum_left" or is_night(now) or now < load.end + 10 * MINUTE:
            return False
        dries = [x for x in self.loads if x.dries == load.id and x.need]
        at = self.suggestion(dries[0]) if dries else None
        if at is None or at > now + HOUR:
            return True
        need = self.home.view_of(load.device)
        return need is not None and need["state"] == "open" and need["id"] != load.need

    def take_out(self, load: Load, now: datetime) -> None:
        load.state, load.emptied = "emptied", now
        if self.follows and self.asks and load.device == "washer" and load.need:
            need = self.home.view_of("washer")
            # the next press says it as well: moved over, or the next one is in
            follows = any(x.dries == load.id and x.need for x in self.loads)
            follows |= need["id"] != load.need and need["state"] in ("open", "queued")
            if not follows and (
                self.manner == "told" or self.luck(load, "out").random() < 0.5
            ):
                self.press("taken out", self.home.actions.taken_out, load.need)
        if self.inside[load.device] is load:
            self.inside[load.device] = None

    # -- the car --------------------------------------------------------------------------
    def next_car(self, d: int) -> dict:
        """Comes home, needs so much, leaves; not always as planned."""
        draw = random.Random(f"car/{self.seed}/car/{d}")
        day, after = (BEGIN + timedelta(days=n) for n in (d, d + 1))
        hour = 13 if day.weekday() >= 5 else 17
        home = on(day, hour, 30) + draw.randrange(180) * MINUTE
        leave = on(after, 9 if after.weekday() >= 5 else 7)
        need = draw.choice([6000, 9000, 12000, 18000])
        if d == 1:
            home = on(day, 23, 15)
        if d == 2:
            leave = on(after, 5)
        return {"home": home, "leave": leave, "need": need, "got": 0.0}

    def ask_for_car(self, now: datetime) -> None:
        car = self.car
        if car is None or not car["home"] <= now < car["leave"]:
            return
        left = car["need"] - car["got"]
        if left > 50:
            demand = make_demand(
                id="car",
                source="car",
                type="ev",
                nominal_power_w=7400,
                p_min_w=1400,
                energy_target_wh=round(left),
                modulating=True,
                deadline=car["leave"],
                expires_at=car["leave"] + HOUR,
            )
            self.home.actions.register(demand)

    # -- the clock --------------------------------------------------------------------------
    def solve(self) -> None:
        if self.asks:
            self.cycles[self.home.solve()] += 1

    def run(self) -> None:
        home, at = self.home, BEGIN
        while at < self.end:
            home.now = in_real_time(at, timedelta(seconds=5))
            self.what_happens(home.now.replace(second=0))
            level = round(min(max(self.charge, 0.1), 1), 4)
            home.extra = {
                "soc_init": level,
                "soc_final": 0.5,
                "optimization_time_step": 15,
            }
            self.ask_for_car(home.now)
            self.solve()
            for m in range(15):
                now = home.now = in_real_time(at, m * MINUTE + timedelta(seconds=20))
                for load in self.loads:
                    if load.state == "waiting" and load.wanted <= now:
                        self.put_in(load, now)
                        home.now = now
                self.look_after(now)
                self.listen(now)
                if home.asked:
                    self.solve()
            self.look_at_the_plan(home.now)
            self.flows(at)
            at = in_real_time(at, STEP)
        home.registry.flush()
        home.loop.close()

    def look_at_the_plan(self, now: datetime) -> None:
        """What flexd suggests, and no person corrects on the way."""
        for load in self.loads:
            if load.device != "dryer" or not (start := self.suggestion(load)):
                continue
            first = self.by_id.get(load.dries)
            if start <= now and first and first.state in ("waiting", "loaded"):
                self.wrong["flexd: dry it now, before it is washed"] += 1
            (program,) = [p for p in DEVICE_TYPES["dryer"] if p.id == load.program]
            if load.manner != "other_program" and (
                is_night(start) or is_night(start + program.duration - MINUTE)
            ):
                self.wrong["flexd: dry it at night"] += 1

    def listen(self, now: datetime) -> None:
        """What the meters say, and what flexd tells the household."""
        if self.meter:
            for device, load in self.inside.items():
                runs = load and load.state == "running" and now < load.end
                begun = load.start.astimezone(UTC) if runs else now
                minute = int((now.astimezone(UTC) - begun) / MINUTE)
                # over by its course, too: a power cut in its first minute leaves none
                watts = load.course[minute] if runs and load.course[minute:] else 1.0
                self.home.actions.reading(device, watts)
            self.home.actions.tick()
        if self.follows and self.asks and now.minute % 5 == 0:
            for said in self.home.actions.news("phones")["new"]:
                if said["to"] == "household":
                    self.told.append(now.date())

    def what_happens(self, now: datetime) -> None:
        d = (now.date() - BEGIN.date()).days
        clock = now.hour, now.minute
        if clock == (12, 0) and d < self.days:
            self.car = self.next_car(d)
        self.home.emhass_is(away=d == 3 and 18 <= now.hour < 22)
        if clock == (14, 0) and d in (2, 4):  # an update, and a power cut
            for load in filter(None, self.inside.values()):
                if d == 4 and load.state == "running":
                    done = int((now - load.start) / MINUTE)
                    load.course, load.end, load.cut = load.course[:done], now, True
            self.home.registry.flush()
            self.home.restart()

    def flows(self, at: datetime) -> None:
        """What the plan makes the car and the battery do in this step."""
        home, now = self.home, self.home.now

        def watts(demand: str) -> float:
            shown, _ = home.actions.setpoint(demand, now)
            return shown.setpoint_w if shown else 0.0

        if self.car and self.car["home"] <= now < self.car["leave"]:
            left = max(self.car["need"] - self.car["got"], 0)
            self.car["got"] += min(watts("car") * STEP_H, left)
        battery = 0.0
        if home.view.usable(now):
            for begins, ends, power in home.view.column("P_batt", now):
                if begins <= now < ends:
                    battery = power
                    break
        flow = battery / 0.95 if battery > 0 else battery * 0.95
        after = self.charge - flow * STEP_H / 10000
        if 0.08 <= after <= 1.02:
            self.charge = after

    def by_day(self, counted: Counter) -> list[str]:
        days = [(BEGIN + timedelta(days=d)).date() for d in range(self.days)]
        loads = Counter(x.wanted.date() for x in self.loads)
        return [f"{counted[d]} for {loads[d]} loads" for d in days]

    def due(self, at: datetime, load: Load) -> datetime:
        """Ready by when, for what is loaded at `at`."""
        machines = self.home.devices.catalog.definitions
        rules = machines[load.device].deadline_rules
        rule = match_rule(rules or self.home.cfg.deadline_rules, at, TZ)
        return rule_times(rule, at, TZ)[1]

    def story(self) -> str:
        """What became of each load."""

        def said(at: datetime | None) -> str:
            return f"{at.astimezone(TZ):%a %H:%M}" if at else "-"

        lines = [
            "load device program manner | wanted in shown start end out | ready by"
        ]
        for x in self.loads:
            times = x.wanted, x.put_in, x.shown[-1] if x.shown else None
            times = " ".join(map(said, (*times, x.start, x.end, x.emptied)))
            wet = x.end and x.device == "washer" and x.emptied - x.end > HOUR
            late = " LATE" if x.end and x.ready_by and x.end > x.ready_by else ""
            who = f"{x.id} {x.device} {x.program} {x.manner}"
            lines.append(
                f"{who} | {times} | {said(x.ready_by)}{late}{' WET' if wet else ''}"
            )
        return "\n".join(lines)

    # -- what came of it --------------------------------------------------------------------
    def cost(self, starts: list[tuple[Load, datetime]]) -> float:
        """What these runs add to the bill, with the real weather, without the battery."""
        drawn = Counter()
        for load, start in starts:
            for i, watts in enumerate(load.course):
                drawn[(start + i * MINUTE - BEGIN) // STEP] += watts / 15
        total = 0.0
        for k, watts in drawn.items():
            at = BEGIN + k * STEP
            without = self.world.house(at) - self.world.sun(at, real=True)
            total += self.world.cost(at, without + watts) - self.world.cost(at, without)
        return round(total, 2)

    def result(self) -> dict:
        ran = [x for x in self.loads if x.start]
        # what somebody stops, or a power cut, is nobody's delay
        whole = [x for x in ran if not x.cut and x.manner != "abort"]
        stopped = [x for x in ran if x not in whole]
        judged = [x for x in self.loads if x.put_in and x.ready_by < self.end]
        judged = [x for x in judged if x not in stopped]
        in_time = [x for x in judged if x in whole and x.end <= x.ready_by + 5 * MINUTE]
        waits = [(x.start - x.wanted) / HOUR for x in ran]
        from_wish = [x for x in judged if x in whole and x.end <= self.due(x.wanted, x)]
        wet = [
            ((x.emptied or self.end) - x.end) / HOUR
            for x in ran
            if x.device == "washer" and x.manner != "drum_left"
        ]
        dryers = [x for x in ran if x.device == "dryer"]
        presses = self.presses.values()
        return {
            "loads": len(self.loads),
            "ran": len(ran),
            "stopped": len(stopped),
            "to be in time": len(judged),
            "ready in time": len(in_time),
            "late, by who had it": dict(
                Counter(x.manner for x in judged if x not in in_time)
            ),
            "in time by the hour of the wish": len(from_wish),
            "hours from wish to start": round(sum(waits) / max(len(waits), 1), 1),
            "suggestions for the night": sum(
                is_night(x.shown[0]) for x in ran if x.shown
            ),
            "washing wet for over an hour": sum(h > 1 for h in wet),
            "dryers at night": sum(
                is_night(x.start) or is_night(x.end) for x in dryers
            ),
            "presses a day": round(sum(presses) / max(len(presses), 1), 1),
            "presses": dict(self.pressed),
            # a normal day of the audit has three loads: dishes, and one washing to dry
            "presses by day": self.by_day(self.presses),
            "messages by day": self.by_day(Counter(self.told)),
            "cost": self.cost([(x, x.start) for x in ran]),
            "the same at once": self.cost([(x, x.put_in) for x in ran]),
            "cycles": dict(self.cycles),
            "wrong": dict(self.wrong),
        }


def play(
    manner: str, seed: int, days=7, emhass=None, tell=None, worth=None, meter=False
) -> dict:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as path:
        week = Week(Path(path), manner, seed, days, emhass, worth, meter)
        week.run()
        if tell:
            tell(week.story())
        return week.result()


if __name__ == "__main__":
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("manner", choices=["told", "people", "alone", "once"])
    ask.add_argument("seed", type=int)
    ask.add_argument("emhass", nargs="*", help="address and token")
    ask.add_argument("--days", type=int, default=7)
    ask.add_argument("--loads", action="store_true", help="what became of each")
    ask.add_argument("--worth", type=float, help="worth_waiting, else its default")
    ask.add_argument(
        "--meter", action="store_true", help="a power meter at each machine"
    )
    given = ask.parse_args()
    began = time.monotonic()
    tell = print if given.loads else None
    how = given.manner, given.seed, given.days, tuple(given.emhass) or None
    found = play(*how, tell, given.worth, given.meter)
    print(json.dumps(found, indent=1))
    print(f"{(time.monotonic() - began) / 60:.0f} min", file=sys.stderr)
