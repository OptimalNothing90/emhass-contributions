"""Fresh runtime parameters for every solve, from a file or a URL (docs/forecasts.md).

A document that cannot be used raises StaleInputs, and flexd skips the cycle instead of
solving on old data. Its text is the reason people read. Age alone is not enough: lists
are positional, and after a change in the middle of a step the next solve begins a step
later than the document was made for. `first_step_start` tells.
"""

import asyncio
import json
from datetime import datetime

import httpx

from flexd.aggregator import FLEXD_CANONICAL_KEYS, FLEXD_LEGACY_ALIASES
from flexd.config import RuntimeParamsProviderConfig, without_secrets
from flexd.fixed_loads import PER_LOAD_KEYS, check_lists
from flexd.models import parse_generated_at

# bounds the whole fetch, not httpx's per-read timeout: a trickling server must
# not hold the cycle lock open
FETCH_TIMEOUT_S = 10.0
# forecasts are a few KB; anything bigger is not a provider document
MAX_DOC_BYTES = 1_000_000
# an HTTP error body is the relay's own explanation (a bridge answering 503 with
# text); keep enough to read, bounded. The scheduler uses the same bound for the
# EMHASS 4xx log tail.
MAX_ERROR_BODY_CHARS = 500
# an ISO 8601 instant with offset is under 40 characters
MAX_STAMP_CHARS = 64
# the StaleInputs text is retained on MQTT and written to last_cycle.json; a
# document key or value echoed into it must never make either unbounded
MAX_REASON_CHARS = 1000
# lists the aggregator overrides and drops with a warning anyway: their length says
# nothing about the forecasts, so they are not held to prediction_horizon
_FLEXD_OWNED_KEYS = FLEXD_CANONICAL_KEYS | FLEXD_LEGACY_ALIASES
# one entry per load or battery, and that entry can be a series over the horizon
PER_LOAD_SERIES = {
    "cost_forecast_per_deferrable_load",
    "def_availability",
    "heater_desired_temperatures",
}
PER_BATTERY_SERIES = {
    "battery_availability",
    "battery_discharge_availability",
    "soc_floor",
}
THERMAL_SERIES = ("min_temperatures", "max_temperatures", "desired_temperatures")
# looks back, not ahead: as long as the open tariff interval
INTERVAL_HISTORY = "capacity_charge_current_interval_history"


def _reject_constant(name: str):
    # NaN / Infinity are not JSON; EMHASS would choke on them later
    raise ValueError(f"{name} is not valid JSON")


class StaleInputs(Exception):
    """The provider document is unusable for this cycle; the message says why.
    The text is bounded here, at the one place every reason passes through."""

    def __init__(self, message: str):
        if len(message) > MAX_REASON_CHARS:
            message = message[: MAX_REASON_CHARS - 3] + "..."
        super().__init__(message)


