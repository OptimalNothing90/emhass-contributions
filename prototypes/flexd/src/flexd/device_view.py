"""How machines and their loads are shown: to the page, to every other client, and to the
household in a message. It changes no load, and remembers only since when it has said "start it
now".
"""

from collections.abc import Callable
from datetime import datetime, timedelta

from flexd.devices import LIES_AT_MOST, DeviceManager, lies_since
from flexd.household import REMIND_MIN, for_the_household, no_time_since, reminders
from flexd.needs import PLANNING, ProgramNeed, State, follower_of, queue_of


def said_state(need: ProgramNeed) -> str:
    """The state for people: `done` only when somebody or a meter has said so. For the plan
    the machine is free either way."""
    if not need.ended_by_clock:
        return need.state
    return "unconfirmed" if need.execution_unknown else "probably-done"


def _phase(
    need: ProgramNeed, start: datetime | None, reason: str | None, now: datetime
) -> str:
    """The state, and for a machine that waits what it waits for: `planning`, `no-time`,
    `suggested`, `now`, or `unconfirmed` when a time that was taken has come and nobody
    said that it runs."""
    if need.execution_unknown:
        return "unconfirmed"
    if need.state is not State.OPEN:
        return said_state(need)
    if start is None:
        return "planning" if reason == PLANNING else "no-time"
    return "suggested" if start > now else "now"


