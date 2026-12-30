"""Links to the page for a wall display, for the family, or for the whole house. Each one is a
key with the rights of its view, kept by flexd.access, and can be taken back.

A key is shown once, when it is made. The file has only what is needed to recognise it.
"""

import hashlib
import secrets
import threading
from pathlib import Path
from typing import Literal, get_args

from flexd.errors import Conflict, Unknown
from flexd.storage import read_json, write_json

View = Literal["wall", "family", "house"]
PREFIX = "flexd-link-"  # tells one from a token, also after it was taken back
MOST = 50


def _known_by(key: str) -> str:
    # long and random, so that a plain hash is enough
    return hashlib.sha256(key.encode()).hexdigest()


class Links:
    def __init__(self, path: Path | None):
        self._path, self._lock = path, threading.Lock()

        def check(raw: list) -> list[dict]:
            fields = ("id", "view", "name", "made_at", "known_by")
            links = [
                {k: str(link[k]) for k in fields} | {"by": link.get("by")}
                for link in raw
            ]
            if any(link["view"] not in get_args(View) for link in links):
                raise ValueError("a link to no view")
            return links

        # a damaged file opens nothing
        self._all: list[dict] = (path and read_json(path, check)) or []

    def all(self) -> list[dict]:
        secret = "known_by", "by"
        return [{k: v for k, v in a.items() if k not in secret} for a in self._all]

    def make(
        self, view: View, name: str, made_at: str, token: str | None = None
    ) -> dict:
        """With its `key`, this once. `token`: the one of flexd it is made with."""
        key = PREFIX + secrets.token_urlsafe(24)
        with self._lock:
            if len(self._all) >= MOST:
                raise Conflict(f"flexd keeps at most {MOST} links")
            link = {
                "id": secrets.token_hex(4),
                "view": view,
                "name": name,
                "made_at": made_at,
            }
            by = token and _known_by(token)
            self._keep([*self._all, link | {"known_by": _known_by(key), "by": by}])
        return link | {"key": key}

    def revoke(self, link: str) -> None:
        with self._lock:
            left = [a for a in self._all if a["id"] != link]
            if len(left) == len(self._all):
                raise Unknown(f"there is no link {link!r}")
            self._keep(left)

    def view_of(self, key: str, token: str | None = None) -> str | None:
        """None for a link that was taken back, or never made. When flexd has a `token`, a
        link to the house counts only when it was made with that one."""
        known_by = _known_by(key)
        link = next((a for a in self._all if a["known_by"] == known_by), None)
        if link is None:
            return None
        if token and link["view"] == "house" and link["by"] != _known_by(token):
            return None
        return link["view"]

    def _keep(self, links: list[dict]) -> None:
        if self._path is not None:
            write_json(self._path, links)
        self._all = links
