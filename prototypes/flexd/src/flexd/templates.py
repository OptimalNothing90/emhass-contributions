"""Trigger templates: appliance recipes with start-time-dependent deadlines."""

import logging
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from flexd.config import TemplateDefinition
from flexd.localtime import at_local, next_local
from flexd.models import Demand

log = logging.getLogger(__name__)


class TemplateRunWithdrawn(Exception):
    """The run existed when the re-trigger was checked and was withdrawn before it
    could be refreshed. Deliberately not a KeyError: the transports map KeyError to
    404 "unknown template", which misnamed this race (#1 Lows). Trigger again to
    start a new run."""


def _to_time(hhmm: str) -> time:
    h, m = map(int, hhmm.split(":"))
    return time(h, m)


class TemplateManager:
    def __init__(
        self,
        definitions: list[TemplateDefinition],
        *,
        tz: str,
        registry,
        default_ttl_s: int,
    ):
        self._defs = {d.id: d for d in definitions}
        self._tz = ZoneInfo(tz)
        self._registry = registry
        self._ttl = default_ttl_s

    def start(self, template_id: str, *, source: str, now: datetime) -> Demand:
        defn = self._defs[template_id]  # KeyError -> transport maps to 404

        # Re-trigger while the run is still pending = pure refresh (spec): deadlines are
        # computed exactly once at first trigger; a flapping event must not move them
        # across a rule boundary. Pending means BOTH before the deadline (a trigger inside
        # the post-deadline grace window is a genuine new appliance run) AND unexpired
        # (refresh rejects expired demands; an expired-but-unswept run is a new run too).
        existing = self._registry.get(template_id)
        if (
            existing is not None
            and existing.deadline > now
            and existing.expires_at > now
        ):
            try:
                return self._registry.refresh(template_id, source=source, now=now)
            except KeyError as exc:
                # withdrawn between get() and refresh(): name the race, not the template
                raise TemplateRunWithdrawn(
                    f"template run {template_id!r} was withdrawn while being "
                    "re-triggered; trigger again to start a new run"
                ) from exc

        window_start, deadline = self.times(defn, now)
        demand = Demand(
            id=template_id,
            source=source,
            type=defn.type,
            energy_target_wh=defn.energy_wh,
            nominal_power_w=defn.nominal_power_w,
            interruptible=defn.interruptible,
            modulating=defn.modulating,
            window_start=window_start,
            deadline=deadline,
            expires_at=deadline + timedelta(seconds=self._ttl),
            ttl_s=self._ttl,  # refresh bumps by exactly default_ttl_s, not by time-to-deadline
        )
        return self._registry.upsert(demand, now=now)

    def get(self, template_id: str) -> TemplateDefinition:
        return self._defs[template_id]

    def times(
        self, defn: TemplateDefinition, now: datetime
    ) -> tuple[datetime | None, datetime]:
        """(earliest start, finish time) the household's rules give at `now`.
        NoSuchTime when a rule names a time the clock change skips."""
        rule = self._match_rule(defn, now.astimezone(self._tz).time())
        if rule is None:
            return None, now + timedelta(hours=defn.default_finish_in_h)
        deadline = next_local(rule.finish_by, now, self._tz)
        opens = None if rule.not_before is None else self._rule_start(rule, now)
        if opens is not None and opens >= deadline:
            log.warning(
                "template %s: not_before %s lies after finish_by %s; ignored",
                defn.id,
                rule.not_before,
                rule.finish_by,
            )
            opens = None
        return opens, deadline

    def _match_rule(self, defn: TemplateDefinition, t: time):
        for rule in defn.deadline_rules:
            a, b = (
                _to_time(rule.if_started_between[0]),
                _to_time(rule.if_started_between[1]),
            )
            inside = (a <= t < b) if a < b else (t >= a or t < b)  # wrap bracket
            if inside:
                return rule
        log.warning(
            "template %s: no bracket for %s, using default_finish_in_h", defn.id, t
        )
        return None

    def _rule_start(self, rule, now: datetime) -> datetime | None:
        """`not_before` of the evening (or morning) the rule is about: the first one
        after its bracket began. None when it has passed: 21:30 asked for at 22:00."""
        begin = rule.if_started_between[0]
        today = now.astimezone(self._tz).date()
        past = [
            t
            for day in (today - timedelta(days=1), today)
            for t in at_local(day, begin, self._tz)
            if t <= now
        ]
        since = max(past, default=now) - timedelta(seconds=1)
        opens = next_local(rule.not_before, since, self._tz)
        return opens if opens > now else None
