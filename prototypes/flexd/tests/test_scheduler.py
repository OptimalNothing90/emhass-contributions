import asyncio
import inspect
import threading
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import flexd.scheduler as sched_mod
from flexd.aggregator import grid_anchor
from flexd.config import StandingDefinition
from flexd.emhass_driver import PlanRejected
from flexd.plan_view import PlanView
from flexd.registry import Registry
from flexd.scheduler import Scheduler
from flexd.standing import StandingManager
from tests.conftest import (
    PROVIDER_DOC,
    file_provider,
    make_demand,
    read_crumb,
    write_provider_doc,
)
from tests.parts import live_demand_view

NOW = datetime(2026, 7, 5, 12, 0, tzinfo=timezone.utc)


class FakeDriver:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []
        self.kwargs = []  # what the scheduler handed the driver besides the payload

    async def run_cycle(self, payload, **kw):
        self.calls.append(payload)
        self.kwargs.append(kw)
        if self.error:
            raise self.error
        return self.result() if callable(self.result) else self.result

    async def dry_run(self, payload, *, timeout_s):
        if self.error:
            raise self.error
        return self.result["plan"]


class FakeView:
    def __init__(self):
        self.adopted = []
        self.generated_at = None
        self.adopted_at = None
        self.raw_plan = None

    loads = 0

    def column(self, name, now):
        return []

    def adopt(self, plan, mapping, now, schedule=None, loads=0):
        self.adopted.append((plan, mapping))

    def on_hours_elapsed(self, i, s, u):
        return 0.0

    def state(self, now):
        return "ok" if self.adopted else "no-run"

    def usable(self, now):
        return bool(self.adopted)

    usable_until = datetime.max.replace(tzinfo=timezone.utc)

    def demand_view(self, demand_id, now):
        return None

    def mapped_ids(self):
        return set(self.adopted[-1][1]) if self.adopted else set()


class FakeStanding:
    def materialize(self, now, elapsed_lookup, plan_starts=None):
        pass

    def accrue(self, now, elapsed_lookup):
        pass


PLAN = {
    "status": "ok",
    "generated_at": "2026-07-05T12:00:05Z",
    "emhass_schema_version": "1.0",
    # one slot on the 30-min grid anchored at NOW: what a solve for one demand returns
    # (the structural check rejects an empty plan, #1 Medium 9)
    "plan": [
        {"timestamp": "2026-07-05T12:00:00Z", "P_deferrable0": 2000},
        {"timestamp": "2026-07-05T12:30:00Z", "P_deferrable0": 0},
    ],
}


def plan_from(first, watts=(2000, 0), step_min=30):
    """PLAN with one record per value, starting at `first`."""
    times = [first + timedelta(minutes=step_min * i) for i in range(len(watts))]
    return {
        **PLAN,
        "plan": [
            {"timestamp": t.isoformat(), "P_deferrable0": w}
            for t, w in zip(times, watts)
        ],
    }


def plan_now():
    return plan_from(grid_anchor(datetime.now(timezone.utc), 30, "nearest"))


def make_scheduler(registry, driver, view, **kw):
    return Scheduler(
        **{
            "registry": registry,
            "driver": driver,
            "view": view,
            "standing": FakeStanding(),
            "timestep_min": 30,
            "horizon_steps": 48,
            "extra_runtime_params": {},
            **kw,
        }
    )


def _seed(registry, **kw):
    """A demand due four hours after NOW."""
    kw.setdefault("deadline", NOW + timedelta(hours=4))
    kw.setdefault("expires_at", NOW + timedelta(hours=5))
    return registry.upsert(make_demand(**kw))


def _seed_expired(registry):
    _seed(
        registry,
        id="old",
        deadline=NOW - timedelta(seconds=2),
        expires_at=NOW - timedelta(seconds=1),
    )


def _cycle_ends(error=None):
    """An on_cycle_end that records (state, swept ids, reason), then raises `error`."""
    seen = []

    async def on_end(state, swept_ids, reason):
        seen.append((state, list(swept_ids), reason))
        if error:
            raise error

    return seen, on_end


def _status_error(code: int, body: str):
    request = httpx.Request("POST", "http://emhass:5000/action/naive-mpc-optim")
    response = httpx.Response(code, text=body, request=request)
    return httpx.HTTPStatusError(f"HTTP {code}", request=request, response=response)


async def test_cycle_adopts_plan(registry):
    _seed(registry)
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(registry, driver, view)
    result = await s.run_once(now=NOW)
    assert result == "ok"
    assert len(view.adopted) == 1
    assert driver.calls[0]["number_of_deferrable_loads"] == 1


