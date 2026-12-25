"""Times of day as the household says them, resolved once into instants."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from flexd.errors import Invalid
from flexd.models import parse_generated_at


class NoSuchTime(Invalid):
    """The clock change skips this time of day."""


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


def quiet_blocks(
    windows: list[str], tz: ZoneInfo, since: datetime, until: datetime
) -> list[tuple[datetime, datetime]]:
    """Every occurrence of the daily windows that touches [since, until). Where the clock
    change moves an edge, the window takes the longer reading: quiet stays quiet."""
    blocks = []
    for window in windows:
        first, last = parse_window(window)
        wraps = last < first
        day = since.astimezone(tz).date() - timedelta(days=1)
        while day <= until.astimezone(tz).date():
            a = min(_readings(day, first, tz))
            b = max(_readings(day + timedelta(days=wraps), last, tz))
            if a < until and b > since:
                blocks.append((a, b))
            day += timedelta(days=1)
    return blocks


def is_quiet(blocks, start: datetime, end: datetime) -> bool:
    return any(start < b and a < end for a, b in blocks)


def latest_start(ready_by: datetime, duration: timedelta, blocks) -> datetime:
    """`ready_by` minus the length, moved before every quiet window it would touch."""
    start = ready_by - duration
    for a, b in sorted(blocks, reverse=True):
        if start < b and a < start + duration:
            start = a - duration
    return start


def earliest_start(opens: datetime, duration: timedelta, blocks) -> datetime:
    """`opens`, moved behind every quiet window that it would touch."""
    start = opens
    for a, b in sorted(blocks):
        if start < b and a < start + duration:
            start = b
    return start


# -- the household's rules: announced in this part of the day, ready by that hour
# --------


def match_rule(rules, now: datetime, tz: ZoneInfo):
    """The config.DeadlineRule whose bracket holds the time of day at `now`, or None."""
    shown = now.astimezone(tz).time()
    for rule in rules:
        a, b = (time(*parse_hhmm(t)) for t in rule.if_started_between)
        if (a <= shown < b) if a < b else (shown >= a or shown < b):  # wraps midnight
            return rule
    return None


class RuleConflict(Invalid):
    """`not_before` of a rule lies after its finish time."""


def rule_times(rule, now: datetime, tz: ZoneInfo) -> tuple[datetime | None, datetime]:
    """(earliest start or None, finish time) of a rule at `now`. The earliest start is the
    next `not_before` when it comes before the finish. When it does not, it has passed
    since the bracket began (21:30, asked for at 22:00) and binds no more, or the rule
    contradicts itself. NoSuchTime when the clock change skips one of them."""
    finish = next_local(rule.finish_by, now, tz)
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
