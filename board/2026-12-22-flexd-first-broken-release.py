#!/usr/bin/env python3
"""2026-12-22: correct the first release that flexd cannot work with.

The reconcile note on FLEXD-1 named v0.18.10. The plan schema already moved to
1.1 in v0.18.9 (`command_line.py:46` at that tag), and flexd accepts only 1.0.

Idempotent: marker-guarded append.
"""

from __future__ import annotations

from lib import append_to_body_idempotent, find_item, load_items, save_items

MARKER = "## Correction 2026-12-22"
NOTE = (
    "The first EMHASS release flexd cannot adopt a plan from is v0.18.9, not "
    "v0.18.10: the plan schema moved to 1.1 there. The API token followed in "
    "v0.18.10."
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