async def test_cycle_skips_without_demands(registry):
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(registry, driver, view)
    result = await s.run_once(now=NOW)
    assert result == "skipped"
    assert driver.calls == []


@pytest.mark.parametrize(
    "error, expected",
    [
        pytest.param(PlanRejected("no-run"), "rejected", id="plan rejected"),
        pytest.param(httpx.ConnectError("down"), "down", id="unreachable"),
        pytest.param(httpx.ReadTimeout("slow solve"), "down", id="timeout"),
        # a 5xx is EMHASS failing, not refusing the payload
        pytest.param(_status_error(502, "bad gateway"), "down", id="5xx"),
    ],
)
async def test_failed_solve_adopts_nothing(registry, error, expected):
    _seed(registry)
    view = FakeView()
    s = make_scheduler(registry, FakeDriver(error=error), view)
    assert await s.run_once(now=NOW) == expected
    assert view.adopted == []


async def test_expired_swept_and_reported(registry):
    _seed_expired(registry)
    seen, on_end = _cycle_ends()
    s = make_scheduler(
        registry, FakeDriver(result=PLAN), FakeView(), on_cycle_end=on_end
    )
    result = await s.run_once(now=NOW)
    assert result == "skipped"  # only demand was expired
    assert seen == [("skipped", ["old"], None)]


async def test_deleted_demand_funneled_into_on_cycle_end(registry):
    _seed(registry, id="withdrawn")
    registry.delete("withdrawn", source="loxone")
    seen, on_end = _cycle_ends()
    s = make_scheduler(
        registry, FakeDriver(result=PLAN), FakeView(), on_cycle_end=on_end
    )
    result = await s.run_once(now=NOW)
    assert result == "skipped"  # the only demand was deleted before the cycle ran
    assert seen == [("skipped", ["withdrawn"], None)]


async def test_notify_change_debounces(registry):
    # real-clock demand: debounced run_once uses utcnow(), a NOW-pinned demand would be expired
    registry.upsert(make_demand())
    driver, view = FakeDriver(result=plan_now), FakeView()
    s = make_scheduler(registry, driver, view)
    s.debounce_s = 0.05
    s.notify_change()
    s.notify_change()
    await asyncio.sleep(0.15)
    assert len(driver.calls) == 1  # two notifications, one solve


async def test_notify_change_from_thread(registry):
    # real-clock demand: debounced run_once uses utcnow(), a NOW-pinned demand would be expired
    registry.upsert(make_demand())
    driver, view = FakeDriver(result=plan_now), FakeView()
    s = make_scheduler(registry, driver, view)
    s.debounce_s = 0.05
    s.bind_loop(asyncio.get_running_loop())
    t = threading.Thread(target=s.notify_change)
    t.start()
    t.join()
    await asyncio.sleep(0.15)
    assert len(driver.calls) == 1


async def test_concurrent_run_once_serialized(registry):
    _seed(registry)
    gate = asyncio.Event()
    order = []

    class BlockingDriver:
        def __init__(self):
            self.calls = 0

        async def run_cycle(self, payload, **kw):
            self.calls += 1
            order.append(f"start{self.calls}")
            if self.calls == 1:
                await gate.wait()
            order.append(f"end{self.calls}")
            return PLAN

    s = make_scheduler(registry, BlockingDriver(), FakeView())
    t1 = asyncio.create_task(s.run_once(now=NOW))
    await asyncio.sleep(0.05)
    t2 = asyncio.create_task(s.run_once(now=NOW))
    await asyncio.sleep(0.05)
    gate.set()
    await asyncio.gather(t1, t2)
    assert order == ["start1", "end1", "start2", "end2"]  # strictly serialized


async def test_on_cycle_end_failure_keeps_result_and_redelivers(registry):
    _seed_expired(registry)
    calls = []

    async def flaky(state, swept_ids, reason):
        calls.append(list(swept_ids))
        if len(calls) == 1:
            raise RuntimeError("mqtt down")

    s = make_scheduler(
        registry, FakeDriver(result=PLAN), FakeView(), on_cycle_end=flaky
    )
    result = await s.run_once(now=NOW)
    assert result == "skipped"  # publish failure never changes the cycle result
    await s.run_once(now=NOW)
    assert calls[0] == ["old"]
    assert calls[1] == ["old"]  # redelivered after failure


