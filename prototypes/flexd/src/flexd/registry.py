"""Single-writer registry of every need in the house, with atomic JSON persistence.

Two kinds share one file, one lock, one limit and one counter for run identities: a
Demand asks for energy, a ProgramNeed for one run of a machine (flexd.needs).
"""

import logging
import threading
import time
from collections.abc import Callable, Container, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from flexd import journal
from flexd.errors import Conflict, Unknown
from flexd.models import CONFIG, Demand, utcnow
from flexd.needs import (
    ProgramNeed,
    State,
    chain_order,
    goes_on_as,
    in_machine,
    is_taken,
    linked,
    queue_of,
    settle,
    suggested,
    would_cycle,
)
from flexd.storage import read_json, write_json

log = logging.getLogger(__name__)

# pending-clear bound: keep the newest across a long broker outage; the oldest were
# most likely cleared by publish_plan's mapped-but-inactive OFF anyway
WRITE_AGAIN_S = 60.0
FOR_MACHINES = 8  # of max_demands
MAX_PENDING_CLEAR = 1000
# ended runs stay this long: a late report can still correct them
KEEP_ENDED = timedelta(days=7)
MAX_ENDED = 500  # runs that are over; a client can report one after the other


class OwnershipError(Conflict):
    """Claimed source does not own this demand id."""


class DemandExpired(Unknown):
    """Refresh on a demand whose expires_at has passed: it is gone as far as the API is
    concerned, even if the sweep has not removed it yet. Register again instead."""


class RegistryFull(Conflict):
    """Registering a NEW id would exceed max_demands: the MILP and the
    registry file must not grow without limit on a buggy client."""


@dataclass(frozen=True)
class Snapshot:
    generation: int
    demands: list[Demand]
    programs: list[ProgramNeed]

    @property
    def live(self) -> list[ProgramNeed]:
        return [n for n in self.programs if n.is_live]

    @property
    def as_shown(self) -> list[ProgramNeed]:
        """The live ones, each with the program it is shown with and no other choice: in a
        question only what it is about changes."""
        return [n.on(n.program) for n in self.live]


def _is_late(renewed: ProgramNeed, before: ProgramNeed) -> ProgramNeed:
    """Nobody has started it in time, so a later time by itself makes it no new load."""
    if renewed.ready_by <= before.ready_by:
        return renewed
    late = {"ready_by": before.ready_by, "late_until": renewed.bound}
    return renewed.model_copy(update=late)


