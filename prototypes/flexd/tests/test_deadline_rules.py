"""When something has to be ready, by the rules of the house (flexd.localtime)."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from flexd.config import DeadlineRule, FlexdConfig
from flexd.localtime import NoSuchTime, match_rule, rule_times

BERLIN = ZoneInfo("Europe/Berlin")
RULES = [
    {"if_started_between": "06:00-12:00", "finish_by": "15:00"},
    {"if_started_between": "20:00-06:00", "not_before": "01:00", "finish_by": "06:30"},
]


def times(at, rules=RULES):
    now = datetime.fromisoformat(at).replace(tzinfo=BERLIN)
    rule = match_rule([DeadlineRule(**r) for r in rules], now, BERLIN)
    opens, due = rule_times(rule, now, BERLIN) if rule else (None, None)
    return [t and f"{t.astimezone(BERLIN):%d %H:%M}" for t in (opens, due)]


@pytest.mark.parametrize(
    "at, opens, due",
    [
        ("2026-07-05T08:00", None, "05 15:00"),
        ("2026-07-05T14:00", None, None),  # no rule for it
        ("2026-07-05T22:00", "06 01:00", "06 06:30"),
        ("2026-07-06T00:30", "06 01:00", "06 06:30"),
        ("2026-07-06T02:00", None, "06 06:30"),  # it has passed and binds no more
    ],
)
def test_the_rule_of_the_hour(at, opens, due):
    assert times(at) == [opens, due]


def test_rules_that_overlap_stop_flexd():
    later = {"if_started_between": "11:00-14:00", "finish_by": "16:00"}
    with pytest.raises(ValueError, match="overlap"):
        FlexdConfig(deadline_rules=[*RULES, later])


def test_a_time_that_the_clock_skips_is_refused():
    night = [{"if_started_between": "00:00-00:00", "finish_by": "02:30"}]
    with pytest.raises(NoSuchTime):
        times("2026-03-28T21:00", night)
    # 02:45 summer time: 02:30 comes once more, 45 minutes later
    now = datetime(2026, 10, 25, 0, 45, tzinfo=UTC)
    _, due = rule_times(DeadlineRule(**night[0]), now, BERLIN)
    assert due == datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