async def test_crumb_written_on_skipped(registry, tmp_path):
    s = make_scheduler(
        registry,
        FakeDriver(result=PLAN),
        FakeView(),
        crumb_path=tmp_path / "last_cycle.json",
    )
    await s.run_once(now=NOW)
    data = read_crumb(tmp_path)
    assert data["result"] == "skipped"
    assert data["payload_sha256"] is None


# -- Codex review 2026-10-16 finding 3 / plan review finding 1: immediate OFF trigger --
async def test_notify_off_invokes_callback(registry):
    seen = []

    async def off(demand_id):
        seen.append(demand_id)

    s = make_scheduler(registry, FakeDriver(result=PLAN), FakeView(), on_demand_off=off)
    s.notify_off("dishwasher")
    await asyncio.sleep(0)
    assert seen == ["dishwasher"]


# -- Codex review 2026-10-16 finding 4: old plan credited until the real switch --
class RecordingStanding:
    def __init__(self):
        self.accrued = []
        self.materialized = []

    def accrue(self, now, elapsed_lookup):
        self.accrued.append(now)

    def materialize(self, now, elapsed_lookup, plan_starts=None):
        self.materialized.append(now)


class RecordingView(FakeView):
    def adopt(self, plan, mapping, now, schedule=None, loads=0):
        self.adopted.append((plan, mapping, now))


async def test_old_plan_accrued_to_adoption_instant_and_adopted_there(registry):
    _seed(registry)
    view, standing = RecordingView(), RecordingStanding()
    ticks = iter([NOW + timedelta(minutes=2, seconds=11)])  # the solver took 2:11
    s = make_scheduler(
        registry,
        FakeDriver(result=PLAN),
        view,
        standing=standing,
        clock=lambda: next(ticks),
    )
    assert await s.run_once(now=NOW) == "ok"
    assert standing.materialized == [NOW]  # demands built from cycle start
    assert standing.accrued == [
        NOW + timedelta(minutes=2, seconds=11)
    ]  # old plan credited until the switch
    assert view.adopted[0][2] == NOW + timedelta(
        minutes=2, seconds=11
    )  # new plan effective from the switch


async def test_no_accrue_or_adopt_when_plan_rejected(registry):
    _seed(registry)
    view, standing = RecordingView(), RecordingStanding()
    s = make_scheduler(
        registry,
        FakeDriver(error=PlanRejected("stale")),
        view,
        standing=standing,
        clock=lambda: NOW + timedelta(minutes=1),
    )
    assert await s.run_once(now=NOW) == "rejected"
    assert standing.accrued == []
    assert view.adopted == []


# -- plan review finding 3: the scheduler anchors the grid with the configured ts_round --
async def test_scheduler_passes_ts_round_to_aggregation(registry):
    # now 12:01, deadline 13:01: anchor 12:00 (nearest) -> end step 2; anchor 12:30 (last) -> 1
    _seed(
        registry,
        deadline=NOW + timedelta(hours=1, minutes=1),
        expires_at=NOW + timedelta(hours=2),
    )
    ends = {}
    for ts_round in ("nearest", "last"):
        driver = FakeDriver(result=PLAN)
        s = make_scheduler(registry, driver, FakeView(), ts_round=ts_round)
        await s.run_once(now=NOW + timedelta(minutes=1))
        ends[ts_round] = driver.calls[0]["end_timesteps_of_each_deferrable_load"][0]
    assert ends == {"nearest": 2, "last": 1}


# -- #1 Medium 9: the adopted plan must structurally match the submitted payload --
def _plan(records):
    return {**PLAN, "plan": records}


def _ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _three_records():
    return plan_from(NOW, (2000, 2000, 2000))


def _patched(index, **patch):
    plan = _three_records()
    plan["plan"][index].update(patch)
    return plan


def _without_timestamp():
    plan = _three_records()
    del plan["plan"][2]["timestamp"]
    return plan


def _non_object_record():
    plan = _three_records()
    plan["plan"][2] = None
    return plan


def _two_columns():
    """A good plan for up to two demands."""
    plan = _three_records()
    for record in plan["plan"]:
        record["P_deferrable1"] = 0
    return plan


async def _run_with_plan(registry, plan, demands=1):
    for n in range(demands):
        _seed(registry, id=f"load-{n}")
    view = FakeView()
    s = make_scheduler(registry, FakeDriver(result=plan), view)
    return await s.run_once(now=NOW), view


