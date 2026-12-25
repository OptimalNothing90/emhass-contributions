"""flexd.yaml loading with FLEXD_* env overrides. Fail loud at boot, never at runtime."""

import json
import logging
import os
import re
from datetime import timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)

from flexd.access import split_host
from flexd.fixed_loads import check_complete, check_lists, log_defaults
from flexd.localtime import parse_window
from flexd.models import ID_PATTERN, MAX_POWER_W
from flexd.needs import Program

log = logging.getLogger(__name__)

MIN_TOKEN_CHARS = 16  # as EMHASS asks for its own
# a start later than this costs a standing demand time it can feel (standing.py has the
# same number for the remainder of a slot)
OFFSET_TOLERANCE_S = 300.0
_WINDOW_RE = re.compile(r"^(\d{2}:\d{2})-(\d{2}:\d{2})$")


class MqttConfig(BaseModel):
    enabled: bool = False
    host: str = "localhost"
    port: int = 1883
    base_topic: str = "flexd"
    username: str | None = None
    password: str | None = Field(default=None, repr=False)
    # "5" lets the broker drop a retained setpoint when its time is over; needs a broker
    # with MQTT 5 (Mosquitto 1.6 or later)
    protocol: Literal["3.1.1", "5"] = "3.1.1"

    @field_validator("protocol", mode="before")
    @classmethod
    def _unquoted_five(cls, v):
        return str(v) if isinstance(v, (int, float)) else v  # YAML reads 5 as a number

    @field_validator("base_topic")
    @classmethod
    def _topic_prefix(cls, v: str) -> str:
        # a prefix the bridge strips verbatim: no empty segments, no wildcards
        # (#1 Medium 10)
        if not v or v.startswith("/") or v.endswith("/") or "//" in v:
            raise ValueError(
                f"mqtt.base_topic must be segments without leading, trailing or "
                f"empty parts, got {v!r}"
            )
        if "+" in v or "#" in v:
            raise ValueError(f"mqtt.base_topic must not contain wildcards, got {v!r}")
        return v


def _one_block_is_not_modulating(defn):
    """Same rule as Demand: caught at boot instead of on the first registration."""
    if defn.modulating and not defn.interruptible:
        raise ValueError(f"{defn.id}: interruptible: false needs modulating: false")
    return defn


