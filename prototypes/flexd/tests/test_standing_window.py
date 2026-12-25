"""F2: a standing demand gets its full hours, from the first minute of its window."""

import logging
import math
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from flexd.aggregator import grid_anchor
from flexd.config import StandingDefinition
from tests.parts import load_config
from flexd.plan_view import PlanView
from flexd.registry import Registry
from flexd.scheduler import Scheduler
from flexd.standing import StandingManager
from tests.parts import live_demand_view
from tests.test_scheduler import FakeDriver, FakeView, make_scheduler

PERTH = ZoneInfo("Australia/Perth")
BERLIN = ZoneInfo("Europe/Berlin")
POOL = StandingDefinition(
    id="pool", nominal_power_w=850, daily_hours=10, window="07:00-17:00"
)


class House:
    """flexd's scheduler, ledger and plan view on a clock that runs minute by minute. The
    solver starts the demand as early as its window allows."""

    def __init__(self, tmp_path, defn, tz, *, offset_s, ts_round="first", step_min=30):
        self.defn, self.step = defn, timedelta(minutes=step_min)
        self.now, self.ts_round = None, ts_round
        self.registry = Registry(tmp_path / "demands.json")
        self.standing = StandingManager(
            [defn],
            ledger_path=tmp_path / "ledger.json",
            tz=str(tz),
            registry=self.registry,
            timestep_min=step_min,
        )
        self.view = PlanView(
            tmp_path / "plan.json", stale_after=2 * self.step, timestep=self.step
        )
        self.payloads, self.late, self.turns_late = [], False, None
        self.scheduler = Scheduler(
            registry=self.registry,
            driver=self,
            view=self.view,
            standing=self.standing,
            timestep_min=step_min,
            horizon_steps=48,
            extra_runtime_params={},
            clock=lambda: self.now,
            ts_round=ts_round,
            cycle_offset_s=offset_s,
        )

    async def run_cycle(self, payload, last_generated_at=None):
        self.payloads.append((self.now, payload))
        if self.turns_late is not None and self.now >= self.turns_late:
            self.late = True
        (hours,) = payload["operating_hours_of_each_deferrable_load"]
        (start,) = payload["start_timesteps_of_each_deferrable_load"]
        (end,) = payload["end_timesteps_of_each_deferrable_load"]
        need = math.ceil(hours / (self.step / timedelta(hours=1)) - 1e-9)
        # like EMHASS: a single block that is running is pinned to step 0, any other may
        # be placed where it likes
        (block,) = payload.get("set_deferrable_load_single_constant", [False])
        (running,) = payload.get("def_current_state", [False])
        first = start if not self.late or (block and running) else end - need
        anchor = grid_anchor(self.now, self.step // timedelta(minutes=1), self.ts_round)
        return {
            "generated_at": self.now.isoformat(),
            "plan": [
                {
                    "timestamp": (anchor + i * self.step).isoformat(),
                    "P_deferrable0": 850 if first <= i < first + need else 0,
                }
                for i in range(48)
            ],
        }

    async def live(self, since: datetime, until: datetime) -> list[datetime]:
        """Run the house; the minutes in which the device was told to run."""
        self.now, on = since, []
        while self.now < until:
            await self.scheduler.run_once()
            wake = self.now + timedelta(
                seconds=self.scheduler.next_cycle_delay(self.now)
            )
            while self.now < min(wake, until):
                view, _ = live_demand_view(
                    self.registry, self.view, self.defn.id, now=self.now
                )
                if view and view.on:
                    on.append(self.now)
                self.now += timedelta(minutes=1)
            self.now = wake
        return on

    def ledger(self) -> dict[str, float]:
        return {k: e["elapsed_h"] for k, e in self.standing._ledger.items()}


@pytest.mark.parametrize("ts_round", ["first", "nearest", "last"])
async def test_ten_hours_in_a_ten_hour_window(tmp_path, ts_round):
    """LesIT1's pool, issue #1: 850 W, 10 h, 07:00-17:00, cycles 20 minutes after each
    half hour. The window used to close with 9.67 h, every day."""
    house = House(tmp_path, POOL, PERTH, offset_s=1200, ts_round=ts_round)
    day = datetime(2026, 11, 6, tzinfo=PERTH)
    on = await house.live(day + timedelta(minutes=20), day + timedelta(hours=18))
    assert len(on) == 600
    assert (on[0], on[-1]) == (
        day + timedelta(hours=7),
        day + timedelta(hours=16, minutes=59),
    )
    assert house.ledger()["pool:2026-11-06"] == pytest.approx(10.0)
    seeded = [now for now, _ in house.payloads if now < day + timedelta(hours=7)]
    assert seeded == [day + timedelta(hours=6, minutes=50)]  # one cycle early, not more


async def test_default_offset_is_whole_too(tmp_path):
    house = House(tmp_path, POOL, PERTH, offset_s=5, ts_round="nearest")
    day = datetime(2026, 11, 6, tzinfo=PERTH)
    on = await house.live(day + timedelta(seconds=5), day + timedelta(hours=18))
    assert len(on) == pytest.approx(600, abs=1)
    assert house.ledger()["pool:2026-11-06"] == pytest.approx(10.0, abs=0.01)


@pytest.mark.parametrize(
    "window, day, opens_utc, hours",
    [
        # opens at local midnight: seeded on the day before
        ("00:00-04:00", (2026, 7, 6), "2026-07-05T22:00", 4),
        # spans midnight
        ("22:00-02:00", (2026, 7, 6), "2026-07-06T20:00", 4),
        # the nights of the clock changes: 23 and 25 hours, 01:00-05:00 is 3 h and 5 h
        ("01:00-05:00", (2026, 3, 29), "2026-03-29T00:00", 3),
        ("01:00-05:00", (2026, 10, 25), "2026-10-24T23:00", 5),
        ("23:00-04:00", (2026, 10, 24), "2026-10-24T21:00", 6),
        # opens in the hour that does not exist; 01:30 to 04:30 by the sun
        ("02:30-04:30", (2026, 3, 29), "2026-03-29T00:30", 2),
    ],
)
async def test_windows_around_midnight_and_clock_changes(
    tmp_path, window, day, opens_utc, hours
):
    defn = POOL.model_copy(
        update={"window": tuple(window.split("-")), "daily_hours": hours}
    )
    house = House(tmp_path, defn, BERLIN, offset_s=1200)
    opens = datetime.fromisoformat(opens_utc).replace(tzinfo=UTC)
    since = opens - timedelta(hours=3) + timedelta(minutes=20)
    on = await house.live(since, opens + timedelta(hours=hours + 2))
    assert len(on) == hours * 60
    assert on[0] == opens
    key = "pool:" + datetime(*day).date().isoformat()
    assert house.ledger()[key] == pytest.approx(hours)


async def test_two_nights_are_two_entries(tmp_path):
    defn = POOL.model_copy(update={"window": ("22:00", "06:00"), "daily_hours": 2})
    house = House(tmp_path, defn, BERLIN, offset_s=5)
    begin = datetime(2026, 7, 6, 20, 0, 5, tzinfo=BERLIN)
    on = await house.live(begin, begin + timedelta(hours=27, minutes=55))
    assert len(on) == pytest.approx(235, abs=2)  # the clock stops at 23:55
    ledger = house.ledger()
    assert ledger["pool:2026-07-06"] == pytest.approx(2, abs=0.01)
    assert ledger["pool:2026-07-07"] > 1.4  # counted up to the last cycle


def test_done_and_correct_mean_the_window_that_is_open(tmp_path):
    defn = POOL.model_copy(update={"window": ("22:00", "06:00")})
    house = House(tmp_path, defn, BERLIN, offset_s=5)
    after_midnight = datetime(2026, 7, 7, 1, 0, tzinfo=BERLIN)
    house.standing.materialize(now=after_midnight, elapsed_lookup=lambda *_: 0.0)
    house.standing.correct("pool", now=after_midnight, remaining_wh=850)
    house.standing.materialize(now=after_midnight, elapsed_lookup=lambda *_: 0.0)
    assert house.registry.get("pool").energy_target_wh == pytest.approx(850)
    house.standing.mark_done("pool", now=after_midnight)
    assert house.standing._ledger["pool:2026-07-06"]["done"] is True
    assert house.registry.get("pool") is None
    # the evening's window is another day and not done
    evening = datetime(2026, 7, 7, 21, 45, tzinfo=BERLIN)
    house.standing.materialize(now=evening, elapsed_lookup=lambda *_: 0.0)
    assert house.registry.get("pool").window_start is not None


# -- one block -------------------------------------------------------------------------------


async def test_half_a_block_goes_on_at_once(tmp_path):
    """interruptible: false, 2 h of 4 delivered. The rest is due now: a later, cheaper
    hour would split the block, and EMHASS must not look for one."""
    defn = POOL.model_copy(
        update={"window": ("08:00", "20:00"), "daily_hours": 4, "interruptible": False}
    )
    house = House(tmp_path, defn, BERLIN, offset_s=5)
    day = datetime(2026, 7, 6, tzinfo=BERLIN)
    await house.live(day + timedelta(hours=8, seconds=5), day + timedelta(hours=10))
    house.now = day + timedelta(hours=10, seconds=5)
    house.payloads.clear()
    await house.scheduler.run_once()
    ((_, payload),) = house.payloads
    assert payload["set_deferrable_load_single_constant"] == [True]
    assert payload["def_current_state"] == [True]
    assert payload["operating_hours_of_each_deferrable_load"] == [2.0]
    assert payload["start_timesteps_of_each_deferrable_load"] == [0]
    assert payload["end_timesteps_of_each_deferrable_load"] == [20]  # today, 20:00


async def test_a_block_that_has_not_begun_may_wait(tmp_path):
    defn = POOL.model_copy(
        update={"window": ("08:00", "20:00"), "daily_hours": 4, "interruptible": False}
    )
    house = House(tmp_path, defn, BERLIN, offset_s=5)
    house.late = True
    day = datetime(2026, 7, 6, tzinfo=BERLIN)
    on = await house.live(
        day + timedelta(hours=7, seconds=5), day + timedelta(hours=21)
    )
    first = next(p for _, p in house.payloads)
    assert "def_current_state" not in first
    assert len(on) == pytest.approx(240, abs=1)
    gaps = {b - a for a, b in zip(on, on[1:])}
    assert max(gaps) < timedelta(minutes=2)  # one piece, across eight solves


@pytest.mark.parametrize("ts_round", ["first", "nearest", "last"])
async def test_a_running_block_is_not_moved_by_a_solver_that_prefers_later(
    tmp_path, ts_round
):
    """It began at 08:00. From then on the solver would rather run at the end of the day:
    only the reported state keeps the block in one piece, and it gets no minute more."""
    defn = POOL.model_copy(
        update={"window": ("08:00", "20:00"), "daily_hours": 4, "interruptible": False}
    )
    house = House(tmp_path, defn, BERLIN, offset_s=1200, ts_round=ts_round)
    house.turns_late = datetime(2026, 7, 6, 8, 10, tzinfo=BERLIN)
    day = datetime(2026, 7, 6, tzinfo=BERLIN)
    on = await house.live(
        day + timedelta(hours=7, minutes=20), day + timedelta(hours=21)
    )
    assert len(on) == 240
    assert (on[0], on[-1]) == (
        day + timedelta(hours=8),
        day + timedelta(hours=11, minutes=59),
    )


async def test_after_an_outage_the_rest_is_not_forced_to_start_at_once(tmp_path):
    defn = POOL.model_copy(
        update={"window": ("08:00", "20:00"), "daily_hours": 4, "interruptible": False}
    )
    house = House(tmp_path, defn, BERLIN, offset_s=5)
    day = datetime(2026, 7, 6, tzinfo=BERLIN)
    await house.live(day + timedelta(hours=8, seconds=5), day + timedelta(hours=10))
    house.now = day + timedelta(
        hours=13, seconds=5
    )  # EMHASS was away, the plan ran out
    house.payloads.clear()
    await house.scheduler.run_once()
    ((_, payload),) = house.payloads
    assert "def_current_state" not in payload
    assert payload["set_deferrable_load_single_constant"] == [True]


# -- the ledger counts what was served --------------------------------------------------------


@pytest.mark.parametrize("how", ["done", "corrected to 0"])
async def test_nothing_is_credited_after_a_withdrawal(tmp_path, how):
    """Seeded at 06:50, withdrawn at 06:55: the old plan still shows the 07:00 slot."""
    house = House(tmp_path, POOL, PERTH, offset_s=1200)
    day = datetime(2026, 11, 6, tzinfo=PERTH)
    house.now = day + timedelta(hours=6, minutes=50)
    await house.scheduler.run_once()
    house.now += timedelta(minutes=5)
    if how == "done":
        house.standing.mark_done("pool", now=house.now)
    else:
        house.standing.correct("pool", now=house.now, remaining_wh=0)
    on = await house.live(house.now, day + timedelta(hours=9))
    assert on == []
    assert house.ledger()["pool:2026-11-06"] == 0


async def test_the_next_window_is_seeded_while_the_last_one_is_still_open(tmp_path):
    """07:00-06:55 with 20 h: the old window is satisfied, the new one opens in ten
    minutes."""
    defn = POOL.model_copy(update={"window": ("07:00", "06:55"), "daily_hours": 20})
    house = House(tmp_path, defn, PERTH, offset_s=1200)
    day = datetime(2026, 11, 6, tzinfo=PERTH)
    on = await house.live(
        day + timedelta(hours=6, minutes=50), day + timedelta(hours=33)
    )
    assert day + timedelta(hours=31) in on  # 07:00 of the next day


# -- the timer ---------------------------------------------------------------------------------


def test_start_between_a_boundary_and_its_offset(registry):
    """Step 30 min, offset 1200 s, start 05:05: 05:20, not 05:50."""
    s = make_scheduler(registry, FakeDriver(), FakeView(), cycle_offset_s=1200)
    at = datetime(2026, 11, 6, 5, 5, tzinfo=PERTH)
    assert s.next_cycle_delay(at) == 15 * 60
    assert s.next_cycle_delay(at + timedelta(minutes=15)) == 30 * 60
    assert s.next_cycle_delay(at - timedelta(minutes=5)) == 20 * 60
    # an offset beyond a step names the same instants: 05:10, 05:40, ...
    s = make_scheduler(registry, FakeDriver(), FakeView(), cycle_offset_s=2400)
    assert s.next_cycle_delay(at) == 5 * 60


# -- config ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "offset, window, warns",
    [
        (1200, "07:00-17:00", "leave less room than cycle_offset_s"),
        (1200, "07:00-17:30", None),
        (5, "07:00-17:00", None),
        (5, "07:00-16:00", "do not fit into the whole steps"),
        (5, "07:10-17:10", "do not fit into the whole steps"),
        (1200, "22:00-08:00", "leave less room"),
    ],
)
def test_warning_when_the_window_has_no_room(tmp_path, caplog, offset, window, warns):
    path = tmp_path / "flexd.yaml"
    path.write_text(
        f"cycle_offset_s: {offset}\nstanding_demands:\n  - {{id: pool, "
        f"nominal_power_w: 850, daily_hours: 10, window: '{window}'}}\n",
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING):
        load_config(path)
    text = " ".join(caplog.text.split())
    assert (warns in text) if warns else ("standing demand" not in text)