# -- Codex review 2026-10-17 finding 4: every record is validated before adoption, not
#    just the columns of the first and the step of the first two ---------------------
@pytest.mark.parametrize(
    "bad, demands",
    [
        pytest.param(plan_from(NOW), 2, id="no column for the second load"),
        # flexd runs a 30-min grid
        pytest.param(plan_from(NOW, step_min=15), 1, id="wrong step"),
        pytest.param(plan_from(NOW + timedelta(hours=2)), 1, id="anchored elsewhere"),
        # payload anchored at 12:00, plan at 12:30: a device due by 12:30 would be
        # told to run from 12:30
        pytest.param(plan_from(NOW + timedelta(minutes=30)), 1, id="a step late"),
        pytest.param(_plan([]), 1, id="no records"),
        # upstream serialises NaN as null (plan_store.serialize, v0.18.6); float(None)
        # would otherwise blow up at read or accrual time
        pytest.param(_patched(2, P_deferrable0=None), 1, id="null power"),
        pytest.param(_patched(1, P_deferrable0="2000"), 1, id="non-numeric power"),
        pytest.param(_patched(1, P_deferrable0=float("inf")), 1, id="infinite power"),
        pytest.param(
            _patched(2, timestamp=_ts(NOW + timedelta(minutes=75))),
            1,
            id="uneven spacing",
        ),
        pytest.param(
            _patched(2, timestamp="2026-07-05T13:00:00"), 1, id="naive timestamp"
        ),
        pytest.param(_without_timestamp(), 1, id="later record without timestamp"),
        pytest.param(_non_object_record(), 1, id="record that is no object"),
    ],
)
@pytest.mark.parametrize("is_first", [True, False])
async def test_invalid_plan_is_rejected_and_the_one_before_stays(
    registry, bad, demands, is_first
):
    good = _two_columns()
    driver = FakeDriver(result=good)
    for n in range(demands):
        _seed(registry, id=f"load-{n}")
    view = FakeView()
    s = make_scheduler(registry, driver, view)
    if not is_first:
        assert await s.run_once(now=NOW) == "ok"
    driver.result = bad
    # the same instant: a later one would reject every plan for its anchor alone
    assert await s.run_once(now=NOW) == "rejected"
    assert [plan for plan, *_ in view.adopted] == ([] if is_first else [good])


async def test_boundary_crossed_during_the_request_is_solved_again(registry):
    """12:14:59 rounds to 12:00, EMHASS received the request at 12:15:01."""
    _seed(registry)
    now = [NOW + timedelta(minutes=14, seconds=59)]

    def solve():
        now[0] = NOW + timedelta(minutes=15, seconds=2)
        return plan_from(NOW + timedelta(minutes=30))

    driver, view = FakeDriver(result=solve), FakeView()
    s = make_scheduler(registry, driver, view, clock=lambda: now[0])
    assert await s.run_once() == "ok"
    ends = [c["end_timesteps_of_each_deferrable_load"] for c in driver.calls]
    assert ends == [[8], [7]]  # the deadline at 16:00, seen from 12:00 and from 12:30
    assert view.adopted[0][1]["dishwasher"]["anchor"].startswith("2026-07-05T12:30")


async def test_pandas_style_iso_timestamps_with_millis_accepted(registry):
    # plan_store.serialize emits "2026-07-05T12:00:00.000Z"
    recs = [
        {
            "timestamp": (NOW + timedelta(minutes=30 * i)).strftime(
                "%Y-%m-%dT%H:%M:%S.000Z"
            ),
            "P_deferrable0": 2000.0,
        }
        for i in range(3)
    ]
    result, view = await _run_with_plan(registry, _plan(recs))
    assert result == "ok"


async def test_matching_plan_adopted(registry):
    plan = _plan(
        [
            {"timestamp": _ts(NOW), "P_deferrable0": 2000, "P_deferrable1": 0},
            {
                "timestamp": _ts(NOW + timedelta(minutes=30)),
                "P_deferrable0": 0,
                "P_deferrable1": 2000,
            },
        ]
    )
    result, view = await _run_with_plan(registry, plan, demands=2)
    assert result == "ok"


# -- #1 Lows: _pending_swept grew without bound across a long broker outage --
async def test_pending_swept_keeps_only_the_last_1000_ids(registry):
    _seed_expired(registry)
    seen, on_end = _cycle_ends(error=RuntimeError("broker down"))
    s = make_scheduler(
        registry, FakeDriver(result=PLAN), FakeView(), on_cycle_end=on_end
    )
    registry._queue_clear([f"ghost-{i}" for i in range(1500)])  # outage backlog
    await s.run_once(now=NOW)
    delivered = seen[0][1]
    assert len(delivered) == 1000
    assert delivered[-1] == "old"  # newest kept, oldest dropped
    assert delivered[0] == "ghost-501"


