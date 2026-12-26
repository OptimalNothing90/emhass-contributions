import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from flexd.aggregator import grid_anchor
from flexd.config import StandingDefinition
from flexd.models import Demand
from flexd.plan_view import PlanView
from flexd.registry import Registry
from flexd.standing import StandingManager
from tests.conftest import record_disk_writes
from tests.test_scheduler import FakeDriver, make_scheduler, plan_from

BERLIN = ZoneInfo("Europe/Berlin")
# 2026-07-05 12:00 UTC == 14:00 Berlin, inside an 06:00-22:00 window
NOON_UTC = datetime(2026, 7, 5, 12, 0, tzinfo=timezone.utc)
NIGHT_UTC = datetime(2026, 7, 5, 22, 0, tzinfo=timezone.utc)  # 00:00 Berlin next day

DEF = StandingDefinition(
    id="waterheater", nominal_power_w=3000, daily_hours=5, window="06:00-22:00"
)
PUMP = StandingDefinition(
    id="pump", nominal_power_w=750, daily_hours=4, window="06:00-22:00", modulating=True
)


def mk(tmp_path, defs=(DEF,), timestep_min=30):
    reg = Registry(tmp_path / "demands.json")
    mgr = StandingManager(
        list(defs),
        ledger_path=tmp_path / "ledger.json",
        tz="Europe/Berlin",
        registry=reg,
        timestep_min=timestep_min,
    )
    return reg, mgr


def served(hours):
    """An elapsed_lookup: the load was on for `hours` in the asked interval."""
    return lambda i, s, u: hours


def _ledger(tmp_path) -> dict:
    return json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))


def test_materializes_inside_window(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(0.0))
    d = reg.get("waterheater")
    assert d is not None
    assert d.source == "config"
    assert d.energy_target_wh == 5 * 3000
    # expires at today's window end: 22:00 Berlin == 20:00 UTC
    assert d.expires_at == datetime(2026, 7, 5, 20, 0, tzinfo=timezone.utc)
    assert d.deadline == d.expires_at


def test_not_materialized_outside_window(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NIGHT_UTC, served(0.0))
    assert reg.get("waterheater") is None


def test_elapsed_reduces_remaining(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(2.0))
    assert reg.get("waterheater").energy_target_wh == 3 * 3000  # 5h target - 2h accrued


def test_accrual_accumulates_across_cycles(tmp_path):
    reg, mgr = mk(tmp_path)
    intervals = []

    def lookup(i, s, u):
        intervals.append((s, u))
        return 0.5

    mgr.materialize(now=NOON_UTC, elapsed_lookup=lookup)
    assert reg.get("waterheater").energy_target_wh == 4.5 * 3000
    later = NOON_UTC + timedelta(minutes=30)
    mgr.materialize(now=later, elapsed_lookup=lookup)
    assert reg.get("waterheater").energy_target_wh == 4.0 * 3000  # 0.5 + 0.5 accrued
    # first interval starts at window start (06:00 Berlin == 04:00 UTC), second at last accrual
    assert intervals[0] == (datetime(2026, 7, 5, 4, 0, tzinfo=timezone.utc), NOON_UTC)
    assert intervals[1] == (NOON_UTC, later)


def test_same_now_does_not_double_accrue(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(2.0))
    mgr.materialize(
        now=NOON_UTC, elapsed_lookup=lambda i, s, u: 99.0
    )  # empty interval: not called
    assert reg.get("waterheater").energy_target_wh == 3 * 3000


def test_correction_rebases_target(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(2.0))
    mgr.correct("waterheater", remaining_wh=3000, now=NOON_UTC)
    # override = 1 + elapsed_h(2) = 3h day target; remaining = 3 - 2 = 1h
    mgr.materialize(
        now=NOON_UTC, elapsed_lookup=lambda i, s, u: 99.0
    )  # no new accrual (same now)
    assert reg.get("waterheater").energy_target_wh == 1 * 3000


