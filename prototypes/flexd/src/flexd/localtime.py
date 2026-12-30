"""Times of day as the household says them, resolved once into instants."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from flexd.errors import Invalid
from flexd.models import parse_generated_at


class NoSuchTime(Invalid):
    """The clock change skips this time of day."""


def as_iso(at: datetime | None, tz: ZoneInfo) -> str | None:
    """Dated, with the offset of the household's clock: never a bare time of day."""
    return None if at is None else at.astimezone(tz).isoformat(timespec="seconds")


def parse_hhmm(value: str) -> tuple[int, int]:
    hour, _, minute = value.partition(":")
    ok = len(value) == 5 and hour.isdecimal() and minute.isdecimal()
    if not ok or int(hour) > 23 or int(minute) > 59:
        raise Invalid(
            f"a time must be HH:MM, like '06:30', or ISO 8601 with offset, got {value!r}"
        )
    return int(hour), int(minute)


def minute_of_day(hhmm: str) -> int:
    hour, minute = parse_hhmm(hhmm)
    return hour * 60 + minute


def parse_window(value: str, whole_day: bool = False) -> tuple[str, str]:
    """("22:00", "06:00") from "22:00-06:00"; equal ends are the whole day or nothing."""
    first, _, last = value.partition("-")
    try:
        parse_hhmm(first), parse_hhmm(last)
    except ValueError as exc:
        raise Invalid(f"window must look like '06:00-22:00', got {value!r}") from exc
    if first == last and not whole_day:
        raise Invalid(f"window {value!r} has no length")
    return first, last


def _readings(day: date, hhmm: str, tz: ZoneInfo) -> list[datetime]:
    """Both ways to read a time of day, equal on ordinary days. In the hour the spring
    change skips they lie before and after the jump."""
    hour, minute = parse_hhmm(hhmm)
    local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
    return [local.replace(fold=fold).astimezone(UTC) for fold in (0, 1)]


def at_local(day: date, hhmm: str, tz: ZoneInfo) -> list[datetime]:
    """Every instant on `day` that a clock shows as `hhmm`: one, two in the hour the
    autumn change repeats, none in the hour the spring change skips."""
    found = []
    for instant in _readings(day, hhmm, tz):
        shown = instant.astimezone(tz)
        if (shown.hour, shown.minute) == parse_hhmm(hhmm) and instant not in found:
            found.append(instant)
    return found


def next_local(hhmm: str, now: datetime, tz: ZoneInfo) -> datetime:
    """The next time a clock shows `hhmm`. NoSuchTime when it would be a time that does
    not exist: silently taking another one would move a hard deadline."""
    day = now.astimezone(tz).date()
    for _ in range(2):
        instants = at_local(day, hhmm, tz)
        if not instants:
            shown = now.astimezone(tz)
            if shown.date() < day or shown.time() < time(*parse_hhmm(hhmm)):
                raise NoSuchTime(
                    f"{hhmm} does not exist on {day}: the clock is set forward over it"
                )
        for instant in instants:
            if instant > now:
                return instant
        day += timedelta(days=1)
    return at_local(day, hhmm, tz)[0]


def parse_when(value: str, now: datetime, tz: ZoneInfo) -> datetime:
    """ISO 8601 with an offset, or a time of day for its next occurrence."""
    if len(value) > 5:
        try:
            return parse_generated_at(value, field="time").astimezone(UTC)
        except OverflowError as exc:
            raise Invalid(f"time {value!r} is out of range") from exc
    return next_local(value, now, tz)


def _occurrences(first: str, last: str, tz: ZoneInfo, since: datetime, until: datetime):
    """(day, readings of its begin, readings of its end) of a daily window, around
    [since, until)."""
    day = since.astimezone(tz).date() - timedelta(days=1)
    while day <= until.astimezone(tz).date():
        ends = day + timedelta(days=last <= first)
        yield day, _readings(day, first, tz), _readings(ends, last, tz)
        day += timedelta(days=1)


def quiet_blocks(
    windows: list[str], tz: ZoneInfo, since: datetime, until: datetime
) -> list[tuple[datetime, datetime]]:
    """Every occurrence of the daily windows that touches [since, until). Where the clock
    change moves an edge, the window takes the longer reading: quiet stays quiet."""
    blocks = []
    for first, last in map(parse_window, windows):
        for _, begins, ends in _occurrences(first, last, tz, since, until):
            a, b = min(begins), max(ends)
            if a < until and b > since:
                blocks.append((a, b))
    return blocks