class DeviceView:
    def __init__(self, devices: DeviceManager):
        self._devices, self._registry = devices, devices.registry
        self._catalog, self._rules = devices.catalog, devices.rules
        # until when the plan in force may be acted on, None when it may not be
        self.plan_holds: Callable[[datetime], datetime | None] = lambda now: None
        # since when flexd has said "start it now", by need; see messages()
        self._start_since: dict[str, datetime] = {}

    # -- machines and their loads ------------------------------------------------------------
    def list_devices(self, now: datetime) -> list[dict]:
        house = self._registry.program_needs(now)
        times = self._devices.start_times(house, now)
        full = self._devices.full(now, house)
        there = self._rules.there(now) if full else None
        return [
            {
                **self._catalog.describe(d),
                # when it is ready when nobody says a time; None: somebody has to
                "usual_ready_by": self._rules.iso(self._rules.usual_ready_by(d, now)),
                # its load is still in the drum, as far as anybody has said
                "to_empty": self._describe_full(full.get(d.id), house, now, there),
                "need": need and self.describe(need, now, times),
                # the loads that wait for it, the next one first
                "queue": [
                    self.describe(n, now, times)
                    for n in queue_of(house)
                    if n.device == d.id and n is not need
                ],
            }
            for d in self._catalog.definitions.values()
            for need in [self._devices.current_or_last(d.id, now, house)]
        ]

    def newest(self, device_id: str, now: datetime) -> dict | None:
        self._catalog.definition(device_id)
        need = self._devices.current_or_last(device_id, now)
        return None if need is None else self.describe(need, now)

    def describe_all(
        self, house: list[ProgramNeed], now: datetime, *, ended: bool = False
    ) -> list[dict]:
        times = self._devices.start_times(house, now)
        return [self.describe(n, now, times) for n in house if ended or not n.is_over]

    def describe(
        self, need: ProgramNeed, now: datetime, times: dict | None = None
    ) -> dict:
        """`times` from DeviceManager.start_times; an answer about several needs has to read
        them once, so that all are from one plan."""
        program, latest = need.program, self._last_moment(need, now)
        shown = self._devices.start_and_reason(need, now, times)
        start, reason, others = shown.start, shown.reason, shown.others
        waits = need.state is State.QUEUED
        about, start = (start, None) if waits else (None, start)
        defn = self._catalog.definitions.get(need.device)
        watched = defn is not None and defn.watch_only  # nobody waits for it
        # the rules say it when its turn comes
        undated = need.state is State.QUEUED and "ready_by" not in need.said
        if start and need.state is State.OPEN and need.late_until:
            reason = (
                f"ready at {self._rules.iso(start + program.duration)}, after "
                f"{self._rules.iso(need.ready_by)}, when the rule of the house wants it"
                f"{self._rules.way_out(need, now)}"
            )
        return {
            "id": need.id,
            "device": need.device,
            "name": self._catalog.names().get(need.device, need.device),
            # chosen at the machine before its delay is set
            "program": program.id,
            "source": need.source,
            "load": need.load,
            "state": said_state(need),
            "phase": _phase(need, start, reason, now),
            # while open the suggestion, then the time that was taken or reported
            "start_at": self._rules.iso(start),
            "ready_at": self._rules.iso(
                start + program.duration
                if start and program.origin != "unknown"
                else None
            ),
            # where its meter still sees several programs: when the longest of them ends
            "latest_end": self._rules.iso(self._last_end(need)),
            # about when its turn comes; nothing to start a machine by
            "expected_start": self._rules.iso(about),
            "latest_start": None if watched or undated else self._rules.iso(latest),
            # that is for the next one in the chain as well, not only for `ready_by`
            "latest_for_next": self._last_useful(need.on(program), now) is not None,
            "ready_by": None if watched or undated else self._rules.iso(need.ready_by),
            "not_before": self._rules.iso(need.not_before),
            "after": need.after,
            "transfer_min": need.transfer_min,
            # its start holds only when this device is done by then and it is loaded
            "waits_for": need.waits_for,
            "chosen_start": self._rules.iso(need.chosen_start),
            "actual_start": self._rules.iso(need.actual_start),
            "ended_at": self._rules.iso(need.ended_at),
            "misses_ready_by": need.misses_ready_by and not watched,
            "execution_unknown": need.execution_unknown,
            # by its power meter: "certain", "likely" or "unknown" program, what it can
            # still be instead, and which one was announced when it is another
            "seen": self._how_sure(need),
            "maybe": [
                {"program": name, "ready_at": self._rules.iso(need.start + lasts)}
                for name, lasts in need.still_possible.items()
                if need.start + lasts > now
            ],
            "announced_as": need.announced_as,
            "estimate": program.is_estimate,
            "reason": reason,
            "waiting_saves": shown.saves,  # against starting as soon as it can
            # somebody waits for the machine, and its timer could be cut short
            "better_now": shown.better_now,
            # what its own timer has to be set to (`delay` of the device)
            "to_set": shown.to_set
            and {
                k: self._rules.iso(v) if isinstance(v, datetime) else v
                for k, v in shown.to_set.items()
            },
            # "start it now", and for how long that holds; for whatever can start a machine
            "start_now_until": self._rules.iso(self._start_now_until(need, start, now)),
            "urgent": need.urgent,
            # its turn has come, and nobody has said that it is in the machine
            "just_turned": need.has_just_turned,
            "take": need.take,
            "programs": self._describe_programs(need, others, now),
            "requirement": {
                "kind": "program",
                "program": program.id,
                "duration_min": program.duration / timedelta(minutes=1),
                "mean_w": round(program.mean_w),
                "origin": program.origin,
                **program.model_dump(
                    include={"profile_w", "step_min", "energy_wh", "peak_w"},
                    exclude_none=True,
                ),
            },
        }

    def _describe_programs(
        self, need: ProgramNeed, known: dict, now: datetime
    ) -> list[dict]:
        """What flexd chooses from, the suggested one first: until when each is possible,
        its best time, and what the house would pay more. For a need that was missed or
        is late the programs that still fit. Else empty."""
        if need.state is State.MISSED:
            found = self._rules.others_fitting(need, now)
        elif need.state is State.OPEN and need.late_until:
            others = self._rules.others_fitting(need, now)
            found = [need, *others] if others or need.options else []
        elif need.state is State.OPEN and need.options:
            found = need.still_fitting(now)
            found.sort(key=lambda v: v.program.id != need.program.id)
        else:
            return []
        out = []
        for v in found:
            at, extra = known.get(v.program.id, (None, None))
            out.append(
                {
                    "program": v.program.id,
                    "duration_min": v.program.duration / timedelta(minutes=1),
                    "latest_start": self._rules.iso(self._last_moment(v, now)),
                    "start_at": self._rules.iso(at),
                    "ready_at": self._rules.iso(at and at + v.program.duration),
                    "extra_cost": extra,
                }
            )
        return out

    # -- a machine that is full --------------------------------------------------------------
    def _describe_full(
        self, need: ProgramNeed | None, house: list, now: datetime, there
    ) -> dict | None:
        if need is None:
            return None
        then = follower_of(house, need.id)
        # as in _to_do(): nobody is told while the dryer is busy
        is_told = then is None or then.state is not State.QUEUED
        reminds_at = self._next_reminder(need, now, there) if is_told else None
        return {
            "need": need.id,
            "load": need.load,
            "since": self._rules.iso(need.ended_at),
            "is_known": need.reported_done,  # else only its time is up
            "is_started": not need.execution_unknown,  # else a start was only planned
            "planned_for": self._rules.iso(need.chosen_start),
            # the need that takes it over, when its machine is free
            "then": then and then.state is not State.QUEUED and then.id or None,
            "remind_min": REMIND_MIN,
            # the next message about it, which waits until somebody is awake; None: none
            "reminds_at": self._rules.iso(reminds_at),
        }

    def _next_reminder(
        self, need: ProgramNeed, now: datetime, there
    ) -> datetime | None:
        """When messages() will say next that this load has to come out."""
        away = self._rules.away(now)
        for at in reminders(need, there):
            if away and away[0] <= at < away[1]:
                at = away[1]  # it says nothing until then
            if at > now and at - lies_since(need) < LIES_AT_MOST:
                return at
        return None

    # -- what the household is told ----------------------------------------------------------
    def messages(self, now: datetime, *, starts: bool = False) -> list[dict]:
        """What the household has to know now (flexd.household). `starts`: also that the
        best start of a machine has come, for those who want to be told."""
        if self._rules.is_away(now):
            return []
        house = self._registry.program_needs(now)
        full, started, without = self._to_do(now, house)
        said = [(n, n.chosen_start) for n in started]
        if starts:
            said += self._best_starts(now, house)

        def clock(at: datetime) -> str:
            return self._catalog.words.at(
                at.astimezone(self._rules.tz), now.astimezone(self._rules.tz)
            )

        kinds = {d.id: d.type for d in self._catalog.definitions.values()}
        told = (
            self._catalog.names(),
            kinds,
            self._rules.there(now),
            now,
            clock,
            self._catalog.words,
        )
        return for_the_household(full, said, without, *told)

    def _best_starts(self, now: datetime, house: list[ProgramNeed]) -> list[tuple]:
        """(need, since when flexd says so). When it changes its mind, the next time is
        another message."""
        times, since = self._devices.start_times(house, now), {}
        for need in house:
            shown = times.get(need.id)
            if need.state is State.OPEN and shown:
                if self._start_now_until(need, shown.start, now):
                    since[need.id] = self._start_since.get(need.id, now)
        self._start_since = since
        return [(n, since[n.id]) for n in house if n.id in since]

    def _to_do(self, now: datetime, house: list[ProgramNeed]) -> tuple[list, ...]:
        """What for_the_household() is about."""
        full = [
            (n, then)
            for n in self._devices.full(now, house).values()
            for then in [follower_of(house, n.id)]
            # the dryer is still busy, and whoever filled it knows
            if then is None or then.state is not State.QUEUED
        ]
        # any time that could be taken has been, see DeviceManager.take_times
        without = [
            n for n in house if n.state is State.OPEN and n.take and not n.has_waited
        ]
        started = [
            n
            for n in house
            if n.state is State.SET and n.chosen_start <= now and self._is_by_hand(n)
        ]
        return full, started, without

    def at_a_glance(self, now: datetime) -> dict:
        """For a display that everybody can see: what somebody has to do now, and what runs.
        Nothing about later, and nothing at all while the house is empty: that it is empty
        is nobody's business."""
        if self._rules.is_away(now):
            return {"tasks": [], "running": []}
        house = self._registry.program_needs(now)

        def about(need: ProgramNeed) -> dict:
            defn = self._catalog.definitions.get(need.device)
            named = {"name": defn and defn.name, "type": defn and defn.type}
            # another one of the kind has no name either
            named["twin"] = defn is not None and self._catalog.has_twin(defn)
            return {"id": need.device, **named, "load": need.load}

        full, to_start, without = self._to_do(now, house)
        tasks = [
            {
                "kind": "empty",
                **about(need),
                "since": self._rules.iso(need.ended_at),
                "is_known": need.reported_done,
                "then": then and about(then),
            }
            for need, then in full
        ]
        waiting = [n for n in without if no_time_since(n) <= now]
        tasks += [
            {"kind": "start", **about(n), "program": n.program.id} for n in to_start
        ]
        tasks += [
            {
                "kind": "no-time",
                **about(n),
                "latest_start": self._rules.iso(n.last_call),
            }
            for n in waiting
        ]
        running = [
            {
                **about(n),
                "ready_at": self._rules.iso(n.end)
                if n.program.origin != "unknown"
                else None,
                "latest_end": self._rules.iso(self._last_end(n)),
                "is_typical": n.program.origin == "typical",
            }
            for n in house
            if n.state is State.RUNNING
        ]
        return {"tasks": tasks, "running": running}

    # -- one load ----------------------------------------------------------------------------
    @staticmethod
    def _last_end(need: ProgramNeed) -> datetime | None:
        """Of a run that may last longer than its likeliest program."""
        is_known = need.state is State.RUNNING and need.program.origin != "unknown"
        return need.latest_end if is_known and need.latest_end > need.end else None

    def _is_by_hand(self, need: ProgramNeed) -> bool:
        """The machine has no timer: somebody has to start it at its time."""
        defn = self._catalog.definitions.get(need.device)
        return defn is not None and defn.delay == "none"

    def _start_now_until(
        self, need: ProgramNeed, start: datetime | None, now: datetime
    ) -> datetime | None:
        """A recommendation to start the machine at once: it is loaded, its best start has
        come, and it may run now. For as long as it may start without a break and the plan
        behind it holds. Something may follow it with nobody there, so whatever is not known
        counts as no. Not for one that runs by its own timer."""
        defn, holds = self._catalog.definitions.get(need.device), self.plan_holds(now)
        waits = need.state is State.OPEN
        waits |= need.state is State.SET and self._is_by_hand(need)
        if defn is None or defn.watch_only or not (waits and need.is_in and holds):
            return None
        if start is None or start > now:
            return None
        until = self._rules.with_quiet_now(now, need).may_start_until(now)
        return until and min(holds, until)

    @staticmethod
    def _how_sure(need: ProgramNeed) -> str | None:
        if need.state is not State.RUNNING or need.seen != "known":
            return need.seen if need.state is State.RUNNING else None
        return "likely" if need.maybe else "certain"

    @staticmethod
    def _last_useful(need: ProgramNeed, now: datetime) -> datetime | None:
        """The one that also leaves the next in the chain its time, for as long as there is
        one."""
        useful = need.due and not need.late_until and need.latest_useful
        return useful if useful and useful >= max(now, need.earliest or now) else None

    def _last_moment(self, need: ProgramNeed, now: datetime) -> datetime | None:
        return self._last_useful(need, now) or need.last_call