def test_correct_to_zero_removes_demand(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(0.0))
    assert reg.get("waterheater") is not None
    mgr.correct("waterheater", remaining_wh=0, now=NOON_UTC)  # "nothing left today"
    mgr.materialize(NOON_UTC, served(0.0))
    assert reg.get("waterheater") is None  # override 0.0 must not be discarded as falsy


def test_satisfied_target_removes_registry_entry(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(2.0))
    assert reg.get("waterheater") is not None
    later = NOON_UTC + timedelta(hours=1)
    mgr.materialize(later, served(3.0))  # total 5h == target
    assert reg.get("waterheater") is None  # stale instance must not keep soliciting


def test_done_today_skips_until_midnight(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(0.0))
    mgr.mark_done("waterheater", now=NOON_UTC)
    assert reg.get("waterheater") is None  # removed
    mgr.materialize(NOON_UTC, served(0.0))
    assert reg.get("waterheater") is None  # not re-upserted
    # next Berlin day 07:00 == 05:00 UTC on 07-06
    next_day = datetime(2026, 7, 6, 5, 0, tzinfo=timezone.utc)
    mgr.materialize(next_day, served(0.0))
    assert reg.get("waterheater") is not None


def test_ledger_survives_restart(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.mark_done("waterheater", now=NOON_UTC)
    reg2, mgr2 = mk(tmp_path)
    mgr2.materialize(NOON_UTC, served(0.0))
    assert reg2.get("waterheater") is None


def test_target_fully_consumed_not_materialized(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(5.0))
    assert reg.get("waterheater") is None


def test_squatted_id_degrades_one_demand_not_the_cycle(tmp_path):
    other = StandingDefinition(
        id="bbb-heater", nominal_power_w=1000, daily_hours=2, window="06:00-22:00"
    )
    reg, mgr = mk(tmp_path, defs=(DEF, other))
    # a dynamic demand squats the standing id before materialize runs
    reg.upsert(
        Demand(
            id="waterheater",
            source="loxone",
            energy_target_wh=1000,
            nominal_power_w=2000,
            deadline=NOON_UTC + timedelta(hours=4),
            expires_at=NOON_UTC + timedelta(hours=4),
        )
    )
    mgr.materialize(NOON_UTC, served(0.0))  # must not raise
    assert reg.get("bbb-heater") is not None  # sibling still materialized
    assert reg.get("waterheater").source == "loxone"  # squatter untouched


def test_naive_last_accrual_tolerated(tmp_path):
    # a hand-edited or legacy ledger may carry a naive last_accrual string
    (tmp_path / "ledger.json").write_text(
        json.dumps(
            {
                "waterheater:2026-07-05": {
                    "done": False,
                    "day_target_override_h": None,
                    "elapsed_h": 1.0,
                    "last_accrual": "2026-07-05T11:00:00",  # naive: treated as UTC
                }
            }
        ),
        encoding="utf-8",
    )
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(0.0))  # must not crash
    assert reg.get("waterheater") is not None


def test_past_day_ledger_keys_pruned(tmp_path):
    (tmp_path / "ledger.json").write_text(
        json.dumps(
            {
                "waterheater:2026-07-03": {
                    "done": True,
                    "day_target_override_h": None,
                    "elapsed_h": 5.0,
                    "last_accrual": None,
                }
            }
        ),
        encoding="utf-8",
    )
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(0.0))
    saved = _ledger(tmp_path)
    assert "waterheater:2026-07-03" not in saved
    assert "waterheater:2026-07-05" in saved


def test_unknown_id_correct_raises(tmp_path):
    reg, mgr = mk(tmp_path)
    with pytest.raises(KeyError):
        mgr.correct("not-a-standing-id", remaining_wh=3000, now=NOON_UTC)
    with pytest.raises(KeyError):
        mgr.mark_done("not-a-standing-id", now=NOON_UTC)


