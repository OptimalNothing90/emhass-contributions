#!/usr/bin/env python3
"""2026-12-25: record the result of roadmap package D1 on its two cards.

Notes only, no status moves: EPIC-EVCC stays in progress, DISC-1150 is done.

Idempotent: marker-guarded append.
"""

from __future__ import annotations

from lib import append_to_body_idempotent, find_item, load_items, save_items

MARKER = "## D1 done 2026-12-25"
DOC = (
    "https://github.com/OptimalNothing90/emhass-contributions/blob/main/docs/"
    "ev-requirements.md"
)
NOTES = {
    "EPIC-EVCC": (
        "docs/ev-requirements.md and RFC 0001 match EMHASS v0.21.0 and evcc "
        "0.321.1. The mapping separates what EMHASS can do (with payloads), what "
        "flexd does today and what evcc supplies and carries out. RFC 0001 has the "
        "rule of one caller per EMHASS instance and advice for household "
        "appliances. "
    ),
    "DISC-1150": (
        "What a car still lacks in EMHASS v0.21.0: a minimum charge power for a "
        "battery, energy used while away, a soft target at a chosen step with a "
        "reported shortfall, and a grid rule per tier. "
    ),
}


def main() -> int:
    data = load_items()
    for card, note in NOTES.items():
        it = find_item(data, card)
        changed, body = append_to_body_idempotent(
            it["draft_id"], MARKER, f"\n\n{MARKER}\n{note}{DOC}\n"
        )
        it["body"] = body
        print(f"{card}: {'appended' if changed else 'already present'}")
    save_items(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
