"""Tests for skills/emhass-plan-explain/scripts/explain_plan.py.

Synthetic plan: 8 half-hour steps, one deferrable load that runs 2 steps in the
two cheapest hours, one battery that charges at night and discharges in the
evening. The shape mirrors GET /api/v1/plan at v0.21.0 (plan_store.serialize).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "emhass-plan-explain"
    / "scripts"
    / "explain_plan.py"
)

PRICES = [0.30, 0.10, 0.12, 0.25, 0.28, 0.35, 0.40, 0.20]
PV = [0, 0, 0, 500, 1500, 1200, 300, 0]
LOAD = [400, 400, 400, 600, 800, 1000, 900, 500]
DEF0 = [0, 3000, 3000, 0, 0, 0, 0, 0]
BATT = [0, -1000, -1000, 0, 0, 1000, 1000, 0]  # <0 charge, >0 discharge
SOC = [0.5, 0.6, 0.7, 0.7, 0.7, 0.6, 0.5, 0.5]


def _records(status="Optimal", with_prices=True, with_battery=True):
    recs = []
    for i in range(8):
        hh = i // 2
        mm = 30 * (i % 2)
        rec = {
            "timestamp": f"2026-10-17T{hh:02d}:{mm:02d}:00.000Z",
            "P_PV": PV[i],
            "P_Load": LOAD[i],
            "P_deferrable0": DEF0[i],
            "P_grid_pos": max(0, LOAD[i] + DEF0[i] - PV[i] - BATT[i]),
            "P_grid_neg": -max(0, PV[i] + BATT[i] - LOAD[i] - DEF0[i]),
            "optim_status": status,
            "cost_profit": -0.01 * (i + 1),
        }
        rec["P_grid"] = rec["P_grid_pos"] + rec["P_grid_neg"]
        if with_prices:
            rec["unit_load_cost"] = PRICES[i]
            rec["unit_prod_price"] = 0.08
        if with_battery:
            rec["P_batt"] = BATT[i]
            rec["SOC_opt"] = SOC[i]
        recs.append(rec)
    return recs


def _plan(**kw):
    return {
        "status": "ok",
        "generated_at": "2026-10-16T23:55:00Z",
        "emhass_schema_version": "1.2",
        "plan": _records(**kw),
    }


@pytest.fixture
def plan_file(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text(json.dumps(_plan()), encoding="utf-8")
    return p


# ---------------------------------------------------------------- parsing


def test_load_plan_accepts_api_envelope_and_bare_list(explain_plan_mod):
    env = explain_plan_mod.load_plan(_plan())
    bare = explain_plan_mod.load_plan(_records())
    assert len(env.records) == len(bare.records) == 8
    assert env.generated_at == "2026-10-16T23:55:00Z"


def test_no_run_envelope_is_reported(explain_plan_mod):
    plan = explain_plan_mod.load_plan(
        {
            "status": "no-run",
            "generated_at": None,
            "emhass_schema_version": None,
            "plan": None,
        }
    )
    assert plan.records == []
    text = explain_plan_mod.render(explain_plan_mod.analyze(plan))
    assert "no-run" in text


def test_timestep_minutes_derived_from_timestamps(explain_plan_mod):
    plan = explain_plan_mod.load_plan(_plan())
    assert explain_plan_mod.analyze(plan).step_minutes == 30


# -------------------------------------------------------- deferrable loads


def test_deferrable_summary_has_run_window_and_energy(explain_plan_mod):
    summary = explain_plan_mod.analyze(explain_plan_mod.load_plan(_plan()))
    d = summary.deferrables[0]
    assert d.index == 0
    assert d.on_steps == 2
    assert d.runs == [(1, 2)]  # contiguous step indices
    assert d.energy_kwh == pytest.approx(3.0)  # 3000 W * 2 * 0.5 h
    assert d.first_on == "00:30"
    assert d.last_off == "01:30"


def test_deferrable_never_runs_is_flagged(explain_plan_mod):
    recs = _records()
    for r in recs:
        r["P_deferrable0"] = 0
    summary = explain_plan_mod.analyze(explain_plan_mod.load_plan(recs))
    assert summary.deferrables[0].on_steps == 0
    text = explain_plan_mod.render(summary)
    assert "never" in text.lower()


def test_cheapest_hours_reasoning_when_prices_present(explain_plan_mod):
    summary = explain_plan_mod.analyze(explain_plan_mod.load_plan(_plan()))
    d = summary.deferrables[0]
    assert d.in_cheapest_window is True
    assert d.avg_price_on == pytest.approx(0.11)
    assert d.avg_price_all == pytest.approx(sum(PRICES) / 8)


def test_cheaper_unused_steps_are_listed(explain_plan_mod):
    recs = _records()
    # move the load to the two most expensive steps
    for r in recs:
        r["P_deferrable0"] = 0
    recs[5]["P_deferrable0"] = 3000
    recs[6]["P_deferrable0"] = 3000
    summary = explain_plan_mod.analyze(explain_plan_mod.load_plan(recs))
    d = summary.deferrables[0]
    assert d.in_cheapest_window is False
    assert d.cheaper_unused_steps[:2] == [1, 2]


def test_no_price_columns_disables_price_reasoning(explain_plan_mod):
    summary = explain_plan_mod.analyze(
        explain_plan_mod.load_plan(_plan(with_prices=False))
    )
    assert summary.deferrables[0].in_cheapest_window is None
    assert (
        "price" not in explain_plan_mod.render(summary).lower().split("deferrable")[0]
    )


# -------------------------------------------------------- config window check


def test_config_window_and_expected_steps_compare(explain_plan_mod):
    cfg = {
        "optimization_time_step": 30,
        "number_of_deferrable_loads": 1,
        "operating_hours_of_each_deferrable_load": [2],
        "start_timesteps_of_each_deferrable_load": [0],
        "end_timesteps_of_each_deferrable_load": [4],
    }
    summary = explain_plan_mod.analyze(explain_plan_mod.load_plan(_plan()), config=cfg)
    d = summary.deferrables[0]
    assert d.expected_steps == 4
    assert d.window == (0, 4)
    assert d.window_clamped is False
    assert any("4" in n and "2" in n for n in d.notes)  # fewer steps than configured


def test_config_window_beyond_horizon_is_clamped(explain_plan_mod):
    cfg = {
        "optimization_time_step": 30,
        "number_of_deferrable_loads": 1,
        "operating_hours_of_each_deferrable_load": [1],
        "start_timesteps_of_each_deferrable_load": [0],
        "end_timesteps_of_each_deferrable_load": [40],
    }
    summary = explain_plan_mod.analyze(explain_plan_mod.load_plan(_plan()), config=cfg)
    assert summary.deferrables[0].window_clamped is True


def test_run_outside_configured_window_is_noted(explain_plan_mod):
    cfg = {
        "optimization_time_step": 30,
        "number_of_deferrable_loads": 1,
        "operating_hours_of_each_deferrable_load": [1],
        "start_timesteps_of_each_deferrable_load": [4],
        "end_timesteps_of_each_deferrable_load": [8],
    }
    summary = explain_plan_mod.analyze(explain_plan_mod.load_plan(_plan()), config=cfg)
    assert any("outside" in n for n in summary.deferrables[0].notes)


# ---------------------------------------------------------------- battery


def test_battery_summary(explain_plan_mod):
    b = explain_plan_mod.analyze(explain_plan_mod.load_plan(_plan())).batteries[0]
    assert b.charge_kwh == pytest.approx(1.0)
    assert b.discharge_kwh == pytest.approx(1.0)
    assert b.soc_start == 0.5 and b.soc_end == 0.5
    assert b.soc_min == 0.5 and b.soc_max == 0.7
    assert b.charge_steps == [1, 2]
    assert b.discharge_steps == [5, 6]


def test_battery_grid_charging_is_detected(explain_plan_mod):
    b = explain_plan_mod.analyze(explain_plan_mod.load_plan(_plan())).batteries[0]
    assert b.grid_charge_steps == [1, 2]  # PV is 0 while charging


def test_multi_battery_columns(explain_plan_mod):
    recs = _records(with_battery=False)
    for i, r in enumerate(recs):
        r["P_batt"] = BATT[i] * 2
        r["P_batt_0"] = BATT[i]
        r["P_batt_1"] = BATT[i]
        r["SOC_opt_0"] = SOC[i]
        r["SOC_opt_1"] = SOC[i]
    summary = explain_plan_mod.analyze(explain_plan_mod.load_plan(recs))
    assert [b.index for b in summary.batteries] == [0, 1]


def test_no_battery_columns_means_no_battery_section(explain_plan_mod):
    summary = explain_plan_mod.analyze(
        explain_plan_mod.load_plan(_plan(with_battery=False))
    )
    assert summary.batteries == []


# ------------------------------------------------------------- status / grid


def test_non_optimal_status_is_surfaced_first(explain_plan_mod):
    summary = explain_plan_mod.analyze(
        explain_plan_mod.load_plan(_plan(status="Infeasible"))
    )
    assert summary.optim_status == "Infeasible"
    text = explain_plan_mod.render(summary)
    assert text.splitlines()[0].startswith("STATUS")
    assert "Infeasible" in text.splitlines()[0]


def test_relaxed_status_is_explained(explain_plan_mod):
    summary = explain_plan_mod.analyze(
        explain_plan_mod.load_plan(_plan(status="Optimal (Relaxed)"))
    )
    assert "relaxed" in explain_plan_mod.render(summary).lower()


def test_grid_totals(explain_plan_mod):
    g = explain_plan_mod.analyze(explain_plan_mod.load_plan(_plan())).grid
    assert g.import_kwh > 0
    assert g.export_kwh >= 0
    assert g.peak_import_w == 4400  # step 1: 400 + 3000 + 1000 charge, PV 0


# ------------------------------------------------------------- last-run


def test_last_run_is_merged(explain_plan_mod):
    last = {
        "status": "ok",
        "timestamp": "2026-10-16T23:55:00Z",
        "action": "naive-mpc-optim",
        "stage_times": {"optim_solve": 1.2, "publish": 0.1},
        "duration_total_seconds": 2.5,
        "emhass_version": "0.21.0",
        "schema_version": "1.0",
        "infeasible": False,
        "error_message": None,
    }
    summary = explain_plan_mod.analyze(
        explain_plan_mod.load_plan(_plan()), last_run=last
    )
    text = explain_plan_mod.render(summary)
    assert "naive-mpc-optim" in text and "2.5" in text


def test_last_run_error_message_is_shown(explain_plan_mod):
    last = {
        "status": "error",
        "action": "dayahead-optim",
        "error_message": "solver exploded",
    }
    text = explain_plan_mod.render(
        explain_plan_mod.analyze(explain_plan_mod.load_plan(_plan()), last_run=last)
    )
    assert "solver exploded" in text


# ------------------------------------------------------------------- CLI


def _run_cli(*args):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *map(str, args)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_cli_prints_summary(plan_file):
    proc = _run_cli(plan_file)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Deferrable load 0" in proc.stdout
    assert "Battery" in proc.stdout


def test_cli_json_output(plan_file):
    proc = _run_cli(plan_file, "--json")
    data = json.loads(proc.stdout)
    assert data["deferrables"][0]["on_steps"] == 2


def test_cli_exit_one_when_status_not_optimal(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text(json.dumps(_plan(status="Infeasible")), encoding="utf-8")
    assert _run_cli(p).returncode == 1


def test_cli_missing_file_exits_two(tmp_path):
    assert _run_cli(tmp_path / "nope.json").returncode == 2


# -- Codex review 2026-10-17 finding 7: price ties and modulating loads ----------------


def test_equal_price_slots_count_as_cheapest(explain_plan_mod):
    recs = _records()
    # steps 1, 2 and 7 share the lowest price; the load runs in 2 and 7, which is as
    # cheap as any other choice of two steps
    for r in recs:
        r["P_deferrable0"] = 0
    recs[1]["unit_load_cost"] = 0.10
    recs[2]["unit_load_cost"] = 0.10
    recs[7]["unit_load_cost"] = 0.10
    recs[2]["P_deferrable0"] = 3000
    recs[7]["P_deferrable0"] = 3000
    d = explain_plan_mod.analyze(explain_plan_mod.load_plan(recs)).deferrables[0]
    assert d.in_cheapest_window is True
    assert d.cheaper_unused_steps == []


def _modulating_cfg(hours=1.0):
    return {
        "optimization_time_step": 30,
        "number_of_deferrable_loads": 1,
        "nominal_power_of_deferrable_loads": [1000],
        "operating_hours_of_each_deferrable_load": [hours],
        "treat_deferrable_load_as_semi_cont": [False],
        "start_timesteps_of_each_deferrable_load": [0],
        "end_timesteps_of_each_deferrable_load": [0],
    }


def test_modulating_load_is_judged_by_energy_not_slots(explain_plan_mod):
    # 1000 W for 1 h asked; 500 W over four half-hour steps delivers exactly 1 kWh
    recs = _records()
    for r in recs:
        r["P_deferrable0"] = 0
    for i in (1, 2, 3, 4):
        recs[i]["P_deferrable0"] = 500
    d = explain_plan_mod.analyze(
        explain_plan_mod.load_plan(recs), config=_modulating_cfg()
    ).deferrables[0]
    assert d.expected_kwh == pytest.approx(1.0)
    assert d.expected_steps is None  # slot counting is for constant-nominal loads
    assert not any("steps" in n and "config asks" in n for n in d.notes)


def test_modulating_load_short_on_energy_is_noted(explain_plan_mod):
    recs = _records()
    for r in recs:
        r["P_deferrable0"] = 0
    recs[1]["P_deferrable0"] = 500
    recs[2]["P_deferrable0"] = 500  # 0.5 kWh of the 1 kWh asked
    d = explain_plan_mod.analyze(
        explain_plan_mod.load_plan(recs), config=_modulating_cfg()
    ).deferrables[0]
    assert any("kWh" in n and "0.50" in n and "1.00" in n for n in d.notes)


def test_constant_nominal_load_still_counts_slots(explain_plan_mod):
    cfg = _modulating_cfg(hours=2.0)
    cfg["treat_deferrable_load_as_semi_cont"] = [True]
    d = explain_plan_mod.analyze(
        explain_plan_mod.load_plan(_plan()), config=cfg
    ).deferrables[0]
    assert d.expected_steps == 4
    assert any("config asks for 4" in n for n in d.notes)


# -- Codex review 2026-10-17 finding 9: malformed records are CLI errors ----------------


def test_null_record_is_rejected_at_the_boundary(explain_plan_mod):
    with pytest.raises((TypeError, ValueError)):
        explain_plan_mod.load_plan({"plan": [None]})


def test_non_object_record_is_rejected_at_the_boundary(explain_plan_mod):
    with pytest.raises((TypeError, ValueError)):
        explain_plan_mod.load_plan([{"timestamp": "2026-10-17T00:00:00Z"}, 42])


def test_cli_null_record_exits_two_without_traceback(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text(json.dumps({"plan": [None]}), encoding="utf-8")
    proc = _run_cli(p)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "ERROR" in proc.stdout
    assert "Traceback" not in proc.stderr


def test_cli_scalar_root_exits_two(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text("42", encoding="utf-8")
    proc = _run_cli(p)
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr


# ---------------------------------------------------------------- v0.21.0


def test_incumbent_status_is_usable(explain_plan_mod):
    summary = explain_plan_mod.analyze(
        explain_plan_mod.load_plan(_plan(status="Optimal (Incumbent)"))
    )
    assert summary.optim_status in explain_plan_mod.OK_STATUSES
    assert "best plan" in explain_plan_mod.render(summary)


def test_energy_uses_step_duration_of_a_shortened_first_step(explain_plan_mod):
    records = _records()
    records[0]["P_deferrable0"] = 3000
    for i, rec in enumerate(records):
        rec["step_duration_seconds"] = 600 if i == 0 else 1800
    summary = explain_plan_mod.analyze(explain_plan_mod.load_plan(records))
    # 3 kW for 10 min + 2 x 30 min
    assert summary.deferrables[0].energy_kwh == pytest.approx(3.5)
    assert summary.horizon_hours == pytest.approx(4.0)  # the grid, not the sum
    assert any("step_duration_seconds" in n for n in summary.notes)


@pytest.fixture
def api_server():
    """Local stand-in for EMHASS: serves the plan only with the right token."""
    seen: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            ok = seen[-1] == "Bearer test-token-0123456789"
            self.send_response(200 if ok else 401)
            self.end_headers()
            if ok:
                self.wfile.write(json.dumps(_plan()).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/api/v1/plan", seen
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("how", ["env", "option"])
def test_token_is_sent_as_bearer(api_server, how):
    url, seen = api_server
    env = {k: v for k, v in os.environ.items() if k != "EMHASS_API_TOKEN"}
    args = [sys.executable, str(SCRIPT), url]
    if how == "env":
        env["EMHASS_API_TOKEN"] = "test-token-0123456789"
    else:
        args += ["--token", "test-token-0123456789"]
    proc = subprocess.run(args, capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert seen == ["Bearer test-token-0123456789"]


def test_missing_token_is_explained(api_server):
    url, _ = api_server
    env = {k: v for k, v in os.environ.items() if k != "EMHASS_API_TOKEN"}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), url], capture_output=True, text=True, env=env
    )
    assert proc.returncode == 2
    assert "EMHASS_API_TOKEN" in proc.stdout


@pytest.mark.parametrize("stamp", [float("nan"), 1e20])
def test_unusable_epoch_timestamp_does_not_crash(explain_plan_mod, stamp):
    records = _records()
    for rec in records:
        rec["timestamp"] = stamp
    summary = explain_plan_mod.analyze(
        explain_plan_mod.load_plan(records), config={"optimization_time_step": "30"}
    )
    assert summary.step_minutes == 30