def test_live_cycle_instants_accrue_against_real_plan(tmp_path):
    # end-to-end for #1 HIGH 1: the scheduler's since/until are wall-clock instants a
    # few seconds past the grid; with the real PlanView the ledger must still shrink
    # (on main this left energy_target_wh at the full 15000 Wh every cycle).
    reg, mgr = mk(tmp_path)
    view = PlanView(tmp_path / "adopted.json", stale_after=timedelta(hours=2))
    plan = plan_from(NOON_UTC, (3000, 3000, 0))
    mapping = {"waterheater": {"slot": 0, "clamped": False, "nominal_power_w": 3000}}
    view.adopt(plan, mapping, now=NOON_UTC)

    c1 = NOON_UTC + timedelta(seconds=7)  # 12:00:07
    c2 = NOON_UTC + timedelta(minutes=30, seconds=12)  # 12:30:12
    mgr.materialize(now=c1, elapsed_lookup=view.on_hours_elapsed)
    mgr.materialize(now=c2, elapsed_lookup=view.on_hours_elapsed)

    on_seconds = (c2 - NOON_UTC).total_seconds()  # heater on from 12:00:00 to 12:30:12
    expected_remaining_h = 5 - on_seconds / 3600
    assert reg.get("waterheater").energy_target_wh == pytest.approx(
        expected_remaining_h * 3000
    )


# -- Codex review 2026-10-16 finding 4: accrue the old plan up to the real switch --
def test_accrue_only_updates_ledger_without_materializing(tmp_path):
    reg, mgr = mk(tmp_path)
    mgr.accrue(now=NOON_UTC, elapsed_lookup=lambda i, s, u: 1.5)
    assert reg.get("waterheater") is None  # accrue never touches the registry
    mgr.materialize(
        now=NOON_UTC + timedelta(minutes=1), elapsed_lookup=lambda i, s, u: 0.0
    )
    assert reg.get("waterheater").energy_target_wh == pytest.approx((5 - 1.5) * 3000)


async def test_energy_accounting_across_a_real_plan_switch(tmp_path):
    modulating = DEF.model_copy(update={"modulating": True})
    reg, mgr = mk(tmp_path, defs=(modulating,))
    view = PlanView(
        tmp_path / "adopted.json",
        stale_after=timedelta(hours=2),
        timestep=timedelta(minutes=30),
    )
    plans = [
        plan_from(NOON_UTC, [3000] * 3),
        plan_from(NOON_UTC + timedelta(minutes=30), [1500] * 3),
        plan_from(NOON_UTC + timedelta(hours=1), [1500] * 3),
    ]
    ticks = iter(
        [
            NOON_UTC + timedelta(minutes=2),
            NOON_UTC + timedelta(minutes=31, seconds=30),
            NOON_UTC + timedelta(minutes=61),
        ]
    )
    s = make_scheduler(
        reg,
        FakeDriver(result=lambda: plans.pop(0)),
        view,
        standing=mgr,
        clock=lambda: next(ticks),
    )

    await s.run_once(now=NOON_UTC)  # adopt A at 12:02
    # A credited 12:02-12:30 and 12:30-12:31:30; adopt B at 12:31:30
    await s.run_once(now=NOON_UTC + timedelta(minutes=30))
    # B credited 12:31:30-13:00 at 1500/3000 before this solve
    await s.run_once(now=NOON_UTC + timedelta(hours=1))
    expected_elapsed_h = 28 / 60 + 1.5 / 60 + 28.5 / 60 * 0.5
    assert reg.get("waterheater").energy_target_wh == pytest.approx(
        (5 - expected_elapsed_h) * 3000, abs=1.0
    )


def test_standing_modulating_flag_reaches_demand(tmp_path):
    reg, mgr = mk(tmp_path, defs=(PUMP,))
    mgr.materialize(NOON_UTC, served(0.0))
    assert reg.get("pump").modulating is True


