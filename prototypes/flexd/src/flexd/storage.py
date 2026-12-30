"""flexd's own files: JSON that survives a crash at any point."""

import contextlib
import json
import logging
import os
import tempfile
from collections.abc import Callable
from pathlib import Path

from flexd.errors import NotKept

log = logging.getLogger(__name__)

problem: str | None = None  # why nothing can be written, as far as the last writes tell
_too_long = 0  # what did not fit; that a short file did says nothing about it


def _backup(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".bak")


def write_json(
    path: Path, content: object, *, backup: bool = False, needed: bool = True
) -> bool:
    """The new file is complete on disk before it takes the place of the old one, which
    stays as `.bak` if wanted. The temporary name is unique, so that two writers never
    share a file. Not `needed`: it can be found out again, and a full disk is only logged.
    True: it is on the disk."""
    global problem, _too_long
    text = json.dumps(content, indent=2)
    try:
        _replace(path, text, backup)
        if 2 * len(text) >= _too_long:
            problem, _too_long = None, 0
        return True
    except OSError as exc:
        problem = f"{path}: {exc.strerror or exc}"
        _too_long = max(_too_long, len(text))
        log.error("%s cannot be written: %s", path, exc)
        if needed:
            raise NotKept(f"flexd cannot write to its disk: {exc.strerror}") from exc
        return False


def _replace(path: Path, text: str, backup: bool) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if backup and path.exists():
            os.replace(path, _backup(path))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_json(path: Path, check: Callable[[object], object]) -> object | None:
    """What `check` makes of the file, else of its `.bak`, else None. `check` raises when
    the content is not what the caller wrote."""
    for candidate in (path, _backup(path)):
        if not candidate.exists():
            continue
        try:
            return check(json.loads(candidate.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001 - a damaged file must not stop flexd
            log.warning("%s cannot be used: %s", candidate, exc)
            if candidate == path and _backup(path).exists():
                # or the next write would put it in the place of the good backup
                with contextlib.suppress(OSError):
                    os.replace(path, path.with_suffix(path.suffix + ".broken"))
    return None