# -- e2e v0.18.6 observation 3: cycles fire just after each grid boundary instead of
#    drifting by the solve duration, so nearest/first/last all anchor the same step --
def test_next_cycle_delay_targets_boundary_plus_offset(registry):
    s = make_scheduler(registry, FakeDriver(result=PLAN), FakeView())
    assert s.cycle_offset_s == 5.0
    # mid-slot: wait for 12:30:05
    assert s.next_cycle_delay(NOW + timedelta(minutes=17)) == 13 * 60 + 5
    # on the boundary itself: 5 s into the slot
    assert s.next_cycle_delay(NOW) == 5.0
    # already past this boundary's offset: the next one
    assert s.next_cycle_delay(NOW + timedelta(seconds=5)) == 30 * 60
    assert s.next_cycle_delay(NOW + timedelta(seconds=6)) == 30 * 60 - 1


def test_next_cycle_delay_honours_configured_offset_and_step(registry):
    s = make_scheduler(
        registry,
        FakeDriver(result=PLAN),
        FakeView(),
        timestep_min=15,
        horizon_steps=96,
        cycle_offset_s=20,
    )
    assert s.next_cycle_delay(NOW + timedelta(minutes=7)) == 8 * 60 + 20


async def test_run_forever_sleeps_until_the_next_boundary(registry, monkeypatch):
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        raise asyncio.CancelledError  # one iteration is enough

    monkeypatch.setattr(sched_mod.asyncio, "sleep", fake_sleep)
    s = make_scheduler(
        registry,
        FakeDriver(result=PLAN),
        FakeView(),
        clock=lambda: NOW + timedelta(minutes=17),
    )
    try:
        await s.run_forever()
    except asyncio.CancelledError:
        pass
    assert delays == [13 * 60 + 5]
    assert s.last_result == "skipped"  # the startup cycle still ran first


# -- e2e v0.18.6 observation 2: a 4xx from EMHASS means the payload or configuration
#    was refused, not that EMHASS is unreachable --
async def test_emhass_4xx_is_rejected_and_logs_the_body(registry, caplog):
    _seed(registry)
    body = "<pre>ERROR: The passed data is either the wrong type</pre>" + "x" * 600
    driver, view = FakeDriver(error=_status_error(400, body)), FakeView()
    s = make_scheduler(registry, driver, view)
    with caplog.at_level("ERROR", logger="flexd.scheduler"):
        result = await s.run_once(now=NOW)
    assert result == "rejected"
    assert view.adopted == []
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "400" in logged
    assert "The passed data is either the wrong type" in logged
    assert "x" * 500 not in logged  # body truncated to 500 chars
    assert body[:500] in logged


# -- #1 Medium 11 remainder / Codex 2026-10-17 finding 3: the pending-clear queue
#    lives in the registry snapshot and survives a crash ---------------------------
async def test_pending_clear_survives_a_crash_and_is_delivered_after_restart(
    tmp_path,
):
    def boot():
        return Registry(tmp_path / "demands.json")

    reg = boot()
    _seed(reg, id="withdrawn")
    reg.delete("withdrawn", source="loxone")
    # crash inside the debounce window: no cycle ran, the process is gone
    del reg

    reg2 = boot()
    seen, on_end = _cycle_ends()
    s = make_scheduler(reg2, FakeDriver(result=PLAN), FakeView(), on_cycle_end=on_end)
    await s.run_once(now=NOW)
    assert seen == [("skipped", ["withdrawn"], None)]
    assert reg2.pending_clear_ids() == []  # delivered: nothing left for the next boot
    assert boot().pending_clear_ids() == []  # and the drain is on disk


async def test_pending_clear_kept_on_disk_while_delivery_fails(tmp_path):
    reg = Registry(tmp_path / "demands.json")
    _seed_expired(reg)
    _, on_end = _cycle_ends(error=RuntimeError("broker down"))
    s = make_scheduler(reg, FakeDriver(result=PLAN), FakeView(), on_cycle_end=on_end)
    await s.run_once(now=NOW)
    assert Registry(tmp_path / "demands.json").pending_clear_ids() == ["old"]


async def test_without_mqtt_the_pending_clear_queue_is_drained_each_cycle(tmp_path):
    reg = Registry(tmp_path / "demands.json")
    _seed(reg, id="withdrawn")
    reg.delete("withdrawn", source="loxone")
    s = make_scheduler(reg, FakeDriver(result=PLAN), FakeView())  # no on_cycle_end
    await s.run_once(now=NOW)
    assert reg.pending_clear_ids() == []  # nothing to deliver to: no perpetual queue


