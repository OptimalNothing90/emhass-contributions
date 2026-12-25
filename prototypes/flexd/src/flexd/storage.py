"""flexd's own files: JSON that survives a crash at any point."""

import contextlib
import json
import logging
import os
import tempfile
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)


def _backup(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".bak")


def write_json(path: Path, content: object, *, backup: bool = False) -> None:
    """The new file is complete on disk before it takes the place of the old one, which
    stays as `.bak` if wanted. The temporary name is unique, so that two writers never
    share a file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(content, fh, indent=2)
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
