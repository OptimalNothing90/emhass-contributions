"""Trigger templates: appliance recipes with start-time-dependent deadlines."""

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flexd.config import TemplateDefinition
from flexd.localtime import RuleConflict, match_rule, next_local, rule_times
from flexd.models import Demand

log = logging.getLogger(__name__)


class TemplateRunWithdrawn(Exception):
    """The run existed when the re-trigger was checked and was withdrawn before it
    could be refreshed. Deliberately not a KeyError: the transports map KeyError to
    404 "unknown template", which misnamed this race (#1 Lows). Trigger again to
    start a new run."""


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

        window_start, deadline = self._times(defn, now)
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

    def _times(
        self, defn: TemplateDefinition, now: datetime
    ) -> tuple[datetime | None, datetime]:
        """(window start, deadline) the household's rules give at `now`."""
        rule = match_rule(defn.deadline_rules, now, self._tz)
        if rule is None:
            log.warning(
                "template %s: no bracket for %s, using default_finish_in_h",
                defn.id,
                now.astimezone(self._tz).time(),
            )
            return None, now + timedelta(hours=defn.default_finish_in_h)
        try:
            return rule_times(rule, now, self._tz)
        except RuleConflict as exc:
            log.warning("template %s: %s; ignored", defn.id, exc)
            return None, next_local(rule.finish_by, now, self._tz)
