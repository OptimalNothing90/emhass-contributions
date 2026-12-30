"""Demand schema. Pure data — no I/O here.

The model is mutable by design; after construction the Registry is the sole
mutator (refresh/updated_at). validate_assignment is deliberately off — see
the registry for the write discipline.
"""

import math
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from unicodedata import category

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    model_validator,
)

from flexd.errors import Invalid

ID_PATTERN = r"^[a-z0-9][a-z0-9-]{0,63}$"
# what a car gets whatever anybody plans is a demand of its own, beside its goal
FORCED = "-forced"

# Sanity ceilings, not physics: anything above is a client bug (or an Infinity token
# that json.loads accepted). One bad register would otherwise poison the whole solve
# until expires_at.
MAX_POWER_W = 1_000_000.0  # 1 MW
MAX_ENERGY_WH = 1_000_000_000.0  # 1 GWh
MAX_TTL_S = 366 * 24 * 3600.0  # one year
CONFIG = "config"  # the source that owns what flexd.yaml describes


FIRST, LAST = datetime(2000, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC)


def in_reach(at: datetime) -> datetime:
    """In UTC. A time centuries away is refused where it comes in, from a client or a file:
    later, sums with it would leave the calendar, and nobody could refuse it any more."""
    try:
        utc = at.astimezone(UTC)
    except OverflowError:
        utc = None
    if utc is None or not FIRST <= utc < LAST:
        raise Invalid(f"{at.isoformat()} is out of range")
    return utc


Instant = Annotated[AwareDatetime, AfterValidator(in_reach)]


def plain(text: str) -> str:
    """One line of what can be seen. Pages, logs and agents read it: it must not break a
    line, hide something or turn round what follows. Joined emojis stay whole."""
    odd = "Cc", "Cf", "Cs", "Zl", "Zp"
    kept = (c if category(c) not in odd or c == "\u200d" else " " for c in text)
    return " ".join("".join(kept).split())


Text = Annotated[str, AfterValidator(plain)]  # that somebody has typed


def parse_generated_at(value: str, field: str = "generated_at") -> datetime:
    """ISO 8601 with Z or an explicit offset; naive values are rejected because their
    instant is ambiguous. `field` names the key in the error message."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise Invalid(f"{field}: {exc}") from exc
    if parsed.utcoffset() is None:
        raise Invalid(f"{field} {value!r} carries no timezone")
    try:
        return in_reach(parsed)
    except Invalid as exc:
        raise Invalid(f"{field} {exc}") from exc


def is_number(value: object) -> bool:
    """A finite one: JSON from Python can carry NaN and Infinity."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def utcnow() -> datetime:
    return datetime.now(UTC)


def on_grid(
    powers: list[float],
    entry: timedelta,
    step: timedelta,
    offset: timedelta,
    most: int | None = None,
) -> list[float]:
    """Mean watts per grid step of a course with `entry` per value that begins `offset`
    after the start of the first step. The energy stays the same; the outer steps may be
    partly idle. A negative offset leaves out what lies before the first step, `most`
    what lies behind so many steps."""
    count = math.ceil((offset + entry * len(powers)) / step - 1e-9)
    count = count if most is None else min(count, most)
    out = [0.0] * max(0, count)
    for i, watts in enumerate(powers):
        begin, end = offset + i * entry, offset + (i + 1) * entry
        for k in range(max(0, int(begin / step)), len(out)):
            overlap = min(end, (k + 1) * step) - max(begin, k * step)
            if overlap <= timedelta(0):
                break
            out[k] += watts * (overlap / step)
    return out