class Registry:
    """Returned objects are defensive copies; mutating them never changes registry state."""

    def __init__(
        self,
        path: Path,
        *,
        max_demands: int = 32,
        save_debounce_s: float = 5.0,
    ):
        self._path = Path(path)
        self._demands: dict[str, Demand] = {}
        self._programs: dict[str, ProgramNeed] = {}
        # Planning generation: a new number whenever what can be planned is not what it
        # was, by a client or by the clock, so that a result can be told from the
        # registry it was solved for. `revision` cannot serve: it stays when a live
        # demand is declared again with other values.
        self._generation = 0
        self._planned: tuple | None = None  # what the current number stands for
        # ids whose retained MQTT topics still need clearing. Part of the snapshot:
        # delete and sweep write the removal and the clear job in ONE _save, so no
        # crash can leave a removed demand without its clear job. The scheduler drains
        # it after a delivery succeeded.
        self._pending_clear: list[str] = []
        # next run identity to hand out (see Demand.revision); persisted with the
        # demands so a delete + restart never reissues a revision an adopted
        # mapping may still name
        self._next_revision = 1
        # REST threads and the scheduler both read, change and write
        self._lock = threading.Lock()
        self._max_demands = max_demands
        # need id -> program, as suggested at that time; the scheduler knows it
        self.suggested_programs: Callable[[datetime], dict[str, str]] = lambda at: {}
        # (need, the one it waits for, now) -> the need with the times for its turn;
        # flexd.house_rules knows them
        self.at_its_turn: Callable[..., ProgramNeed] = lambda need, first, now: need
        # Refresh bursts (a client re-arming every few seconds) must not rewrite the
        # whole file each time on an SD-card host: a refresh inside the
        # debounce window only marks the state dirty and arms one timer that flushes it.
        # upsert, delete and sweep write immediately and take any pending refresh along.
        self._save_debounce_s = save_debounce_s
        self._dirty = False
        self._last_save = -float("inf")
        self._flush_timer: threading.Timer | None = None
        self._is_closed = False
        self._load()

    # -- persistence -------------------------------------------------------
    def _load(self) -> None:
        if read_json(self._path, self._take) is None:
            log.warning("no readable registry file, starting empty")
        self._note_confirmed()

    def _take(self, raw: dict) -> bool:
        """One invalid entry is skipped and the others are kept; a file that is no
        registry raises."""
        if not isinstance(raw["demands"], list):
            raise TypeError("'demands' is not a list")
        demands = self._valid(raw["demands"], Demand, context={"persisted": True})
        programs = self._valid(raw.get("program_needs"), ProgramNeed)
        self._demands, self._programs = demands, programs
        pending = raw.get("pending_clear")
        if not isinstance(pending, list) or not all(
            isinstance(i, str) for i in pending
        ):
            pending = []
        self._pending_clear = pending[-MAX_PENDING_CLEAR:]
        generation = raw.get("generation")
        self._generation = generation if isinstance(generation, int) else 0
        highest = max(
            (n.revision for n in (*demands.values(), *programs.values())), default=0
        )
        following = raw.get("next_revision")
        # above every revision on record, also in a file from before the counter
        self._next_revision = max(
            following if isinstance(following, int) else 1, highest + 1
        )
        return True

    def _valid(self, entries: object, model, **how) -> dict:
        found = {}
        for entry in entries if isinstance(entries, list) else []:
            try:
                item = model.model_validate(entry, **how)
            except ValueError as exc:
                log.error("entry in %s is invalid, skipped: %s", self._path, exc)
                continue
            found[item.id] = item
        return found

    def _save(self) -> None:
        """For somebody who is waiting for the answer: nobody may be told that something is
        kept which a restart would forget."""
        try:
            self._write()
        except OSError:
            demands, programs, cleared, self._next_revision = self._confirmed
            self._demands, self._programs = {**demands}, {**programs}
            self._pending_clear = [*cleared]
            raise

    def _keep(self) -> None:
        """What nobody is waiting for counts at once, and reaches a full disk later."""
        try:
            self._write()
        except OSError:
            self._write_in(WRITE_AGAIN_S)

    def _write(self) -> None:
        if self._is_closed:
            return  # the file is another one's
        content = {
            "demands": [
                d.model_dump(mode="json", exclude=d.unused)
                for d in self._demands.values()
            ],
            "program_needs": [
                # without defaults: a version before a field can still read the file
                n.model_dump(mode="json", exclude_defaults=True)
                for n in self._programs.values()
            ],
            "generation": self._generation,
            "next_revision": self._next_revision,
            "pending_clear": self._pending_clear,
        }
        write_json(self._path, content, backup=True)
        self._note_confirmed()
        self._dirty = False
        self._last_save = time.monotonic()
        if self._flush_timer is not None:
            self._flush_timer.cancel()
            self._flush_timer = None

    def _note_confirmed(self) -> None:
        self._confirmed = (
            {**self._demands},
            {**self._programs},
            [*self._pending_clear],
            self._next_revision,
        )

    def _save_deferred(self) -> None:
        """Write now if the debounce window has passed, else arm one flush timer.
        Caller holds the lock."""
        if time.monotonic() - self._last_save >= self._save_debounce_s:
            self._keep()
        else:
            self._write_in(self._save_debounce_s)

    def _write_in(self, seconds: float) -> None:
        self._dirty = True
        self._note_confirmed()
        if self._flush_timer is None:
            self._flush_timer = threading.Timer(seconds, self.flush)
            self._flush_timer.daemon = True
            self._flush_timer.start()

    def flush(self) -> None:
        """Write a pending deferred change now (the timer's callback)."""
        with self._lock:
            if self._flush_timer is not None:
                self._flush_timer.cancel()
                self._flush_timer = None
            if self._dirty:
                self._keep()

    def close(self) -> None:
        """The last write: no timer and no thread that is still at work writes after it."""
        self.flush()
        with self._lock:
            self._is_closed = True
            if self._flush_timer is not None:
                self._flush_timer.cancel()

    # -- ownership guard ---------------------------------------------------
    def _check_owner(self, demand_id: str, source: str) -> Demand:
        existing = self._demands.get(demand_id)
        if existing is None:
            raise Unknown(f"unknown demand {demand_id!r}")
        self._check_source(existing, source)
        return existing

    @staticmethod
    def _check_source(demand: Demand, source: str) -> None:
        if demand.source != source:
            raise OwnershipError(
                f"{demand.id} is owned by {demand.source!r}, not {source!r}"
            )

    # -- API ----------------------------------------------------------------
    def upsert(
        self,
        demand: Demand,
        now: datetime | None = None,
        *,
        known: bool | None = None,
        waits: bool = True,
    ) -> Demand:
        """Register or re-declare; `known`: refused when it is there already (False), or
        not any more (True). `waits`: somebody waits for the answer, see _save. `now` is injectable like refresh/list_active/sweep:
        expiry of the existing entry is judged against it, so pinned-time callers
        (materialize) never see wall-clock expiry."""
        with self._lock:
            demand = demand.model_copy()
            now = now or utcnow()
            existing = self._demands.get(demand.id)
            if existing is not None and existing.expires_at <= now:
                # expired but not swept yet: gone as far as the API is concerned (same rule
                # as refresh). It owns nothing and is not the same run, so another source
                # may take the id now instead of after the next sweep.
                existing = None
            if existing is None:
                self._check_room(now)
                if waits and not demand.reserve_of:  # its car has a place
                    self._leave_room(now)
            else:
                self._check_source(existing, demand.source)
            if any(n.id == demand.id for n in self._programs.values()):
                raise OwnershipError(f"{demand.id} is the id of a machine's run")
            if known is not None and known != (existing is not None):
                there = "not there any more" if known else "there already"
                raise Conflict(f"{demand.id} is {there}")
            if existing is None:
                demand.revision = self._next_revision
                self._next_revision += 1
            else:
                # declared again: the same run, so the adopted slot keeps serving it
                demand.created_at = existing.created_at
                demand.revision = existing.revision
            demand.updated_at = now
            self._demands[demand.id] = demand
            if demand.prolongs(existing):
                self._save_deferred()  # it only lives longer, like a refresh
            else:
                (self._save if waits else self._keep)()
            return demand.model_copy()

    def get(self, demand_id: str) -> Demand | None:
        with self._lock:
            d = self._demands.get(demand_id)
            return d.model_copy() if d is not None else None

    def delete(self, demand_id: str, source: str, *, waits: bool = True) -> Demand:
        with self._lock:
            removed = self._check_owner(demand_id, source)
            self._remove([demand_id])
            (self._save if waits else self._keep)()
            return removed

    def _remove(self, ids: list[str]) -> None:
        """Drop demands and queue their retained-topic clear in the same snapshot.
        Caller holds the lock and writes."""
        for demand_id in ids:
            del self._demands[demand_id]
        self._queue_clear(ids)

    def refresh(
        self, demand_id: str, source: str, now: datetime | None = None
    ) -> Demand:
        """Keep a demand alive. Never shortens it, and never revives it, swept or
        not."""
        with self._lock:
            now = now or utcnow()
            d = self._check_owner(demand_id, source)
            if d.expires_at <= now:
                raise DemandExpired(f"demand {demand_id!r} has expired")
            later = max(d.expires_at, now + timedelta(seconds=d.ttl_s or 0))
            d = d.model_copy(update={"expires_at": later, "updated_at": now})
            self._demands[demand_id] = d
            self._save_deferred()  # expires_at/updated_at only: coalesce bursts
            return d.model_copy()

    def list_active(self, now: datetime | None = None) -> list[Demand]:
        with self._lock:
            now = now or utcnow()
            return self._active(now)

    def _active(self, now: datetime) -> list[Demand]:
        return sorted(
            (d.model_copy() for d in self._demands.values() if d.expires_at > now),
            key=lambda d: d.id,
        )

    def sweep(self, now: datetime | None = None) -> list[Demand]:
        with self._lock:
            now = now or utcnow()
            expired = [d for d in self._demands.values() if d.expires_at <= now]
            changed = self._settle_all(now)
            if expired:
                self._remove([d.id for d in expired])
            if expired or changed:
                self._keep()
            return expired

    # -- taking back ---------------------------------------------------------
    def take_back(self, changes: dict[str, tuple], now: datetime) -> None:
        """Each need as it was before, or none of them."""
        with self._lock:
            self._settle_all(now)
            needs, back = dict(self._programs), []
            for need_id, (before, after) in changes.items():
                current = needs.pop(need_id, None)
                if current is None or not goes_on_as(current, settle(after, now)):
                    raise Conflict("the machine has gone on since, so it stays")
                if before is not None:
                    back.append(before)
            gone = changes.keys() - {n.id for n in back}
            if any(n.after in gone for n in needs.values()):
                raise Conflict("another load waits for it by now, so it stays")
            for need in filter(lambda n: n.is_live, back):
                for other in [n for n in needs.values() if n.device == need.device]:
                    if other.has_just_turned:
                        needs[other.id] = self._back_in_line(other, needs.values())
                    elif other.is_live:
                        raise Conflict("another load is in the machine by now")
            needs |= {n.id: n for n in back}
            for need in back:  # their order may have been turned round since
                if would_cycle(need.id, need.after, needs):
                    raise Conflict("another load waits for it by now, so it stays")
            # in the order of their announcement
            self._programs = {
                n.id: n for n in sorted(needs.values(), key=lambda n: n.revision)
            }
            self._save()

    # -- program needs --------------------------------------------------------
    def _check_room(self, now: datetime, active: int | None = None) -> None:
        """max_demands bounds what is planned, not how many devices there are. `active`:
        without the one that is to come."""
        if active is None:
            active = self._count(self._settled(now), now)
        if active >= self._max_demands:
            raise RegistryFull(
                f"registry holds {active} active needs; max_demands is "
                f"{self._max_demands}"
            )

    def _leave_room(self, now: datetime) -> None:
        """However many demands the clients send, a machine still finds a place."""
        most = self._max_demands - min(FOR_MACHINES, self._max_demands // 4)
        theirs = [d for d in self._active(now) if d.source != CONFIG]
        if len(theirs) >= most:
            raise RegistryFull(
                f"registry holds {len(theirs)} demands; the other "
                f"{self._max_demands - most} of max_demands are for machines"
            )

    def _count(self, needs: list[ProgramNeed], now: datetime) -> int:
        """What has to be planned."""
        demands = sum(1 for d in self._demands.values() if d.expires_at > now)
        return demands + sum(1 for n in needs if n.is_live)

    def _settle_all(self, now: datetime) -> bool:
        """Write down what time has changed and forget what ended long ago. The caller
        holds the lock and saves."""
        needs = self._settled(now)
        ended = sorted((n for n in needs if n.is_over), key=lambda n: n.ended_at)
        awaited = {n.after for n in needs if not n.is_over}
        gone = {n.id for n in ended[:-MAX_ENDED]} - awaited
        after = {n.id: n for n in needs if n.id not in gone}
        changed = after != self._programs
        self._programs = after
        return changed

    def _advance_clock(self, now: datetime) -> Iterable[ProgramNeed]:
        """Resolve each load once. Renew deadlines in dependency order, but keep
        announcement order for storage and the queue."""
        current = {i: settle(n, now) for i, n in self._programs.items()}
        late = (
            n
            for n in self._programs.values()
            if n.is_live and current[n.id].state is State.MISSED
        )
        for need in chain_order(late):
            first = current.get(need.after)
            # Its own turn was late, or nobody asked for a particular deadline; but not
            # when the washing it waits for never comes.
            lost = first and first.state in (State.CANCELLED, State.MISSED)
            if need.has_waited or not lost and "ready_by" not in need.said:
                renewed = self.at_its_turn(need, first, now)
                if first is None and not need.has_waited:
                    renewed = _is_late(renewed, need)
                # it is missed all the same when its machine is gone, or after a day
                current[need.id] = settle(renewed, now)
        return current.values()

    def _settled(self, now: datetime) -> list[ProgramNeed]:
        needs = self._advance_clock(now)
        # what others wait for stays: nobody may take it for done because it is forgotten
        awaited = {n.after for n in needs if not n.is_over}
        needs = [
            n
            for n in needs
            if not n.is_over or n.id in awaited or now - n.ended_at < KEEP_ENDED
        ]
        by_id = {n.id: n for n in needs}
        changed = True
        while changed:  # down the chains
            changed = False
            for need in by_id.values():
                if need.state is State.OPEN and self._goes_back(need, by_id):
                    by_id[need.id] = self._back_in_line(need, needs)
                    changed = True
        needs = [*by_id.values()]
        queue, room = queue_of(needs), self._max_demands - self._count(needs, now)
        last = {n.device: in_machine(needs, n.device) for n in queue}
        for need in queue:
            first, before = by_id.get(need.after), last[need.device]
            comes = first is None or first.is_live or first.state is State.DONE
            if is_taken(before) or not comes or room <= 0:
                continue
            room -= 1
            # since the machine is free, whoever looks when
            since = max(before.ended_at if before else now, need.announced_at)
            opened = {"announced_at": since, "has_waited": True, "state": State.OPEN}
            need = need.model_copy(update=opened)
            by_id[need.id] = last[need.device] = self.at_its_turn(need, first, now)
        return list(by_id.values())

    @staticmethod
    def _back_in_line(need: ProgramNeed, needs: Iterable[ProgramNeed]) -> ProgramNeed:
        turns = [n.turn for n in needs if n.device == need.device]
        return need.model_copy(update={"state": State.QUEUED, "turn": min(turns) - 1})

    @staticmethod
    def _goes_back(need: ProgramNeed, by_id: dict[str, ProgramNeed]) -> bool:
        """An open need whose turn has not come after all: what it waits for has to wait
        itself, the load before it still runs, or others wait for the machine and its
        washing never came."""
        first = by_id.get(need.after)
        others = [n for n in by_id.values() if n.device == need.device and n != need]
        if first and first.state is State.QUEUED:
            return True
        if need.has_waited and any(n.is_fixed for n in others):
            return True
        lost = first and first.state in (State.CANCELLED, State.MISSED)
        return bool(lost) and any(n.state is State.QUEUED for n in others)

    def snapshot(self, now: datetime | None = None) -> Snapshot:
        """Everything as it stands at one moment, with the generation it belongs to.
        Writes no file."""
        with self._lock:
            now = now or utcnow()
            demands = self._active(now)
            programs = self._as_seen(now)
            planned = (
                [d.wanted for d in demands],
                [n.planned for n in programs if n.is_live],
            )
            if planned != self._planned:
                self._generation += 1
                self._planned = planned
            return Snapshot(self._generation, demands, programs)

    def program_needs(self, now: datetime | None = None) -> list[ProgramNeed]:
        """All of them as they stand now, those that ended in the last days included, in
        order of announcement."""
        return self.snapshot(now).programs

    def add_program_need(
        self,
        need: ProgramNeed,
        now: datetime,
        reserved: Container[str] = (),
        *,
        instead_of: str | None = None,
    ) -> ProgramNeed:
        """`need.id` is made unique here: one id per run, never handed out twice and none
        of `reserved` (the devices). The limit does not hold back a machine that is
        running already, nor one that takes the place of another need."""
        with self._lock:
            before = self._programs.get(instead_of)
            replaces = before is not None and settle(before, now).is_live
            more = need.state is State.OPEN and settle(need, now).is_live
            if more and not replaces:
                self._check_room(now)
            self._settle_all(now)
            need = self._with_id(need, reserved)
            self._programs[need.id] = need
            self._save()
            journal.note(self.take_back, need.id, None, need)
            return self._program_at(need.id, now)

    def _with_id(self, need: ProgramNeed, reserved: Container[str]) -> ProgramNeed:
        revision = self._next_revision
        stem = need.device[: 64 - len(str(revision)) - 1].rstrip("-")
        while (new_id := f"{stem}-{revision}") in self._demands or new_id in reserved:
            revision += 1
        self._next_revision = revision + 1
        return need.model_copy(update={"id": new_id, "revision": revision})

    def update_program_need(
        self,
        need_id: str,
        now: datetime,
        others: dict[str, dict] | None = None,
        *,
        apart: ProgramNeed | None = None,
        reserved: Container[str] = (),
        **changes,
    ) -> ProgramNeed:
        """Change one need as the household reported it, and with it the ones that give way
        to it (`others`: id -> changes). `apart`: a run that was not its own gets a need
        for itself. KeyError when it is unknown or ended too long ago."""
        with self._lock:
            self._settle_all(now)
            updated = {
                i: ProgramNeed.model_validate(self._programs[i].model_dump() | change)
                for i, change in ((others or {}) | {need_id: changes}).items()
            }
            waits = self._programs[need_id].state is State.QUEUED
            if apart or waits and updated[need_id].state is State.SET:
                after = (self._programs | updated).values()
                self._check_room(now, self._count([*after], now) - 1)
            there = self._programs
            changed = {i: n for i, n in updated.items() if there[i] != n}
            if apart:
                apart = self._with_id(apart, reserved)
                updated = {apart.id: apart} | updated
                changed = {apart.id: apart} | changed
            if changed:
                self._programs = there | updated
                self._save()
                for i, need in changed.items():
                    journal.note(self.take_back, i, there.get(i), need)
            return self._program_at(need_id, now)

    def _program_at(self, need_id: str, now: datetime) -> ProgramNeed:
        return next(n for n in self._as_seen(now) if n.id == need_id)

    def _as_seen(self, now: datetime) -> list[ProgramNeed]:
        """With what follows from the others and from the schedule. Nothing of it is
        stored."""
        chosen = self.suggested_programs(now)
        # a choice has to know how long the need before it takes
        return [suggested(n, chosen, now) for n in linked(self._settled(now))]

    # -- pending retained-topic clears ---------------------------------------
    def _queue_clear(self, ids) -> None:
        """Caller holds the lock and saves."""
        for demand_id in ids:
            if demand_id not in self._pending_clear:
                self._pending_clear.append(demand_id)
        if len(self._pending_clear) > MAX_PENDING_CLEAR:
            del self._pending_clear[:-MAX_PENDING_CLEAR]

    def pending_clear_ids(self) -> list[str]:
        with self._lock:
            return list(self._pending_clear)

    def clear_delivered(self, ids) -> None:
        """Drop exactly these ids (the ones a delivery carried) and persist the drain;
        ids queued meanwhile stay for the next delivery."""
        gone = set(ids)
        with self._lock:
            kept = [i for i in self._pending_clear if i not in gone]
            if len(kept) != len(self._pending_clear):
                self._pending_clear = kept
                self._keep()