def minutes_left(at: str | None, now: datetime) -> int:
    """Whole minutes until this instant; -1 when there is none or it has passed. The minute
    that has just begun is 0, "now"."""
    if at is None:
        return -1
    left = (datetime.fromisoformat(at) - now).total_seconds()
    return max(0, int(left // 60)) if left > -60 else -1


def is_quiet(blocks, start: datetime, end: datetime) -> bool:
    return any(start < b and a < end for a, b in blocks)


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def parse_days(value: str) -> tuple[set[int], str]:
    """({0, 1, 2, 3, 4}, "06:30") from "mon-fri 06:30"; no days when none are named."""
    days, _, rest = value.strip().rpartition(" ")
    found: set[int] = set()
    for part in filter(None, days.lower().split(",")):
        first, _, last = part.strip().partition("-")
        if not {first, last or first} <= {*DAYS}:
            raise Invalid(f"days must look like 'mon-fri' or 'sat,sun', got {days!r}")
        a, b = DAYS.index(first), DAYS.index(last or first)
        found |= {*range(a, b + 1)} if a <= b else {*range(a, 7), *range(b + 1)}
    return found, rest


def parse_presence(value: str) -> tuple[set[int], str, str]:
    """({0, 1, 2, 3, 4}, "06:30", "08:00") from "mon-fri 06:30-08:00"; every day when none
    is named."""
    days, window = parse_days(value)
    return days or {*range(7)}, *parse_window(window, whole_day=True)


def absences(
    present: list[str],
    tz: ZoneInfo,
    since: datetime,
    until: datetime,
    sundays: tuple[datetime, datetime] | None = None,
) -> list[tuple[datetime, datetime]]:
    """The times that touch [since, until) in which nobody is there or awake, each from its
    real begin to its real end. `sundays`: holidays, in which every day is one."""
    there = []
    # a weekly window comes back within two weeks, also when the clock change skips it once
    far = timedelta(days=15)
    for days, first, last in map(parse_presence, present):
        for day, begins, ends in _occurrences(
            first, last, tz, since - far, until + far
        ):
            a, b = max(begins), min(ends)
            if a < b:  # the clock change can skip it
                there += _on_its_days((a, b), day.weekday(), days, sundays)
    away, left = [], since - far
    for a, b in [*sorted(there), (until + far, until + far)]:
        if left < a and left < until and a > since:
            away.append((left, a))
        left = max(left, b)
    return away


def _on_its_days(window: tuple, weekday: int, days: set[int], sundays) -> list[tuple]:
    """The parts of a window that count: by the day outside the holidays, and in them as on
    a Sunday."""
    a, b = window
    if sundays is None:
        return [window] if weekday in days else []
    begins, ends = sundays
    parts = [(a, min(b, begins)), (max(a, ends), b)] if weekday in days else []
    if 6 in days:
        parts.append((max(a, begins), min(b, ends)))
    return [(x, y) for x, y in parts if x < y]


def _barred(duration: timedelta, blocks, unattended) -> list[tuple[datetime, datetime]]:
    """Between which moments nothing of this length may start: it would touch a window in
    `blocks`, or end in one of `unattended`."""
    touching = [(a - duration, b) for a, b in blocks]
    return touching + [(a - duration, b - duration) for a, b in unattended]


def latest_start(
    ready_by: datetime, duration: timedelta, blocks, unattended=()
) -> datetime:
    """`ready_by` minus the length, moved before every quiet window it would touch and out
    of those in which it must not end."""
    start, barred = ready_by - duration, _barred(duration, blocks, unattended)
    for a, b in sorted(barred, key=lambda span: span[1], reverse=True):
        if a < start < b:
            start = a
    return start


def earliest_start(
    opens: datetime, duration: timedelta, blocks, unattended=()
) -> datetime:
    """`opens`, moved behind every quiet window it would touch and out of those in which it
    must not end."""
    for a, b in sorted(_barred(duration, blocks, unattended)):
        if a < opens < b:
            opens = b
    return opens


# -- the household's rules: announced in this part of the day, ready by that hour
# --------


def match_rule(rules, now: datetime, tz: ZoneInfo, sundays=None):
    """The config.DeadlineRule whose bracket holds the time of day at `now`, or None. One
    that names the day on which it would be ready goes before one that names none.
    `sundays`: holidays, as in absences()."""
    shown, usual = now.astimezone(tz).time(), None
    for rule in rules:
        a, b = (time(*parse_hhmm(t)) for t in rule.if_started_between)
        if not ((a <= shown < b) if a < b else (shown >= a or shown < b)):
            continue  # it may wrap midnight
        days, by = parse_days(rule.finish_by)
        if not days:
            usual = rule
            continue
        # by the calendar: a clock change may skip that time, on a day it does not name
        day = now.astimezone(tz).date() + timedelta(days=shown >= time(*parse_hhmm(by)))
        ready, _ = _readings(day, by, tz)
        is_holiday = sundays is not None and sundays[0] <= ready < sundays[1]
        if (6 if is_holiday else day.weekday()) in days:
            return rule
    return usual


class RuleConflict(Invalid):
    """`not_before` of a rule lies after its finish time."""


def rule_times(rule, now: datetime, tz: ZoneInfo) -> tuple[datetime | None, datetime]:
    """(earliest start or None, finish time) of a rule at `now`. The earliest start is the
    next `not_before` when it comes before the finish. When it does not, it has passed
    since the bracket began (21:30, asked for at 22:00) and binds no more, or the rule
    contradicts itself. NoSuchTime when the clock change skips one of them."""
    _, by = parse_days(rule.finish_by)
    finish = next_local(by, now, tz)
    if rule.not_before is None:
        return None, finish
    opens = next_local(rule.not_before, now, tz)
    if opens < finish:
        return opens, finish
    today = now.astimezone(tz).date()
    days = (today - timedelta(days=1), today)

    def last(hhmm: str) -> datetime:
        return max(t for d in days for t in _readings(d, hhmm, tz) if t <= now)

    if last(rule.not_before) < last(rule.if_started_between[0]):
        raise RuleConflict(
            f"not_before {rule.not_before} lies after finish_by {rule.finish_by}"
        )
    return None, finish
