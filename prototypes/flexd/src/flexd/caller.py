"""A house whose own automation asks EMHASS, through flexd (docs/one-address.md). It sends
what it has always sent; flexd puts the needs of the house behind its loads. From the first
call on flexd leads no longer: it plans when it is asked, with what it was sent.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args

from flexd.aggregator import MAX_LOADS
from flexd.config import Rounding
from flexd.fixed_loads import (
    APPENDED,
    GROUPS,
    LEGACY_NAMES,
    PER_LOAD_KEYS,
    REQUIRED,
    SAVED,
    TIMESTEPS,
)
from flexd.models import parse_generated_at
from flexd.runtime_params import StaleInputs
from flexd.storage import read_json, write_json

log = logging.getLogger(__name__)

# what EMHASS plans when a request does not say it
STEPS_WHEN_LEFT_OUT = 10
MAX_STEPS = 5760  # and MAX_BATTERIES: what EMHASS 0.21.0 takes
MAX_BATTERIES = 100
# EMHASS's neutral values for the lists flexd always sends
NEUTRAL = {name: 0 for name in REQUIRED} | {
    "treat_deferrable_load_as_semi_cont": True,
    **SAVED,
}
OLD_NAMES = {**LEGACY_NAMES, "num_def_loads": "number_of_deferrable_loads"}
ROUNDINGS = get_args(Rounding)
MOVES_ON = 2  # steps without a call, after which nobody asks any more


@dataclass(frozen=True)
class Inputs:
    """What one plan is made from."""

    steps: int
    loads: int  # those that are not flexd's, the first ones
    extra: (
        dict  # runtime parameters, with a value for each of these loads in every list
    )
    body: dict | None = None  # the request as it came, when somebody has asked


def _for_each(value: object, count: int, neutral: object, name: str) -> list:
    """As EMHASS reads it: one value is for all, and a short list is filled up."""
    if isinstance(value, str):
        raise StaleInputs(f"{name} is a text; flexd reads lists and numbers only")
    if not isinstance(value, list):
        value = [value] * count
    return (value + [neutral] * count)[:count]


def _whole(value: object, name: str, least: int, most: int) -> int:
    is_number = isinstance(value, int | float) and not isinstance(value, bool)
    if not is_number or value not in range(least, most + 1):  # 96.0 is one
        raise StaleInputs(f"{name} is no whole number from {least} to {most}")
    return int(value)


def rounding(body: dict | None) -> str | None:
    """How the request wants its first step rounded; None: by EMHASS's settings."""
    said = (body or {}).get("method_ts_round")
    return said if said in ROUNDINGS else None


