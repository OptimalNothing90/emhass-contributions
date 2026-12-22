#!/usr/bin/env python3
"""2026-12-22: package F1 is on main, flexd works against EMHASS v0.21.0.

FLEXD-1 stays In Progress: F2 and F3 are open.
Idempotent: marker-guarded append.
"""

from __future__ import annotations

from lib import append_to_body_idempotent, find_item, load_items, save_items

MARKER = "## Merged 2026-12-22 (F1)"
NOTE = (
    "flexd adopts plans from EMHASS v0.21.0 (232cbb0): API token setting "
    "FLEXD_EMHASS_TOKEN sent as a bearer header, every 1.x plan schema accepted, "
    "rejected cycles carry a reason and token problems have their own text. Compose "
    "and the e2e run on v0.21.0 with authentication on. 440 tests, e2e green "
    "including a wrong-token phase. Packages F2, F3 and E2 are ready."
)


def main() -> int:
    data = load_items()
    it = find_item(data, "FLEXD-1")
    changed, body = append_to_body_idempotent(
        it["draft_id"], MARKER, f"\n\n{MARKER}\n{NOTE}\n"
    )
    it["body"] = body
    save_items(data)
    print(f"FLEXD-1: {'appended' if changed else 'already present'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
