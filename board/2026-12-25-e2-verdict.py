#!/usr/bin/env python3
"""2026-12-25: package E2 is done, verdict "build it".

EPIC-EVCC keeps its column: the work towards real hardware is open.
Idempotent: marker-guarded append.
"""

from __future__ import annotations

from lib import append_to_body_idempotent, find_item, load_items, save_items

MARKER = "## Spike 2026-12-25 (E2)"
NOTE = (
    "flexd can be the server behind evcc's OPTIMIZER_URI. In a simulation (evcc nightly "
    "with evcc-io/evcc#37274, EMHASS v0.21.0) the charger followed the EMHASS plan "
    "through five 15-minute slots; after flexd was killed evcc kept the plan for 30 "
    "minutes and then reached the target with its own planner. The adapter is off by "
    "default. Open before real hardware: loads that EMHASS already has (F4), plan trust "
    "(F6), authentication (F5), forced charging as a fixed load, PV surplus and phase "
    "switching. EMHASS core needs no change. Audit: "
    "audits/2026-12-22-evcc-optimizer-backend.md in emhass-contributions."
)


def main() -> int:
    data = load_items()
    it = find_item(data, "EPIC-EVCC")
    changed, body = append_to_body_idempotent(
        it["draft_id"], MARKER, f"\n\n{MARKER}\n{NOTE}\n"
    )
    it["body"] = body
    save_items(data)
    print(f"EPIC-EVCC: {'appended' if changed else 'already present'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
