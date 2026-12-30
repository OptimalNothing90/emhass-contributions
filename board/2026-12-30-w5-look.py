#!/usr/bin/env python3
"""W5 (flexd 0.9.0): note it on card FLEXD-1.

Run `python board/fetch.py` first. Idempotent: the note has a marker, and the live
body is read before anything is appended.

Usage: python board/2026-12-30-w5-look.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from lib import append_to_body_idempotent, find_item, load_items, save_items

MARKER = "## W5 done 2026-12-30"
NOTE = (
    "The page has a new look, like a timetable: ruled rows, large times, one yellow that only "
    "means your turn, and those machines first. Words, addresses and files are unchanged. "
    "flexd 0.9.0."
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
