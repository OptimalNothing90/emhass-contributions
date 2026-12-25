"""Plan assertions for the shared-instance phases of the compose e2e run.

Usage: python tests/e2e/check_fixed.py FLEXD_URL thermal+demand|thermal|battery
Exit 0 when every check passes. Prints one PASS/FAIL line per check.
"""

import json
import sys
import urllib.request

STEP_H = 0.5


def main(url: str, phase: str) -> int:
    with urllib.request.urlopen(f"{url}/api/v1/plan", timeout=10) as resp:
        records = json.load(resp)["plan"]
    if not records:
        print(f"FAIL ({phase}) the plan has no records")
        return 1
    loads = sorted(k for k in records[0] if k.startswith("P_deferrable"))
    kwh = {k: sum(r[k] for r in records) * STEP_H / 1000 for k in loads}
    expected = {
        "thermal+demand": ["P_deferrable0", "P_deferrable1"],
        "thermal": ["P_deferrable0"],
        "battery": [],
    }[phase]
    checks = [
        ("status Optimal", {r["optim_status"] for r in records} == {"Optimal"}, ""),
        ("loads in the plan", loads == expected, f"{loads}"),
    ]
    if "P_deferrable0" in expected:
        room = [r["predicted_temp_heater0"] for r in records]
        checks.append(("the heater runs", kwh.get("P_deferrable0", 0) > 1, f"{kwh}"))
        checks.append(("the room stays warm", min(room) >= 18.99, f"min {min(room)}"))
    if "P_deferrable1" in expected:
        on = [r["P_deferrable1"] for r in records if r["P_deferrable1"] > 0]
        checks.append(("the demand gets 2 x 2000 W", on == [2000, 2000], f"{on}"))
    if phase == "battery":
        checks.append(
            (
                "battery planned",
                all(isinstance(r.get("P_batt"), (int, float)) for r in records),
                "",
            )
        )
    for name, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'} ({phase}) {name} {detail}")
    return 0 if all(ok for _, ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