class StandingDefinition(BaseModel):
    id: str = Field(pattern=ID_PATTERN)
    type: str = "generic"
    nominal_power_w: float = Field(gt=0)
    daily_hours: float | None = Field(default=None, gt=0)
    daily_energy_wh: float | None = Field(default=None, gt=0)
    window: tuple[str, str]
    interruptible: bool = True
    modulating: bool = False  # see Demand.modulating

    _block = model_validator(mode="after")(_one_block_is_not_modulating)

    @field_validator("window", mode="before")
    @classmethod
    def _parse_window(cls, v):
        if isinstance(v, str):
            m = _WINDOW_RE.match(v)
            if not m:
                raise ValueError(f"window must look like '06:00-22:00', got {v!r}")
            start, end = m.group(1), m.group(2)
            if start == end:
                raise ValueError(f"window {v!r} has no length")
            return (start, end)
        return v

    def whole_steps_h(self, step_min: int) -> float:
        """Hours of the steps that lie wholly in the window; only those can be planned. A
        window past midnight ends on the next day."""
        opens, closes = (
            int(h) * 60 + int(m) for h, m in (t.split(":") for t in self.window)
        )
        closes += 24 * 60 if closes <= opens else 0
        return (closes // step_min - -(-opens // step_min)) * step_min / 60

    @property
    def effective_daily_hours(self) -> float:
        # spec precedence: energy wins over hours when both given
        if self.daily_energy_wh is not None:
            return self.daily_energy_wh / self.nominal_power_w
        if self.daily_hours is not None:
            return self.daily_hours
        raise ValueError(
            f"standing demand {self.id}: daily_hours or daily_energy_wh required"
        )


class DeadlineRule(BaseModel):
    if_started_between: tuple[str, str]
    not_before: str | None = None
    finish_by: str

    @field_validator("if_started_between", mode="before")
    @classmethod
    def _parse_bracket(cls, v):
        # unlike standing windows, brackets MAY wrap midnight (start >= end is legal)
        if isinstance(v, str):
            m = _WINDOW_RE.match(v)
            if not m:
                raise ValueError(f"bracket must look like '06:00-12:00', got {v!r}")
            return (m.group(1), m.group(2))
        return v


def _no_bracket_overlap(rules: list[DeadlineRule]) -> list[DeadlineRule]:
    def to_min(hhmm: str) -> int:
        h, m = map(int, hhmm.split(":"))
        return h * 60 + m

    def minutes(rule) -> set[int]:
        a, b = (
            to_min(rule.if_started_between[0]),
            to_min(rule.if_started_between[1]),
        )
        if a < b:
            return set(range(a, b))
        return set(range(a, 24 * 60)) | set(range(b))  # wraps midnight

    seen: set[int] = set()
    for rule in rules:
        mins = minutes(rule)
        if seen & mins:
            raise ValueError(
                f"deadline_rules brackets overlap at {rule.if_started_between}"
            )
        seen |= mins
    if seen and len(seen) < 24 * 60:
        log.info(
            "template deadline_rules leave gaps; triggers there use default_finish_in_h"
        )
    return rules


class TemplateDefinition(BaseModel):
    id: str = Field(pattern=ID_PATTERN)
    type: str = "generic"
    nominal_power_w: float = Field(gt=0)
    energy_wh: float = Field(gt=0)
    interruptible: bool = True
    modulating: bool = False  # see Demand.modulating
    default_finish_in_h: float = Field(default=8, gt=0)
    deadline_rules: list[DeadlineRule] = []

    _block = model_validator(mode="after")(_one_block_is_not_modulating)

    @field_validator("deadline_rules")
    @classmethod
    def _no_overlap(cls, rules):
        return _no_bracket_overlap(rules)


class DeviceDefinition(BaseModel):
    """A machine with one or more programs (flexd.needs, flexd.devices). flexd suggests
    and records; the household starts it."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=ID_PATTERN)
    name: str | None = None
    programs: list[Program] = Field(min_length=1)
    default_program: str | None = None  # the first one when not given
    # when it has to be ready, by the time of day it is announced
    deadline_rules: list[DeadlineRule] = []
    quiet: list[str] = []  # daily windows in which it must not run, "22:00-06:00"

    @field_validator("quiet")
    @classmethod
    def _windows(cls, v: list[str]) -> list[str]:
        for window in v:
            parse_window(window)
        return v

    @model_validator(mode="after")
    def _names(self):
        _no_bracket_overlap(self.deadline_rules)
        ids = [p.id for p in self.programs]
        if len(set(ids)) != len(ids):
            raise ValueError(f"device {self.id}: program ids must differ, got {ids}")
        if self.default_program is None:
            self.default_program = ids[0]
        elif self.default_program not in ids:
            raise ValueError(
                f"device {self.id}: default_program {self.default_program!r} is none of "
                f"{ids}"
            )
        return self


class PowerGroupConfig(BaseModel):
    """Loads that together must not draw more than `max_power_w`, on the average of each
    step. A planning rule: it protects no circuit."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=ID_PATTERN)
    max_power_w: float = Field(gt=0, le=MAX_POWER_W)
    members: list[str] = Field(min_length=1)  # ids of devices or demands


class RuntimeParamsProviderConfig(BaseModel):
    """Source of fresh EMHASS runtime parameters, read before every solve (see
    flexd.runtime_params). Exactly one of `path` / `url`."""

    path: Path | None = None
    url: str | None = None
    # the document must be younger than this at solve time; two cycles at the
    # default timestep is a sane starting point
    max_age_s: float = Field(default=900.0, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _exactly_one_source(self):
        if (self.path is None) == (self.url is None):
            raise ValueError("runtime_params_provider needs exactly one of path or url")
        return self


class EvccOptimizerConfig(BaseModel):
    """Answer evcc's optimizer calls (flexd.transports.evcc_optimizer). Spike, off."""

    enabled: bool = False


class FlexdConfig(BaseModel):
    # an error about one key must not print the tokens and passwords beside it
    model_config = ConfigDict(hide_input_in_errors=True)

    emhass_url: str = "http://localhost:5000"
    # EMHASS's API token (EMHASS_API_TOKEN there); None sends no Authorization header
    emhass_token: SecretStr | None = None
    # flexd's own API (flexd.access). None: no token is asked for
    api_token: SecretStr | None = None
    api_token_for_reads: bool = False  # else only requests that change something
    # public names flexd is reached by; addresses and local names need no entry
    allowed_hosts: list[str] = []
    # must equal EMHASS optimization_time_step; every grid computation divides by it
    timestep_min: int = Field(default=30, gt=0)
    horizon_steps: int = 48
    timezone: str = "UTC"
    data_dir: Path = Path("/data")
    stale_after_cycles: int = 2
    default_ttl_s: int = 3600
    # registering a new id beyond this is a 409: bounds the MILP and the registry file
    max_demands: int = Field(default=32, ge=1)
    # refresh bursts coalesce into one registry write per window (0 = write every time)
    save_debounce_s: float = Field(default=5.0, ge=0)
    # must equal EMHASS method_ts_round: flexd anchors its timestep grid on the same rule
    ts_round: Literal["nearest", "first", "last"] = "nearest"
    # the timer cycle fires this many seconds after each grid boundary
    cycle_offset_s: float = Field(default=5.0, ge=0)
    mqtt: MqttConfig = MqttConfig()
    # merged into every optim call, below the provider (provider wins); flexd's
    # own deferrable keys always win over both
    extra_runtime_params: dict = {}
    # fresh forecasts / soc_init per solve; None keeps the static dict only
    runtime_params_provider: RuntimeParamsProviderConfig | None = None
    # how many loads EMHASS plans without flexd; they keep slots 0..N-1 and their lists
    # come from extra_runtime_params or the provider document (flexd.fixed_loads)
    fixed_loads: int = Field(default=0, ge=0)
    # solve on every cycle even with nothing registered: for the fixed loads and a battery
    solve_without_demands: bool = False
    evcc_optimizer: EvccOptimizerConfig = EvccOptimizerConfig()
    standing_demands: list[StandingDefinition] = []
    templates: list[TemplateDefinition] = []
    devices: list[DeviceDefinition] = []
    power_groups: list[PowerGroupConfig] = Field(default=[], max_length=16)  # EMHASS's
    # shown start times stay until others save the house more than this, in the currency
    # of the prices
    min_saving: float = Field(default=0.02, ge=0, allow_inf_nan=False)
    # the time a cycle with machines in it may take, all its solves together
    planning_budget_s: float = Field(default=300.0, ge=30, allow_inf_nan=False)

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _host_names(cls, v):
        hosts = v.replace(",", " ").split() if isinstance(v, str) else v
        for host in hosts or []:
            if host != "*" and split_host(str(host))[1] is not None:
                raise ValueError(
                    f"allowed_hosts: {host!r} must be a name without a port"
                )
        return hosts or []

    @model_validator(mode="after")
    def _reads_need_a_token(self):
        if self.api_token_for_reads and self.api_token is None:
            raise ValueError("api_token_for_reads needs an api_token")
        return self

    @field_validator("timestep_min")
    @classmethod
    def _divides_the_hour(cls, v: int) -> int:
        # aggregator.grid_anchor aligns on the UTC clock, which equals EMHASS's wall-clock
        # alignment only for steps that divide 60
        if 60 % v:
            raise ValueError(f"timestep_min must divide 60, got {v}")
        return v

    @field_validator("timezone")
    @classmethod
    def _valid_tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown IANA timezone {v!r}") from exc
        return v


_ENV_MAP = {
    "FLEXD_EMHASS_URL": ("emhass_url",),
    "FLEXD_EMHASS_TOKEN": ("emhass_token",),
    "FLEXD_API_TOKEN": ("api_token",),
    "FLEXD_API_TOKEN_FOR_READS": ("api_token_for_reads",),
    "FLEXD_ALLOWED_HOSTS": ("allowed_hosts",),
    "FLEXD_TIMESTEP_MIN": ("timestep_min",),
    "FLEXD_HORIZON_STEPS": ("horizon_steps",),
    "FLEXD_TIMEZONE": ("timezone",),
    "FLEXD_DATA_DIR": ("data_dir",),
    "FLEXD_MQTT_ENABLED": ("mqtt", "enabled"),
    "FLEXD_MQTT_HOST": ("mqtt", "host"),
    "FLEXD_MQTT_PORT": ("mqtt", "port"),
    "FLEXD_MQTT_USERNAME": ("mqtt", "username"),
    "FLEXD_MQTT_PASSWORD": ("mqtt", "password"),
    "FLEXD_MQTT_BASE_TOPIC": ("mqtt", "base_topic"),
    "FLEXD_DEFAULT_TTL_S": ("default_ttl_s",),
    "FLEXD_STALE_AFTER_CYCLES": ("stale_after_cycles",),
    "FLEXD_CYCLE_OFFSET_S": ("cycle_offset_s",),
    "FLEXD_EVCC_OPTIMIZER_ENABLED": ("evcc_optimizer", "enabled"),
    "FLEXD_RUNTIME_PARAMS_PATH": ("runtime_params_provider", "path"),
    "FLEXD_RUNTIME_PARAMS_URL": ("runtime_params_provider", "url"),
    "FLEXD_RUNTIME_PARAMS_MAX_AGE_S": ("runtime_params_provider", "max_age_s"),
}

_EMPTY_IS_UNSET = {
    "FLEXD_EMHASS_TOKEN",
    "FLEXD_API_TOKEN",
    "FLEXD_API_TOKEN_FOR_READS",
    "FLEXD_ALLOWED_HOSTS",
    "FLEXD_MQTT_USERNAME",
    "FLEXD_MQTT_PASSWORD",
}

# keys that are mutually exclusive within one node: an env value for one member
# drops the yaml value of the others, so env can swap the source
_ENV_EXCLUSIVE = {("runtime_params_provider",): {"path", "url"}}


def _clean_token(name: str, value) -> str | None:
    """Strip the token and refuse what cannot go into a header; empty means unset.

    Checked here and not in a pydantic validator, whose error text quotes the input.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string; quote it in flexd.yaml")
    value = value.strip()
    if not all("!" <= c <= "~" for c in value):
        raise ValueError(f"{name} must be one line of printable ASCII without spaces")
    return value or None


def _check_power_groups(cfg: FlexdConfig) -> None:
    """A member that never fits makes its group a mistake, not a limit."""
    step = timedelta(minutes=cfg.timestep_min)
    needs = {d.id: min(max(p.on_grid(step)) for p in d.programs) for d in cfg.devices}
    needs |= {
        d.id: 0 if d.modulating else d.nominal_power_w
        for d in (*cfg.standing_demands, *cfg.templates)
    }
    seen = set()
    for group in cfg.power_groups:
        if group.id in seen:
            raise ValueError(f"duplicate power group id {group.id!r}")
        seen.add(group.id)
        for member in group.members:
            if member not in needs:
                log.warning(
                    "power group %s: %r is no device, template or standing demand; it "
                    "counts only while a demand has this id",
                    group.id,
                    member,
                )
            elif needs[member] > group.max_power_w:
                raise ValueError(
                    f"power group {group.id}: {member} alone draws "
                    f"{needs[member]:.0f} W, more than {group.max_power_w:.0f} W"
                )


def load_config(path: Path | str) -> FlexdConfig:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise SystemExit(f"flexd: config file not found at {path}")
    raw = yaml.safe_load(text) or {}
    if not isinstance(raw, dict):
        raise SystemExit(
            f"flexd: config root must be a mapping, got {type(raw).__name__}"
        )
    for keys in _ENV_EXCLUSIVE.values():
        clashing = sorted(
            env
            for env, keypath in _ENV_MAP.items()
            if keypath[-1] in keys and os.environ.get(env) is not None
        )
        if len(clashing) > 1:
            raise SystemExit(f"flexd: set only one of {', '.join(clashing)}")
    for env, keypath in _ENV_MAP.items():
        val = os.environ.get(env)
        if val is None:
            continue
        if env in _EMPTY_IS_UNSET and not val.strip():
            continue  # compose passes "" when .env has none; keep the yaml value
        node = raw
        for key in keypath[:-1]:
            node = node.setdefault(key, {})
        node[keypath[-1]] = val
        group = _ENV_EXCLUSIVE.get(keypath[:-1], set())
        if keypath[-1] in group:
            for sibling in group - {keypath[-1]}:
                node.pop(sibling, None)
    for name in ("emhass_token", "api_token"):
        raw[name] = _clean_token(name, raw.get(name))
    if raw["api_token"] is not None and len(raw["api_token"]) < MIN_TOKEN_CHARS:
        raise ValueError(f"api_token must have at least {MIN_TOKEN_CHARS} characters")
    cfg = FlexdConfig(**raw)
    provider = cfg.runtime_params_provider
    if provider is not None and provider.path is not None:
        # a relative document path means "under data_dir", not the process cwd
        provider.path = cfg.data_dir / provider.path
    try:
        json.dumps(cfg.extra_runtime_params, allow_nan=False)
    except (TypeError, ValueError) as exc:  # YAML reads 2026-12-25 as a date
        raise ValueError(f"extra_runtime_params cannot be sent as JSON: {exc}") from exc
    if cfg.fixed_loads:
        if provider is None:
            check_complete(cfg.extra_runtime_params, cfg.fixed_loads)
        else:  # the document may bring what is missing here; checked per solve
            check_lists(cfg.extra_runtime_params, cfg.fixed_loads)
        log_defaults(cfg.extra_runtime_params, cfg.fixed_loads)
    seen_ids: set[str] = set()
    for sd in cfg.standing_demands:
        if sd.id in seen_ids:
            raise ValueError(f"duplicate standing demand id {sd.id!r}")
        seen_ids.add(sd.id)
    template_ids: set[str] = set()
    for tpl in cfg.templates:
        if tpl.id in template_ids:
            raise ValueError(f"duplicate template id {tpl.id!r}")
        template_ids.add(tpl.id)
    standing_ids = {sd.id for sd in cfg.standing_demands}
    overlap = template_ids & standing_ids
    if overlap:
        raise ValueError(
            f"template ids collide with standing demand ids: {sorted(overlap)}"
        )
    device_ids: set[str] = set()
    for device in cfg.devices:
        if device.id in device_ids:
            raise ValueError(f"duplicate device id {device.id!r}")
        if device.id in standing_ids | template_ids:
            raise ValueError(
                f"device id {device.id!r} is also a template or standing demand; the "
                "machine would be planned twice"
            )
        device_ids.add(device.id)
    _check_power_groups(cfg)
    for sd in cfg.standing_demands:
        # raises at boot if neither hours nor energy given
        spare_h = sd.whole_steps_h(cfg.timestep_min) - sd.effective_daily_hours
        if spare_h < -1e-9:
            log.warning(
                "standing demand %s: %.2f h do not fit into the whole steps of the "
                "window %s-%s",
                sd.id,
                sd.effective_daily_hours,
                *sd.window,
            )
        elif cfg.cycle_offset_s > OFFSET_TOLERANCE_S and (
            spare_h * 3600 < cfg.cycle_offset_s
        ):
            log.warning(
                "standing demand %s: %.2f h in the window %s-%s leave less room than "
                "cycle_offset_s (%.0f s). The full hours need the plan from the cycle "
                "before the window opens; when that one fails they cannot be made up",
                sd.id,
                sd.effective_daily_hours,
                *sd.window,
                cfg.cycle_offset_s,
            )
    return cfg
