"""When a load may run, by the rules of the house: ready by when, not while it has to be quiet,
and not while nobody is there who has to be. When its program does not fit into that, which other
one does.

Nothing here is written down, and nothing is known of the other loads: whoever asks brings the
load, and the one it waits for.
"""

import contextlib
from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from flexd.config import DeadlineRule, DeviceDefinition
from flexd.device_catalog import DeviceCatalog
from flexd.errors import Invalid, Unknown
from flexd.household import Exceptions
from flexd.localtime import (
    absences,
    as_iso,
    at_local,
    match_rule,
    parse_when,
    rule_times,
)
from flexd.models import LAST
from flexd.needs import ProgramNeed, State, dated_quiet

MAX_AHEAD = timedelta(days=7)
# Who can take out the washing when nobody has said when somebody is at home; and how long
# it may lie in the drum before.
BY_DAY = ["06:00-22:00"]
MAY_LIE = timedelta(minutes=45)
# a load whose turn comes too late for its "ready by" is late, and not forgotten
LATE, HOUR = timedelta(hours=2), timedelta(hours=1)


class HouseRules:
    def __init__(
        self,
        catalog: DeviceCatalog,
        *,
        tz: ZoneInfo,
        deadline_rules: list[DeadlineRule],
        at_home: list[str],
        exceptions: Exceptions,
    ):
        self._catalog, self._exceptions, self.tz = catalog, exceptions, tz
        self._deadline_rules, self.at_home = deadline_rules, at_home

    # -- times as people say them ------------------------------------------------------------
    def iso(self, at: datetime | None) -> str | None:
        return as_iso(at, self.tz)

    def parse_times(
        self, ready_by: str, not_before: str | None, now: datetime
    ) -> tuple[datetime | None, datetime]:
        """(not_before, ready_by) as instants, on the household's clock."""
        opens = parse_when(not_before, now, self.tz) if not_before else None
        finish = parse_when(ready_by, now, self.tz)
        if finish > now + MAX_AHEAD:
            raise Invalid("ready_by is more than 7 days ahead")
        return opens, finish

    def until(self, value: str, begins: datetime) -> datetime:
        """A time as everywhere, or a date: until that day is over."""
        try:
            day = date.fromisoformat(value) if len(value) == 10 else None
        except ValueError:
            day = None
        if day is None:
            return parse_when(value, begins, self.tz)
        if day.year >= LAST.year:
            raise Invalid(f"{value} is out of range")
        return at_local(day + timedelta(days=1), "00:00", self.tz)[0]

    def usual_ready_by(self, d: DeviceDefinition, now: datetime) -> datetime | None:
        with contextlib.suppress(Invalid):
            return self.deadline_for(d, None, None, now)[1]
        return None

    def deadline_for(
        self,
        defn: DeviceDefinition,
        ready_by: str | None,
        not_before: str | None,
        now: datetime,
    ) -> tuple[datetime | None, datetime]:
        """(not_before, ready_by): as somebody says, else by the rule for this hour."""
        if ready_by is not None:
            return self.parse_times(ready_by, not_before, now)
        rules = (
            self._deadline_rules if defn.deadline_rules is None else defn.deadline_rules
        )
        sundays = self._exceptions.at(now).get("holidays")
        rule = match_rule(rules, now, self.tz, sundays)
        if rule is None:
            raise Invalid(
                f"device {defn.id} has no deadline rule for this time of day; say "
                "ready_by"
            )
        opens, finish = rule_times(rule, now, self.tz)
        if not_before is not None:
            opens = parse_when(not_before, now, self.tz)
        return opens, finish

    # -- who is at home, and what must be quiet ----------------------------------------------
    def away(self, now: datetime) -> tuple[datetime, datetime] | None:
        return self._exceptions.at(now).get("away")

    def is_away(self, now: datetime) -> bool:
        away = self.away(now)
        return away is not None and away[0] <= now

    def there(self, now: datetime) -> Callable[[datetime], datetime]:
        """The first moment from a time on at which somebody is at home and awake."""
        day = timedelta(days=1)
        away = self._nobody_there(now - 2 * day, now + 8 * day, now)
        return lambda at: next((b for a, b in away if a <= at < b), at)

    def is_anybody_there(self, at: datetime) -> bool:
        day = timedelta(days=1)
        away = self._nobody_there(at - day, at + day, at)
        return not any(a <= at < b for a, b in away)

    def _nobody_there(self, since: datetime, until: datetime, now: datetime) -> list:
        holidays = self._exceptions.at(now).get("holidays")
        return absences(self.at_home or BY_DAY, self.tz, since, until, holidays)

    def exceptions(self, now: datetime) -> dict:
        return {
            kind: {"since": self.iso(a), "until": self.iso(b)}
            for kind, (a, b) in self._exceptions.at(now).items()
        }

    def windows(self, defn: DeviceDefinition, now: datetime, finish: datetime) -> dict:
        """When it must not run, and when it must not end."""
        day = timedelta(days=1)
        since, until = now - day, max(finish, now) + day
        away = self._nobody_there(since, until, now)
        quiet = dated_quiet(defn.quiet, self.tz, now, finish)
        quiet += self._exceptions.without_machines(now)
        if defn.attended == "run" and self.at_home:
            quiet += away
        unattended = [(a, b - MAY_LIE) for a, b in away if b - a > MAY_LIE]
        ends = defn.attended == "end"
        return {"quiet": quiet, "unattended": unattended if ends else []}

    @staticmethod
    def if_attended(need: ProgramNeed, now: datetime) -> ProgramNeed:
        """Whoever wants it at an hour when nobody is there gets it all the same."""
        latest = need.latest_start
        if need.unattended and (latest is None or latest < now):
            return need.model_copy(update={"unattended": []})
        return need

    def with_quiet_now(self, now: datetime, need: ProgramNeed) -> ProgramNeed:
        """Also when it must not run since somebody has said "quiet", after its time was
        taken."""
        closed = self.windows(self._catalog.definition(need.device), now, need.bound)
        both = {k: [*getattr(need, k), *windows] for k, windows in closed.items()}
        return need.model_copy(update=both)

    # -- the times of a load -----------------------------------------------------------------
    def dated(
        self, need: ProgramNeed, first: ProgramNeed | None, now: datetime
    ) -> ProgramNeed:
        """Its times by every rule of the house, for a new load."""
        times = self.by_the_rules(need, first, now)
        need = self.if_attended(need.model_copy(update=times), now)
        need = self.after_the_exception(need, first, now)
        self.check_possible(need, now)
        return need

    def by_the_rules(
        self, need: ProgramNeed, first: ProgramNeed | None, now: datetime
    ) -> dict:
        """The times of a need as far as nobody has said them: by the rule for the hour it
        was announced at, and when they do not leave it the time, for the hour at which it
        is loaded with what comes out of `first`."""
        defn = self._catalog.definition(need.device)
        if "ready_by" in need.said:
            wished = need.wished or need.ready_by
            times = {"ready_by": wished, "wished": None, "late_until": None}
            return times | self.windows(defn, now, wished)
        loaded = self._over(first, now) + need.transfer if first else now

        def leave_time(times: dict) -> bool:
            latest = need.model_copy(update=times).latest_start
            return latest is not None and latest >= loaded

        tried = []
        # one that has just been late gets no other rule: it would wait for the next evening
        hours = [need.announced_at] + [loaded] * bool(first or need.has_waited)
        for hour in dict.fromkeys(hours):
            try:
                opens, finish = self.deadline_for(defn, None, None, hour)
            except Invalid:
                if not tried:
                    raise
                continue  # there need be none for the hour at which it is loaded
            if "not_before" in need.said:
                opens = need.not_before
            times = {"not_before": opens, "ready_by": finish, "late_until": None}
            tried.append(times | self.windows(defn, now, finish))
        others = [] if need.chosen else self._catalog.other_programs(defn, need)
        closed = self._exceptions.without_machines(now)
        # when nobody has said when somebody is at home, being in time counts for more
        is_strict = closed or self.at_home and defn.attended != "no"
        for relaxed in ({},) if is_strict else ({}, {"unattended": []}):
            for times in tried:
                if leave_time(times | relaxed):
                    return times
            for times in tried:
                if fitting := [
                    p
                    for p in others
                    if leave_time(times | relaxed | {"program": p, "options": []})
                ]:
                    return times | {"program": fitting[0], "options": fitting}
        if is_strict:
            for times in tried:
                usual = dated_quiet(defn.quiet, self.tz, now, times["ready_by"])
                if leave_time(times | {"quiet": usual, "unattended": []}):
                    # nobody is there, or somebody has said "quiet": when that is over
                    later = need.model_copy(update=times)
                    return times | self._possible_next(later, loaded, now)
        # late is better than tomorrow: as soon as it can be, with what is ready first
        times = {"not_before": tried[-1]["not_before"]}
        soon = [
            (self._possible_next(need.on(p).model_copy(update=times), loaded, now), p)
            for p in (need.program, *others)
        ]
        found, first_ready = min(soon, key=lambda one: one[0]["ready_by"])
        # a full hour: who asks again a minute later asks the same
        bound = found["ready_by"].replace(minute=0, second=0, microsecond=0) + HOUR
        # one that flexd has chosen is named, so that nobody starts the usual one
        is_choice = need.options or first_ready.id != need.program.id
        return {
            **times,
            "ready_by": tried[0]["ready_by"],
            "late_until": bound,
            "program": first_ready,
            "options": [first_ready] if is_choice else [],
            **self.windows(defn, now, bound),
        }

    def after_the_exception(
        self, need: ProgramNeed, first: ProgramNeed | None, now: datetime
    ) -> ProgramNeed:
        """When it could be in time but for an exception, it gets a later one."""

        def in_time(quiet: list) -> bool:
            latest = need.model_copy(update={"quiet": quiet}).latest_start
            return latest is not None and latest >= now

        closed = self._exceptions.without_machines(now)
        usual = [span for span in need.quiet if tuple(span) not in closed]
        if in_time(usual) and not in_time(need.quiet):
            return self.at_its_turn(need, first, now)
        return need

    def at_its_turn(
        self, need: ProgramNeed, first: ProgramNeed | None, now: datetime
    ) -> ProgramNeed:
        """The need with the times for this hour: those somebody has said, else by the
        rules. When they leave no time, as soon as it can be."""
        if need.device not in self._catalog.definitions:
            return need
        opens, defn = now, self._catalog.definitions[need.device]
        wished = "ready_by" in need.said and (need.wished or need.ready_by) or None
        if first is not None and first.state is not State.CANCELLED:
            opens = max(now, self._over(first, now) + need.transfer)
        try:
            times = self.by_the_rules(need, first, now)
        except Invalid:  # no rule for this hour: its time stays, what is quiet may not
            times = self.windows(defn, now, need.bound)
        need = self.if_attended(need.model_copy(update=times), now)
        if need.latest_start is None or need.latest_start < opens:
            late = self._possible_next(need, opens, now) | {"wished": wished}
            need = self.if_attended(need.model_copy(update=late), now)
        return need

    def _possible_next(self, need: ProgramNeed, opens: datetime, now: datetime) -> dict:
        """The times for as soon as it can be from `opens` on, a little late."""
        defn = self._catalog.definition(need.device)
        closed = self._exceptions.without_machines(now)
        far = max([now, opens, *(end for _, end in closed)]) + MAX_AHEAD
        times = {"ready_by": far} | self.windows(defn, now, far)
        begins = need.model_copy(update=times).earliest_from(opens)
        finish = begins + need.program.duration + LATE
        return {"ready_by": finish} | self.windows(defn, now, finish)

    @staticmethod
    def _over(need: ProgramNeed, now: datetime) -> datetime:
        """When it can be over at the earliest."""
        if need.ended_at or need.end:
            return need.ended_at or need.end
        ends = [v.earliest_from(now) + v.program.duration for v in need.variants]
        return min(ends)

    def check_possible(self, need: ProgramNeed, now: datetime) -> None:
        if need.latest_start is not None:
            return
        what = (
            f"none of {', '.join(p.id for p in need.options)} fits"
            if need.options
            else f"{need.program.id} takes {need.program.duration} and does not fit"
        )
        raise Invalid(
            f"{what} between not_before {self.iso(need.not_before)} and ready_by "
            f"{self.iso(need.ready_by)}"
            + (" outside the quiet windows" if need.quiet else "")
            + self.way_out(need, now)
        )

    def others_fitting(self, need: ProgramNeed, now: datetime) -> list[ProgramNeed]:
        """The need with each other program that is allowed and still in time."""
        try:
            defn = self._catalog.definition(need.device)
        except Unknown:  # removed since
            return []
        need = need.model_copy(update={"late_until": None})
        return [
            variant
            for program in self._catalog.other_programs(defn, need)
            for variant in need.on(program).still_fitting(now)
        ]

    def way_out(self, need: ProgramNeed, now: datetime) -> str:
        """For a sentence that says why its own program does not fit."""
        fits = [
            f"{v.program.id} still fits, started by {self.iso(v.latest_start)}"
            for v in self.others_fitting(need, now)
        ]
        return "; " + "; ".join(fits) if fits else ""