# -- #1 Medium 2: ledger gets the registry's lock + tmp/bak discipline --
@pytest.mark.parametrize(
    "broken",
    ['{"waterheater:2026-07-05": {"done": tr', "[1, 2, 3]"],
    ids=["torn write", "not an object"],
)
def test_broken_ledger_falls_back_to_bak(tmp_path, broken):
    reg, mgr = mk(tmp_path)
    mgr.mark_done("waterheater", now=NOON_UTC)  # first save
    mgr.correct("waterheater", remaining_wh=3000, now=NOON_UTC)  # done into .bak
    assert (tmp_path / "ledger.json.bak").exists()
    (tmp_path / "ledger.json").write_text(broken, encoding="utf-8")
    reg2, mgr2 = mk(tmp_path)
    mgr2.materialize(NOON_UTC, served(0.0))
    assert reg2.get("waterheater") is None  # today's done flag recovered from .bak


def test_correct_waits_for_materialize_to_finish(tmp_path):
    # REST threadpool `correct` vs event-loop `materialize`: the read-modify-write on the
    # ledger must be serialized, or the correction lands in a dict the prune just dropped.
    reg, mgr = mk(tmp_path)
    entered, release = threading.Event(), threading.Event()

    def slow_lookup(i, s, u):
        entered.set()
        release.wait(timeout=5)
        return 0.0

    t_mat = threading.Thread(
        target=mgr.materialize, kwargs=dict(now=NOON_UTC, elapsed_lookup=slow_lookup)
    )
    t_mat.start()
    assert entered.wait(timeout=5)
    t_cor = threading.Thread(
        target=mgr.correct,
        args=("waterheater",),
        kwargs=dict(remaining_wh=3000, now=NOON_UTC),
    )
    t_cor.start()
    t_cor.join(timeout=0.3)
    assert t_cor.is_alive()  # blocked behind materialize
    release.set()
    t_mat.join(timeout=5)
    t_cor.join(timeout=5)
    assert not t_cor.is_alive()
    mgr.materialize(NOON_UTC, served(0.0))
    assert reg.get("waterheater").energy_target_wh == 1 * 3000  # correction applied


def test_concurrent_ledger_writers_no_corruption(tmp_path):
    reg, mgr = mk(tmp_path)
    errors = []

    def worker():
        try:
            for k in range(30):
                mgr.correct("waterheater", remaining_wh=float(k) * 3000, now=NOON_UTC)
                mgr.materialize(NOON_UTC, served(0.0))
        except Exception as exc:  # noqa: BLE001 — any exception is the failure signal
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    saved = _ledger(tmp_path)
    assert "waterheater:2026-07-05" in saved
    assert not list(tmp_path.glob("*.tmp"))  # no leftover temp files


# -- #1 Lows: the ledger write fsyncs before the swap --
def test_ledger_save_fsyncs_before_replace(tmp_path, monkeypatch):
    events = record_disk_writes(monkeypatch)
    reg, mgr = mk(tmp_path)
    mgr.mark_done("waterheater", now=NOON_UTC)
    assert events and events[0][0] == "fsync"


# -- #1 Lows: a correction's energy was turned into hours at the CLIENT's power and
#    back into energy at the DEFINITION's power ---------------------------------------
def test_correction_energy_is_scaled_at_the_definition_power(tmp_path, caplog):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(0.0))
    with caplog.at_level(logging.WARNING, logger="flexd.standing"):
        hours = mgr.correct(
            "waterheater", remaining_wh=3000, nominal_power_w=2000, now=NOON_UTC
        )
    assert hours == 1.0  # 3000 Wh / 3000 W (definition), not 3000 / 2000 = 1.5
    ledger = _ledger(tmp_path)
    (entry,) = ledger.values()
    assert entry["day_target_override_h"] == 1.0
    mgr.materialize(NOON_UTC, served(0.0))
    assert reg.get("waterheater").energy_target_wh == 3000  # what the client asked for
    assert any("2000" in r.message and "3000" in r.message for r in caplog.records)