# -- #1 Lows: delete-then-re-register during an in-flight solve served the old
#    demand's setpoints until the next solve ------------------------------------------
async def test_demand_re_registered_after_the_solve_is_pending_until_next_adoption(
    registry, tmp_path
):
    view = PlanView(tmp_path / "adopted_plan.json", stale_after=timedelta(hours=2))
    _seed(registry)
    s = make_scheduler(registry, FakeDriver(result=PLAN), view)
    assert await s.run_once(now=NOW) == "ok"
    dv, status = live_demand_view(registry, view, "dishwasher", now=NOW)
    assert status == "ok" and dv.setpoint_w == 2000  # the planned slot is served

    # withdrawn and registered again (a different run) after the solve
    registry.delete("dishwasher", source="loxone")
    _seed(registry)
    dv, status = live_demand_view(
        registry, view, "dishwasher", now=NOW + timedelta(minutes=2)
    )
    assert (dv, status) == (None, "pending")  # not the old run's 2000 W

    # the next adoption plans the new run and serves it again
    assert await s.run_once(now=NOW + timedelta(minutes=10)) == "ok"
    dv, status = live_demand_view(
        registry, view, "dishwasher", now=NOW + timedelta(minutes=11)
    )
    assert status == "ok" and dv.setpoint_w == 2000


# -- Codex review 2026-10-17 finding 2: a standing demand materialised for the first
#    time in a cycle was "pending" after that cycle's successful solve, because its
#    wall-clock created_at was later than the pinned cycle instant ----------------------
async def test_first_time_standing_demand_is_served_after_its_first_solve(
    registry, tmp_path
):
    view = PlanView(tmp_path / "adopted_plan.json", stale_after=timedelta(hours=2))
    standing = StandingManager(
        [
            StandingDefinition(
                id="waterheater",
                nominal_power_w=2000,
                daily_hours=1,
                window="06:00-22:00",
            )
        ],
        ledger_path=tmp_path / "ledger.json",
        tz="UTC",
        registry=registry,
        timestep_min=30,
    )
    s = make_scheduler(registry, FakeDriver(result=PLAN), view, standing=standing)
    assert await s.run_once(now=NOW) == "ok"  # NOW is 12:00 UTC, inside the window
    dv, status = live_demand_view(
        registry, view, "waterheater", now=NOW + timedelta(minutes=1)
    )
    assert status == "ok"
    assert dv.setpoint_w == 2000


# -- runtime-params provider: fresh forecasts on every solve, no solve on stale data --


async def test_provider_params_are_sent_with_every_solve(registry, tmp_path):
    _seed(registry)
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        runtime_params_provider=file_provider(write_provider_doc(tmp_path)),
    )
    assert await s.run_once(now=NOW) == "ok"
    assert driver.calls[0]["pv_power_forecast"] == PROVIDER_DOC["pv_power_forecast"]
    assert "generated_at" not in driver.calls[0]
    driver.result = plan_from(NOW + timedelta(minutes=30))
    # a rewritten document is picked up by the next solve, not cached from boot
    write_provider_doc(
        tmp_path,
        generated_at=(NOW + timedelta(minutes=29)).isoformat(),
        first_step_start=(NOW + timedelta(minutes=30)).isoformat(),
        pv_power_forecast=[1] * 48,
    )
    assert await s.run_once(now=NOW + timedelta(minutes=30)) == "ok"
    assert driver.calls[1]["pv_power_forecast"] == [1] * 48


async def test_provider_overrides_static_extra_runtime_params(registry, tmp_path):
    _seed(registry)
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        extra_runtime_params={"soc_init": 0.5, "soc_final": 0.3},
        runtime_params_provider=file_provider(write_provider_doc(tmp_path)),
    )
    assert await s.run_once(now=NOW) == "ok"
    assert driver.calls[0]["soc_init"] == 0.62  # provider wins
    assert driver.calls[0]["soc_final"] == 0.3  # static scalar survives as fallback


async def test_provider_conflict_key_is_discarded_with_warning(
    registry, tmp_path, caplog
):
    _seed(registry)
    # def_total_hours is a one-entry list: exempt from the horizon length check
    # (flexd overrides it anyway), so the cycle must still solve
    doc = write_provider_doc(
        tmp_path, prediction_horizon=12, def_total_hours=[9], soc_init=0.7
    )
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(
        registry, driver, view, runtime_params_provider=file_provider(doc)
    )
    with caplog.at_level("WARNING"):
        assert await s.run_once(now=NOW) == "ok"
    payload = driver.calls[0]
    assert payload["prediction_horizon"] == 48
    assert "def_total_hours" not in payload
    assert payload["soc_init"] == 0.7
    warned = " ".join(
        r.getMessage() for r in caplog.records if r.levelname == "WARNING"
    )
    assert "prediction_horizon" in warned and "def_total_hours" in warned


