"""What one press changes, so that it can be taken back for a minute.

Everything the household says goes through an action that opens a journal
(flexd.actions.undoable), and each store notes there what it changes and how that is put
back. Whoever wants to take it back gives the press a name (`pressing`). What flexd does by
itself is never noted.
"""

import threading
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime

# key -> (as it was, as it is), and what puts all of them back or raises Conflict, when that
# is not possible any more
Changes = dict[Hashable, tuple]
PutBack = Callable[[Changes, datetime], None]

_press: ContextVar[str | None] = ContextVar("press", default=None)


class _Here(threading.local):
    """Of one thread alone: a planning cycle that a press has started runs in another one."""

    journal: dict[PutBack, Changes] | None = None


_here = _Here()


@contextmanager
def pressing(name: str | None) -> Iterator[None]:
    """Also in the threads that are started in here."""
    before = _press.set(name)
    try:
        yield
    finally:
        _press.reset(before)


@contextmanager
def _writing(journal: dict[PutBack, Changes] | None) -> Iterator[None]:
    before, _here.journal = _here.journal, journal
    try:
        yield
    finally:
        _here.journal = before


@contextmanager
def noting(
    keep: Callable[[str | None, dict[PutBack, Changes]], None],
) -> Iterator[None]:
    """`keep` gets the name of the press, if it has one, and what was changed, once it has
    gone well. An action inside another one belongs to it."""
    if _here.journal is not None:
        yield
        return
    journal: dict[PutBack, Changes] = {}
    with _writing(journal):
        yield
    if journal:
        keep(_press.get(), journal)


def note(put_back: PutBack, key: Hashable, before: object, after: object) -> None:
    if _here.journal is not None:
        changes = _here.journal.setdefault(put_back, {})
        changes[key] = changes.get(key, (before,))[0], after


def follows():
    """What is changed in here is not what the press said: it follows from it, or from what
    was so already."""
    return _writing(None)