def understood(body: dict | None, saved: dict, timestep_min: int) -> Inputs:
    """`saved`: EMHASS's own configuration, for what the request leaves out. What flexd would
    perhaps read otherwise than EMHASS it does not read: StaleInputs with the reason, and the
    request goes on as it came."""
    if body is None:
        raise StaleInputs("the body of the request is no JSON object")
    # null is the same as nothing, and a new name counts for more than an old one
    given = {name: value for name, value in body.items() if value is not None}
    old = {new: given.pop(name) for name, new in OLD_NAMES.items() if name in given}
    given = old | given
    if given.get("heat_topology", saved.get("heat_topology")):
        raise StaleInputs(
            "the request or EMHASS has a heat_topology, in which EMHASS numbers the loads "
            "itself; describe them with def_load_config"
        )
    if (step := given.get("optimization_time_step", timestep_min)) != timestep_min:
        raise StaleInputs(
            f"the request is for steps of {step} min, flexd plans in {timestep_min}"
        )
    if "method_ts_round" in given and rounding(given) is None:
        raise StaleInputs(f"method_ts_round is none of {', '.join(ROUNDINGS)}")
    if "first_time_step_effective_time" in given:
        raise StaleInputs("the request shortens the first step; flexd plans whole ones")

    configs = given.get("def_load_config")
    if configs is not None and not isinstance(configs, list):
        raise StaleInputs("def_load_config is no list")
    named = (
        len(configs) if configs is not None else saved.get("number_of_deferrable_loads")
    )
    loads = given.get("number_of_deferrable_loads", named)
    loads = _whole(loads, "number_of_deferrable_loads", 0, MAX_LOADS)
    if configs is not None and len(configs) != loads:
        raise StaleInputs(f"def_load_config describes {len(configs)} of {loads} loads")
    steps = given.get("prediction_horizon", STEPS_WHEN_LEFT_OUT)
    steps = _whole(steps, "prediction_horizon", 2, MAX_STEPS)
    if "number_of_batteries" in given:
        batteries = given["number_of_batteries"]
        given["number_of_batteries"] = _whole(
            batteries, "number_of_batteries", 1, MAX_BATTERIES
        )
    if not isinstance(given.get("set_use_battery", True), bool):
        raise StaleInputs("set_use_battery is neither true nor false")

    lists = {}
    for name, neutral in NEUTRAL.items():
        value = given.get(name, saved.get(name))
        value = neutral if value is None else value
        lists[name] = _for_each(value, loads, neutral, name)
    if TIMESTEPS in given:  # then EMHASS reads no hours
        counts = _for_each(given[TIMESTEPS], loads, 0, TIMESTEPS)
        lists["operating_hours_of_each_deferrable_load"] = [
            _whole(n or 0, TIMESTEPS, 0, steps) * timestep_min / 60 for n in counts
        ]
    for name in {*APPENDED, "def_current_power"} - NEUTRAL.keys() & given.keys():
        lists[name] = _for_each(given[name], loads, APPENDED.get(name, 0), name)
    for name in lists.keys() & {"def_previous_power", "def_previous_power_valid"}:
        # what is missing is unknown there, and one of the two lists says so for the other
        if isinstance(given[name], list) and len(given[name]) < loads:
            raise StaleInputs(f"{name} has fewer values than there are loads")
    own = {"number_of_deferrable_loads", "prediction_horizon", TIMESTEPS, GROUPS}
    rest = {k: v for k, v in given.items() if k not in own | lists.keys()}
    if not loads:  # what EMHASS has saved for loads it does not have describes none
        rest = {k: v for k, v in rest.items() if k not in PER_LOAD_KEYS}
        return Inputs(steps, 0, rest, body)
    groups = given.get(GROUPS, saved.get(GROUPS)) or []
    return Inputs(steps, loads, {**rest, **lists, GROUPS: groups}, body)


class Caller:
    """What it has sent last. The file only says that there is one: after a restart flexd
    waits for the next call, and must not ask with loads of its own meanwhile."""

    def __init__(self, path: Path | None, timestep_min: int):
        self._path, self._timestep_min = path, timestep_min
        self.last: datetime | None = None
        if path is not None and path.exists():
            known = read_json(path, lambda raw: parse_generated_at(raw["last"]))
            # broken or not: there is an automation that asks
            self.last = known or datetime.fromtimestamp(path.stat().st_mtime, UTC)
        self._inputs: Inputs | None = None
        self._first_step: datetime | None = None
        self._why = "flexd has just started"
        self.ts_round: str | None = None  # when its last request names a rounding

    def called(
        self, body: dict | None, saved: dict | None, now: datetime, first_step: datetime
    ) -> None:
        self.last, self._first_step, self._inputs = now, first_step, None
        if self._path is not None:
            # without it flexd would ask by itself after a restart
            write_json(self._path, {"last": now.isoformat()}, needed=False)
        try:
            if saved is None:
                raise StaleInputs("EMHASS does not say how it is configured")
            self._inputs = understood(body, saved, self._timestep_min)
        except StaleInputs as exc:
            self._why = str(exc)

    def leave(self) -> None:
        """flexd asks by itself again."""
        if self._path is not None:
            self._path.unlink(missing_ok=True)
        self.last = self._inputs = self.ts_round = None

    def inputs(self, first_step: datetime) -> Inputs:
        """For a plan that begins there."""
        if self._first_step != first_step:
            raise StaleInputs(
                f"your automation has asked last at {self.last.isoformat()}; flexd plans "
                "again when it asks"
            )
        if self._inputs is None:
            raise StaleInputs(self._why)
        return self._inputs

    def is_quiet_for_now(self, first_step: datetime, step: timedelta) -> bool:
        """It has not asked in this step yet, and will."""
        at = self._first_step
        return (
            at is not None and at != first_step and first_step - at <= MOVES_ON * step
        )

    def has_asked_for(self, first_step: datetime) -> bool:
        return self._first_step == first_step
