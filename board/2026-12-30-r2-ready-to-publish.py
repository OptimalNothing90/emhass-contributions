#!/usr/bin/env python3
"""R2 (flexd ready to publish): note it on card FLEXD-1.

Run it after the image is public, not before: the board is readable by others.
Run `python board/fetch.py` first. Idempotent like the other note scripts.

Usage: python board/2026-12-30-r2-ready-to-publish.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from lib import append_to_body_idempotent, find_item, load_items, save_items

MARKER = "## R2 flexd published 0.9.0"
NOTE = (
    "flexd is an image to download, ghcr.io/optimalnothing90/flexd (amd64, arm64). Install, "
    "update and removal without cloning: prototypes/flexd/docs/quickstart.md."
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
