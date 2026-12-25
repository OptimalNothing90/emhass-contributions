"""Times of day as the household says them, resolved once into instants."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from flexd.models import parse_generated_at


class NoSuchTime(ValueError):
    """The clock change skips this time of day."""


def parse_hhmm(value: str) -> tuple[int, int]:
    hour, _, minute = value.partition(":")
    ok = len(value) == 5 and hour.isdecimal() and minute.isdecimal()
    if not ok or int(hour) > 23 or int(minute) > 59:
        raise ValueError(f"time of day must look like '06:30', got {value!r}")
    return int(hour), int(minute)


def parse_window(value: str) -> tuple[str, str]:
    first, _, last = value.partition("-")
    parse_hhmm(first), parse_hhmm(last)
    if first == last:
        raise ValueError(f"window {value!r} has no length")
    return first, last


def at_local(day: date, hhmm: str, tz: ZoneInfo) -> list[datetime]:
    """Every instant on `day` that a clock shows as `hhmm`: one, two in the hour the
    autumn change repeats, none in the hour the spring change skips."""
    hour, minute = parse_hhmm(hhmm)
    found = []
    for fold in (0, 1):
        local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
        instant = local.replace(fold=fold).astimezone(UTC)
        shown = instant.astimezone(tz)
        if (shown.hour, shown.minute) == (hour, minute) and instant not in found:
            found.append(instant)
    return found


def next_local(hhmm: str, now: datetime, tz: ZoneInfo) -> datetime:
    """The next time a clock shows `hhmm`. NoSuchTime when it would be a time that does
    not exist: silently taking another one would move a hard deadline."""
    day = now.astimezone(tz).date()
    for _ in range(2):
        instants = at_local(day, hhmm, tz)
        if not instants:
            hour, minute = parse_hhmm(hhmm)
            gap = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
            if gap.astimezone(UTC) > now:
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
        return parse_generated_at(value, field="time").astimezone(UTC)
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
            h, m = parse_hhmm(first)
            begin = datetime(day.year, day.month, day.day, h, m, tzinfo=tz, fold=0)
            to = day + timedelta(days=wraps)
            h, m = parse_hhmm(last)
            end = datetime(to.year, to.month, to.day, h, m, tzinfo=tz, fold=1)
            a, b = begin.astimezone(UTC), end.astimezone(UTC)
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