async def test_stale_provider_skips_the_solve_and_keeps_the_adopted_plan(
    registry, tmp_path
):
    _seed(registry)
    driver, view = FakeDriver(result=PLAN), FakeView()
    seen, on_end = _cycle_ends()
    s = make_scheduler(
        registry,
        driver,
        view,
        runtime_params_provider=file_provider(write_provider_doc(tmp_path)),
        on_cycle_end=on_end,
        crumb_path=tmp_path / "last_cycle.json",
    )
    assert await s.run_once(now=NOW) == "ok"
    assert s.last_reason is None
    crumb = read_crumb(tmp_path)
    assert crumb["reason"] is None
    # document untouched for an hour: stale, no solve, old plan stays adopted
    result = await s.run_once(now=NOW + timedelta(hours=1))
    assert result == "stale_inputs"
    assert s.last_result == "stale_inputs"
    assert len(driver.calls) == 1
    assert len(view.adopted) == 1
    # the reason travels with the result: callback, attribute and crumb say the same
    assert seen[0] == ("ok", [], None)
    state, swept, reason = seen[1]
    assert (state, swept) == ("stale_inputs", [])
    assert "generated_at is 3690s old" in reason
    assert s.last_reason == reason
    crumb = read_crumb(tmp_path)
    assert crumb["result"] == "stale_inputs"
    assert crumb["reason"] == reason
    assert crumb["payload_sha256"] is None


async def test_missing_provider_document_reports_stale_inputs(registry, tmp_path):
    _seed(registry)
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        runtime_params_provider=file_provider(tmp_path / "absent.json"),
    )
    assert await s.run_once(now=NOW) == "stale_inputs"
    assert driver.calls == [] and view.adopted == []


async def test_provider_is_not_read_when_there_is_nothing_to_solve(registry, tmp_path):
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        runtime_params_provider=file_provider(tmp_path / "absent.json"),
    )
    assert await s.run_once(now=NOW) == "skipped"


async def test_provider_document_for_the_previous_step_is_stale_mid_slot(
    registry, tmp_path
):
    # re-solve 20 min into the 12:00 slot anchors on 12:30 (nearest); the document
    # is fresh by age but stamped 12:00: skip, and say so in the crumb
    _seed(registry)
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        runtime_params_provider=file_provider(
            write_provider_doc(tmp_path), max_age_s=1800
        ),
        crumb_path=tmp_path / "last_cycle.json",
    )
    assert await s.run_once(now=NOW + timedelta(minutes=20)) == "stale_inputs"
    assert driver.calls == []
    crumb = read_crumb(tmp_path)
    assert "12:00:00" in crumb["reason"] and "12:30:00" in crumb["reason"]


async def test_provider_step_check_follows_the_scheduler_ts_round(registry, tmp_path):
    # with ts_round=first the same 12:20 re-solve anchors at 12:00: the document fits
    _seed(registry)
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        ts_round="first",
        runtime_params_provider=file_provider(
            write_provider_doc(tmp_path), max_age_s=1800
        ),
    )
    assert await s.run_once(now=NOW + timedelta(minutes=20)) == "ok"


async def test_provider_list_of_the_wrong_length_is_stale_inputs(registry, tmp_path):
    _seed(registry)
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        runtime_params_provider=file_provider(
            write_provider_doc(tmp_path, load_power_forecast=[500] * 47)
        ),
        crumb_path=tmp_path / "last_cycle.json",
    )
    assert await s.run_once(now=NOW) == "stale_inputs"
    assert driver.calls == []  # never a short list at EMHASS
    crumb = read_crumb(tmp_path)
    assert "load_power_forecast" in crumb["reason"]
    assert "47" in crumb["reason"] and "48" in crumb["reason"]


async def test_last_reason_is_cleared_by_a_down_cycle_too(registry, tmp_path):
    # a reason belongs to its own cycle; a down cycle resets it
    _seed(registry)
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        runtime_params_provider=file_provider(tmp_path / "runtime-params.json"),
        crumb_path=tmp_path / "last_cycle.json",
    )
    assert await s.run_once(now=NOW) == "stale_inputs"
    write_provider_doc(tmp_path)
    driver.error = httpx.ConnectError("refused")
    assert await s.run_once(now=NOW) == "down"
    assert s.last_reason is None
    assert read_crumb(tmp_path)["reason"] is None