class Demand(BaseModel):
    # a typo'd field (p_min_watt) must be a 422, not a silent no-op. Registry
    # files are dumped from this model, so a reload only ever sees known fields.
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=ID_PATTERN)
    source: str = Field(pattern=ID_PATTERN)
    type: Literal["ev", "thermal", "generic"] = "generic"  # a label, plans nothing
    name: Text | None = Field(default=None, max_length=60)  # for people
    # no counterpart in EMHASS: only the default is accepted (see _finalize)
    flexibility: Literal["shiftable", "committed", "hybrid"] = "shiftable"
    energy_target_wh: float = Field(gt=0, le=MAX_ENERGY_WH, allow_inf_nan=False)
    nominal_power_w: float = Field(ge=1, le=MAX_POWER_W, allow_inf_nan=False)
    # lowest power the device runs at, for modulating demands
    p_min_w: float = Field(default=0, ge=0, le=MAX_POWER_W, allow_inf_nan=False)
    window_start: Instant | None = None
    deadline: Instant
    expires_at: Instant
    priority: int = Field(default=1, ge=0)  # like flexibility
    interruptible: bool = True  # False: planned as one block at nominal power
    # False (default): the device runs at nominal power or not at all -> semi-continuous
    # slot in EMHASS, remaining energy rounded UP to whole timesteps. True: the device
    # modulates -> continuous power, fractional hours are fine.
    modulating: bool = False
    # what it draws whatever anybody plans, in equal parts from window_start to deadline:
    # EMHASS plans the house around it
    course_w: list[Annotated[float, Field(ge=0, le=MAX_POWER_W)]] | None = Field(
        default=None, min_length=1, max_length=1440
    )
    # dated windows in which it must not draw power
    quiet: list[tuple[Instant, Instant]] = Field(default=[], max_length=100)
    # its controller learns of a new plan only minutes later: the step that begins stays as
    # it was planned, else the device starts and stops at every new solution of equal cost
    steady: bool = False
    # what this car gets first, whatever it costs (Actions.plan_car); nobody else sets it.
    # In a power group it takes what others leave
    reserve_of: str | None = Field(default=None, pattern=ID_PATTERN)
    current_power_w: float = Field(default=0, ge=0, le=MAX_POWER_W, allow_inf_nan=False)
    created_at: Instant = Field(default_factory=utcnow)
    updated_at: Instant = Field(default_factory=utcnow)
    # Run identity, assigned by the registry from a registry-wide counter: a new
    # registration (first, after delete, after expiry) gets a fresh, higher value; a
    # re-declaration of a live demand keeps it. The aggregated mapping carries the
    # revision it was solved for, so a slot solved for an older run reads as pending. 0
    # means "not registered yet".
    revision: int = Field(default=0, ge=0)
    ttl_s: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )  # derived below; persisted for refresh semantics. Ceiling applies to explicit values only (see _finalize)

    @model_validator(mode="after")
    def _finalize(self, info: ValidationInfo) -> "Demand":
        if self.window_start is not None and self.window_start >= self.deadline:
            raise ValueError("window_start must be before deadline")
        if self.p_min_w < 1:
            self.p_min_w = 0  # less is no power a device runs at
        if self.p_min_w > self.nominal_power_w:
            raise ValueError("p_min_w must not exceed nominal_power_w")
        if self.course_w is not None and (
            self.window_start is None or max(self.course_w) > self.nominal_power_w
        ):
            raise ValueError("course_w needs window_start and at most nominal_power_w")
        persisted = bool(info.context and info.context.get("persisted"))
        if not persisted:
            # a stored field that changes nothing is a promise nobody keeps
            for name in ("flexibility", "priority"):
                default = type(self).model_fields[name].default
                if getattr(self, name) != default:
                    raise ValueError(
                        f"{name} is not supported: EMHASS cannot express it; leave it "
                        f"out (or {default!r})"
                    )
            if self.modulating and not self.interruptible:
                raise ValueError(
                    "interruptible=false needs modulating=false: EMHASS plans one block "
                    "at nominal power only"
                )
            # Client input: nothing further out than one year. A
            # registry reload is exempt so nothing already persisted is thrown away.
            now = (info.context or {}).get("now") or utcnow()
            for name in ("expires_at", "deadline", "window_start"):
                at = getattr(self, name)
                if at is not None and (at - now).total_seconds() > MAX_TTL_S:
                    raise ValueError(
                        f"{name} must not be more than {MAX_TTL_S:.0f} s (one year) "
                        "from now"
                    )
        if self.ttl_s is None:
            # expires_at in the past -> ttl_s 0: born expired, swept next cycle
            # (intended). Derived ttl is not capped: it must round-trip through the
            # registry file.
            lives = (self.expires_at - self.created_at).total_seconds()
            self.ttl_s = max(0.0, lives if persisted else min(lives, MAX_TTL_S))
        elif not persisted and self.ttl_s > MAX_TTL_S:
            # Only client input is capped. A registry reload passes
            # context={"persisted": True} and may carry any ttl_s, including one lifted
            # by refresh().
            raise ValueError(f"ttl_s must not exceed {MAX_TTL_S:.0f} s (one year)")
        return self

    @property
    def unused(self) -> set[str]:
        """Fields a file need not name, so that a version before them can still read it."""
        kept = ("course_w", "quiet", "steady", "name", "reserve_of")
        return {k for k in kept if not getattr(self, k)}

    @property
    def power(self) -> tuple:
        """What the device can draw; a plan made for another answer is no plan for it."""
        limits = self.nominal_power_w, self.p_min_w, self.modulating
        return *limits, self.interruptible, self.course_w

    @property
    def goal(self) -> dict:
        """What has to be done when, as JSON: a plan made for another goal says nothing
        about this one."""
        opens = self.window_start
        return {
            "energy_wh": self.energy_target_wh,
            "deadline": self.deadline.isoformat(),
            "window_start": opens and opens.isoformat(),
            "quiet": [[a.isoformat(), b.isoformat()] for a, b in self.quiet],
        }

    @property
    def lowest_w(self) -> float:
        """What it draws at least when it runs."""
        if self.course_w is not None:
            return 0.0
        return self.p_min_w if self.modulating else self.nominal_power_w

    def course_from(self, origin: datetime, step: timedelta, most: int) -> list[float]:
        """Mean watts of the fixed course for the next `most` steps from `origin` on; empty
        when it is over or there is none."""
        if self.course_w is None:
            return []
        entry = (self.deadline - self.window_start) / len(self.course_w)
        return on_grid(self.course_w, entry, step, self.window_start - origin, most)

    def goes_on_as(self, other: "Demand") -> bool:
        """As much at the same power, begun at another time; it may have got less since."""
        mine, its = (d.deadline - d.window_start for d in (self, other))
        same = self.nominal_power_w, self.p_min_w
        return mine == its and same == (other.nominal_power_w, other.p_min_w)

    def prolongs(self, other: "Demand | None") -> bool:
        """The same demand, at most with more time to live: nothing to plan anew."""
        return (
            other is not None
            and self.expires_at >= other.expires_at
            and self.wanted == other.wanted
        )

    @property
    def wanted(self) -> dict:
        """What a plan depends on."""
        other = {"created_at", "updated_at", "expires_at", "ttl_s", "revision"}
        return self.model_dump(exclude=other | {"type", "name"})
