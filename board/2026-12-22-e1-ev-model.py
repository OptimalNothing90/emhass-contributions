#!/usr/bin/env python3
"""2026-12-22: record the result of roadmap package E1 on its two cards.

Notes only, no status moves: EPIC-EVCC stays in progress, DISC-1150 is done.

Idempotent: marker-guarded append.
"""

from __future__ import annotations

from lib import append_to_body_idempotent, find_item, load_items, save_items

MARKER = "## E1 done 2026-12-22"
AUDIT = (
    "https://github.com/OptimalNothing90/emhass-contributions/blob/main/audits/"
    "2026-12-22-ev-model-choice.md"
)
NOTES = {
    "EPIC-EVCC": (
        "Both EV models were solved on EMHASS v0.21.0 with synthetic data. "
        "Charge-only cars with a 6 A minimum are planned as a modulating "
        "deferrable load; the second battery stays for bidirectional chargers and "
        "for open-ended PV surplus. A per-step `battery_discharge_availability` "
        "at the house load keeps the house battery out of the car in one solve. "
    ),
    "DISC-1150": (
        "Measured: a car planned as a battery asks for less than 6 A in every "
        "step of a PV surplus day and in 15 of 40 night plans. `soc_final` works "
        "as a soft departure target but reports no miss. This is the evidence for "
        "package U6. "
    ),
}


def main() -> int:
    data = load_items()
    for card, note in NOTES.items():
        it = find_item(data, card)
        changed, body = append_to_body_idempotent(
            it["draft_id"], MARKER, f"\n\n{MARKER}\n{note}{AUDIT}\n"
        )
        it["body"] = body
        print(f"{card}: {'appended' if changed else 'already present'}")
    save_items(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