class RuntimeParamsProvider:
    def __init__(
        self,
        cfg: RuntimeParamsProviderConfig,
        *,
        horizon_steps: int,
        fixed_loads: int = 0,
        batteries: int | None = None,
    ):
        self._path = cfg.path
        self._url = cfg.url
        self.max_age_s = cfg.max_age_s
        # for people: reasons travel to every client
        self.source = without_secrets(str(cfg.path or cfg.url))
        # what flexd sends as prediction_horizon; every forecast list must match it
        self._horizon_steps = horizon_steps
        # per-load lists are as long as this instead (flexd.fixed_loads)
        self._fixed_loads = fixed_loads
        # number_of_batteries from the static parameters; the document's own wins
        self._batteries = batteries

    async def fetch(self, *, now: datetime, first_step_start: datetime) -> dict:
        """Return the runtime parameters (metadata keys removed) or raise StaleInputs.
        `first_step_start` is step 0 of the solve about to run (the grid anchor)."""
        text = await self._read()
        if len(text) > MAX_DOC_BYTES:
            raise StaleInputs(
                f"{self.source}: document too large ({len(text)} chars, "
                f"max {MAX_DOC_BYTES})"
            )
        try:
            doc = json.loads(text, parse_constant=_reject_constant)
        except (ValueError, RecursionError) as exc:
            raise StaleInputs(f"{self.source}: not valid JSON ({exc})") from exc
        if not isinstance(doc, dict):
            raise StaleInputs(
                f"{self.source}: document must be a JSON object, got {type(doc).__name__}"
            )
        raw = doc.pop("generated_at", None)
        if not isinstance(raw, str) or not raw:
            raise StaleInputs(f"{self.source}: generated_at missing")
        try:
            generated_at = parse_generated_at(raw)
        except ValueError as exc:
            raise StaleInputs(f"{self.source}: {exc}") from exc
        age_s = (now - generated_at).total_seconds()
        if age_s < -self.max_age_s:
            # a relay clock far ahead would otherwise produce a document that
            # never ages out; small skew (within max_age_s) is tolerated
            raise StaleInputs(
                f"{self.source}: generated_at is {-age_s:.0f}s in the future, "
                f"max_age_s is {self.max_age_s:.0f}"
            )
        if age_s > self.max_age_s:
            raise StaleInputs(
                f"{self.source}: generated_at is {age_s:.0f}s old, "
                f"max_age_s is {self.max_age_s:.0f}"
            )
        stamp = doc.pop("first_step_start", None)
        self._check_first_step(stamp, first_step_start)
        if self._check_lists(doc) and stamp is None:
            raise StaleInputs(
                f"{self.source}: first_step_start missing. The document holds lists over "
                "time, and entry 0 belongs to one step of the grid only"
            )
        return doc

    def _check_first_step(self, raw: object, first_step_start: datetime) -> None:
        """The document must be built for this solve's step 0. Only a document without
        any list over time may leave the stamp out (see fetch)."""
        if raw is None:
            return
        # the text ends up in a retained MQTT payload: never echo an unbounded value
        if not isinstance(raw, str) or not 0 < len(raw) <= MAX_STAMP_CHARS:
            raise StaleInputs(
                f"{self.source}: first_step_start must be an ISO 8601 string, "
                f"got {raw!r:.{MAX_STAMP_CHARS}}"
            )
        try:
            stamped = parse_generated_at(raw, field="first_step_start")
        except ValueError as exc:
            raise StaleInputs(f"{self.source}: {exc}") from exc
        if stamped != first_step_start:
            raise StaleInputs(
                f"{self.source}: first_step_start {stamped.isoformat()} is not this "
                f"solve's first step {first_step_start.isoformat()}"
            )

    def _check_lists(self, doc: dict) -> bool:
        """Lengths of every list EMHASS reads by position; True when the document holds
        a series over the horizon. A wrong length would reach EMHASS as a short or
        shifted forecast, so it is stale, not a warning.

        Three shapes: one value per step (forecasts), one entry per battery, one entry
        per fixed load. The last two can hold a series per entry. Lists that are none of
        these (per-plant PV settings) belong in the static extra_runtime_params."""
        if self._fixed_loads:
            try:
                check_lists(doc, self._fixed_loads)
            except ValueError as exc:
                raise StaleInputs(f"{self.source}: {exc}") from exc
        batteries, named_by = self._batteries, "number_of_batteries"
        if isinstance(doc.get("number_of_batteries"), int):
            batteries = doc["number_of_batteries"]
        positional = False
        for key, value in doc.items():
            if isinstance(value, str) and value.lstrip().startswith("["):
                raise StaleInputs(
                    f"{self.source}: {key} is a text that holds a list; EMHASS would read "
                    "it, but its length cannot be checked. Write a JSON list"
                )
            if not isinstance(value, list) or key == INTERVAL_HISTORY:
                continue
            if value and all(isinstance(v, dict) for v in value):
                if key == "def_load_config" and self._fixed_loads:
                    positional |= self._check_thermal(value)
                continue  # load groups, tanks: not lists over time
            if key in PER_LOAD_KEYS and self._fixed_loads:
                if key in PER_LOAD_SERIES:
                    positional |= self._check_inner(key, value)
                continue
            if key in _FLEXD_OWNED_KEYS:
                continue  # dropped with a warning anyway
            if key.startswith(("battery_", "soc_")):
                nested = any(v is None or isinstance(v, list) for v in value)
                # the short form without a list per battery is for one battery only
                per_step = (
                    key in PER_BATTERY_SERIES and not nested and batteries in (None, 1)
                )
                if not (per_step and len(value) == self._horizon_steps):
                    if batteries is None:
                        batteries, named_by = len(value), key
                    if len(value) != batteries:
                        raise StaleInputs(
                            f"{self.source}: {key} has {len(value)} entries, "
                            f"{named_by} says {batteries} batteries"
                        )
                    if key in PER_BATTERY_SERIES:
                        positional |= self._check_inner(key, value)
                    continue
            self._check_length(key, value)
            positional = True
        return positional

    def _check_inner(self, key: str, value: list) -> bool:
        """Entries that are series themselves; True when there is one."""
        found = False
        for i, series in enumerate(value):
            if not isinstance(series, list):
                continue
            found = True
            self._check_length(f"{key}[{i}]", series)
        return found

    def _check_length(self, name: str, series: list) -> None:
        if len(series) != self._horizon_steps:
            raise StaleInputs(
                f"{self.source}: {name} has {len(series)} entries, "
                f"prediction_horizon is {self._horizon_steps}"
            )

    def _check_thermal(self, configs: list[dict]) -> bool:
        found = False
        for i, config in enumerate(configs):
            for kind, block in config.items():
                if not isinstance(block, dict):
                    continue
                for key in filter(block.__contains__, THERMAL_SERIES):
                    where = f"def_load_config[{i}].{kind}.{key}"
                    found |= self._check_inner(where, [block[key]])
        return found

    def _without_keys(self, text: str) -> str:
        """An answer can repeat the address it was asked at."""
        url = httpx.URL(self._url)
        hidden = {url.username, url.password, *(v for _, v in url.params.multi_items())}
        sent = url.query.decode().split("&")  # percent-encoded
        hidden |= {part.partition("=")[2] for part in sent}
        for key in sorted(filter(None, hidden), key=len, reverse=True):
            text = text.replace(key, "***")
        return without_secrets(text)

    async def _read(self) -> str:
        if self._path is not None:
            try:
                return self._path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise StaleInputs(f"{self.source}: unreadable ({exc})") from exc
        try:
            async with asyncio.timeout(FETCH_TIMEOUT_S):
                async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_S) as client:
                    resp = await client.get(self._url)
                    resp.raise_for_status()
                    return resp.text
        except TimeoutError as exc:
            raise StaleInputs(
                f"{self.source}: fetch timed out after {FETCH_TIMEOUT_S}s"
            ) from exc
        except httpx.HTTPStatusError as exc:
            # the body is the relay's own explanation; keep it readable but bounded
            body = self._without_keys(exc.response.text)
            body = body[:MAX_ERROR_BODY_CHARS].strip()
            detail = f": {body}" if body else ""
            raise StaleInputs(
                f"{self.source}: HTTP {exc.response.status_code}{detail}"
            ) from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise StaleInputs(f"{self.source}: unreachable ({exc})") from exc