def test_correction_with_matching_power_logs_no_warning(tmp_path, caplog):
    _, mgr = mk(tmp_path)
    with caplog.at_level(logging.WARNING, logger="flexd.standing"):
        assert (
            mgr.correct(
                "waterheater", remaining_wh=3000, nominal_power_w=3000, now=NOON_UTC
            )
            == 1.0
        )
        # within 1 % is a rounding difference, not a misconfiguration
        mgr.correct(
            "waterheater", remaining_wh=3000, nominal_power_w=3020, now=NOON_UTC
        )
    assert [r for r in caplog.records if "correction" in r.message] == []


def test_correction_returns_hours_at_the_definition_power(tmp_path):
    _, mgr = mk(tmp_path)
    assert mgr.correct("waterheater", remaining_wh=4500, now=NOON_UTC) == 1.5


# -- issue #4: one extra slot for non-modulating standing demands ---------------------
async def test_served_whole_slots_do_not_round_up_to_an_extra_slot(tmp_path):
    """Cycles 30 s after the boundary, adoption 5 s later, three 15-min ON slots at
    650 W = the whole 0.75 h day target. The ledger ends a few seconds short of three
    slots; the payloads must ask for 3, 2, 1 slots and then nothing, not 3, 3, 2, 1."""
    heater = StandingDefinition(
        id="heater", nominal_power_w=650, daily_hours=0.75, window="06:00-22:00"
    )
    reg, mgr = mk(tmp_path, defs=(heater,), timestep_min=15)
    view = PlanView(
        tmp_path / "adopted.json",
        stale_after=timedelta(hours=2),
        timestep=timedelta(minutes=15),
    )
    on_until = NOON_UTC + timedelta(minutes=45)  # ON 12:00, 12:15, 12:30

    def solve(start):
        anchor = grid_anchor(start, 15, "nearest")
        powers = [
            650 if anchor + timedelta(minutes=15 * i) < on_until else 0
            for i in range(8)
        ]
        return plan_from(anchor, powers, 15)

    driver = FakeDriver()
    cycle_starts = [NOON_UTC + timedelta(minutes=15 * i, seconds=30) for i in range(4)]
    switches = iter(start + timedelta(seconds=5) for start in cycle_starts)
    s = make_scheduler(
        reg,
        driver,
        view,
        standing=mgr,
        timestep_min=15,
        horizon_steps=8,
        clock=lambda: next(switches),
        cycle_offset_s=30,
    )

    results = []
    for start in cycle_starts:
        driver.result = solve(start)
        results.append(await s.run_once(now=start))

    # the premise: three served slots were credited from 12:00:35, not from 12:00:00
    ledger = _ledger(tmp_path)
    assert ledger["heater:2026-07-05"]["elapsed_h"] == pytest.approx(0.75 - 35 / 3600)
    requested_h = [
        p["operating_hours_of_each_deferrable_load"][0] for p in driver.calls
    ]
    assert requested_h == pytest.approx([0.75, 0.5, 0.25])
    # 12:45:30: the residual under a slot is not a fourth one; target satisfied
    assert results[-1] == "skipped"
    assert reg.get("heater") is None


@pytest.mark.parametrize(
    "remaining_h, materialized_h",
    [
        (1.125, 1.125),  # 2 slots + 7.5 min on the 30-min grid: kept, aggregator ceils
        (1.025, 1.0),  # 2 slots + 90 s: accounting noise, dropped
    ],
)
def test_residual_tolerance_boundary(tmp_path, remaining_h, materialized_h):
    reg, mgr = mk(tmp_path)
    mgr.materialize(NOON_UTC, served(5 - remaining_h))
    assert reg.get("waterheater").energy_target_wh == pytest.approx(
        materialized_h * 3000
    )


def test_modulating_standing_demand_keeps_the_exact_residual(tmp_path):
    reg, mgr = mk(tmp_path, defs=(PUMP,))
    mgr.materialize(NOON_UTC, served(4 - 0.01))
    assert reg.get("pump").energy_target_wh == pytest.approx(0.01 * 750)
