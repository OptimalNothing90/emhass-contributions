#!/usr/bin/env python3
"""2026-12-22: reconcile the board with EMHASS v0.21.0 and the new roadmap.

Status moves (all checked against the v0.21.0 source or the live issue):
- ISSUE-935 -> Done: closed upstream 2026-11-03, fixed by PR #1222.
- U-6 -> Done: every aiohttp.ClientSession in src/emhass has a timeout.
- U-1 -> Done: issue #1106 closed as completed 2026-10-31.
- DISC-1157 -> Done: dry-run shipped in 0.18.7, backend in 0.19.0.
- DISC-1150 -> Done: multi-inverter complete in 0.18.9, battery availability in 0.18.8.

Notes on the cards that carry open work name their roadmap package.

Idempotent: marker-guarded appends, status sets are last-writer-wins.
"""

from __future__ import annotations

from lib import (
    append_to_body_idempotent,
    find_item,
    load_items,
    save_items,
    set_field,
)

PROJECT_ID = "PVT_kwHOAfZrVs4BV1jU"
DONE = "Done / Wont Do"
MARKER = "## Reconcile 2026-12-22"
ROADMAP = (
    "https://github.com/OptimalNothing90/emhass-contributions/blob/main/docs/roadmap/"
)

TO_DONE = ["ISSUE-935", "U-6", "U-1", "DISC-1157", "DISC-1150"]

NOTES = {
    "U-6": (
        "Fixed upstream. At v0.21.0 every `aiohttp.ClientSession` in "
        "`src/emhass/forecast.py`, `retrieve_hass.py` and `utils.py` is created "
        "with an explicit timeout."
    ),
    "U-1": (
        "davidusb-geek/emhass#1106 was closed as completed on 2026-10-31. The "
        "zeroing itself is still in v0.21.0 (`optimization.py:12026-12030`); per "
        "the thread, users rely on a 0 there to switch a load off. flexd does not "
        "send the key."
    ),
    "DISC-1157": (
        "Both parts shipped: `POST /api/v1/dry-run/<action>` in 0.18.7, the "
        "coordinated backend with the participant API in 0.19.0. It does not "
        "replace flexd: no registration, no expiry, no persistence of demands. "
        f"flexd's use of dry-run is package F3, {ROADMAP}F3-flexd-dry-run.md"
    ),
    "DISC-1150": (
        "Phase 3 (per inverter) is complete in 0.18.9. From phase 2, battery "
        "availability, per-battery targets and a discharge budget shipped in "
        "0.18.8. Open for a car: minimum charge power (package U6), a soft "
        "departure target and energy used while away. "
        f"{ROADMAP}U6-battery-minimum-charge-power.md"
    ),
    "FLEXD-1": (
        "flexd cannot adopt a plan from EMHASS v0.18.10 or later: API token and "
        f"plan schema 1.2. Fix is package F1, {ROADMAP}F1-flexd-emhass-v0210.md . "
        "The findings of the first weekly shadow report are package F2."
    ),
    "EPIC-EVCC": (
        "Plan moved to docs/roadmap (packages E1 to E3, U4 to U6, D1). evcc's "
        "optimizer controls loadpoints since 0.318.0, so EMHASS as evcc's "
        f"optimizer backend is open again as a spike: {ROADMAP}README.md"
    ),
    "EPIC-LLM": (
        "Maintainer accepted #1231 (option 2) and #1232 (option 1) on "
        f"2026-10-31. Order of work: U1, U2, U3 in {ROADMAP}README.md"
    ),
    "AC-2c": f"Accepted 2026-10-31 (option 2). Package {ROADMAP}U1-publish-routing-schema.md",
    "AM-1b": f"Accepted 2026-10-31 (option 1 first). Package {ROADMAP}U2-openapi-action-bodies.md",
    "AC-5": f"PR #1230 has landed. Rebase and PR are package {ROADMAP}U3-llms-full.md",
}


def main() -> int:
    data = load_items()
    status_field = data["_meta"]["field_ids"]["Status"]
    done_option = data["_meta"]["option_ids"]["Status"][DONE]

    for item_id in TO_DONE:
        it = find_item(data, item_id)
        set_field(PROJECT_ID, it["item_id"], status_field, done_option)
        it["Status"] = DONE
        print(f"{item_id}: Status -> {DONE}")

    for item_id, note in NOTES.items():
        it = find_item(data, item_id)
        changed, body = append_to_body_idempotent(
            it["draft_id"], MARKER, f"\n\n{MARKER}\n{note}\n"
        )
        it["body"] = body
        print(f"{item_id}: {'appended' if changed else 'already present'}")

    save_items(data)
    print(f"items.json synced ({len(data['items'])} items)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