async def test_last_reason_is_cleared_by_the_next_good_cycle(registry, tmp_path):
    _seed(registry)
    driver, view = FakeDriver(result=PLAN), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        runtime_params_provider=file_provider(tmp_path / "runtime-params.json"),
    )
    assert await s.run_once(now=NOW) == "stale_inputs"  # not written yet
    assert "runtime-params.json" in s.last_reason
    write_provider_doc(tmp_path)
    assert await s.run_once(now=NOW) == "ok"
    assert s.last_reason is None


async def test_rejection_reason_reaches_crumb_and_cycle_end(registry, tmp_path):
    _seed(registry)
    seen, on_end = _cycle_ends()
    driver, view = FakeDriver(error=PlanRejected("the token was refused")), FakeView()
    s = make_scheduler(
        registry,
        driver,
        view,
        on_cycle_end=on_end,
        crumb_path=tmp_path / "last_cycle.json",
    )
    assert await s.run_once(now=NOW) == "rejected"
    assert s.last_reason == "the token was refused"
    assert read_crumb(tmp_path)["reason"] == "the token was refused"
    assert seen == [("rejected", [], "the token was refused")]


async def test_refused_payload_reason_names_the_status_not_the_token(
    registry, tmp_path
):
    _seed(registry)
    driver = FakeDriver(error=_status_error(400, "wrong type"))
    s = make_scheduler(
        registry, driver, FakeView(), crumb_path=tmp_path / "last_cycle.json"
    )
    assert await s.run_once(now=NOW) == "rejected"
    reason = read_crumb(tmp_path)["reason"]
    assert "HTTP 400" in reason
    assert "token" not in reason


async def test_more_loads_than_emhass_takes_is_a_rejection_with_a_reason(tmp_path):
    registry = Registry(tmp_path / "demands.json", max_demands=200)
    for i in range(101):
        registry.upsert(make_demand(id=f"pump-{i}"))
    driver = FakeDriver(result=PLAN)
    scheduler = make_scheduler(registry, driver, FakeView())
    assert await scheduler.run_once() == "rejected"
    assert "101 loads" in scheduler.last_reason
    assert driver.calls == []


async def test_changes_during_a_long_solve_ask_for_one_more_not_many(registry):
    release, solves = asyncio.Event(), []

    class Slow(FakeDriver):
        async def run_cycle(self, payload):
            solves.append(payload)
            await release.wait()
            raise PlanRejected("no matter")

    registry.upsert(make_demand())
    scheduler = make_scheduler(registry, Slow(), FakeView())
    scheduler.debounce_s = 0.01
    running = asyncio.create_task(scheduler.run_once())
    for _ in range(5):
        scheduler.notify_change()
        await asyncio.sleep(0.03)
    assert len(solves) == 1
    release.set()
    await running
    await asyncio.sleep(0.06)
    assert len(solves) == 2


async def test_who_waits_shares_the_cycle_that_comes_first(registry):
    cycles = []

    class Counting(FakeDriver):
        async def run_cycle(self, payload):
            cycles.append(payload)
            await asyncio.sleep(0.05)
            raise PlanRejected("no matter")

    registry.upsert(make_demand())
    scheduler = make_scheduler(registry, Counting(), FakeView())
    first, second = scheduler.next_cycle(), scheduler.next_cycle()
    assert first is second
    await scheduler.run_once()  # the regular one gets in before
    await first
    assert len(cycles) == 1
    assert scheduler.next_cycle() is not first


async def test_a_stopped_scheduler_leaves_emhass_alone(registry):
    called = []

    class Slow(FakeDriver):
        async def run_cycle(self, payload):
            called.append("begun")
            await asyncio.sleep(0.2)
            called.append("ended")

    registry.upsert(make_demand())
    view = FakeView()
    scheduler = make_scheduler(registry, Slow(), view)
    scheduler.debounce_s = 0.01
    scheduler.notify_change()
    await asyncio.sleep(0.05)
    waiting = scheduler.next_cycle()
    await scheduler.stop()
    scheduler.notify_change()
    await asyncio.sleep(0.3)
    assert called == ["begun"] and view.adopted == [] and waiting.done()


async def test_work_that_is_stopped_before_it_begins(registry):
    """Else Python says that it was never awaited."""
    s = make_scheduler(registry, FakeDriver(result=PLAN), FakeView())
    work = s.run_once()
    s._background(work, "a cycle")
    await s.stop()
    assert inspect.getcoroutinestate(work) == inspect.CORO_CLOSED
