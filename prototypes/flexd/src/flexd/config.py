"""Every setting of flexd: its name, default, unit and what it is for, once.

A setting comes from its default, flexd.yaml or an environment variable, which wins
(FLEXD_ and the name in capitals). What flexd and EMHASS must agree on is asked from
EMHASS when nobody gives it. docs/settings.md is this file, written out:
`python -m flexd.config`. Mistakes stop flexd at the start, never later.
"""

import difflib
import json
import logging
import os
import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SecretStr,
    field_validator,
    model_validator,
)

from flexd.access import split_host
from flexd.device_types import (
    ATTENDED,
    DEVICE_TYPES,
    SAFETY,
    TYPE_TIMES,
    DeviceType,
)
from flexd.fixed_loads import check_complete, check_lists, log_defaults
from flexd.localtime import (
    minute_of_day,
    parse_days,
    parse_hhmm,
    parse_presence,
    parse_window,
)
from flexd.models import ID_PATTERN, MAX_POWER_W, Text
from flexd.needs import Program
from flexd.words import Language

Rounding = Literal["nearest", "first", "last"]  # as EMHASS names them

log = logging.getLogger(__name__)

MIN_TOKEN_CHARS = 16  # as EMHASS asks for its own
# a standing demand does not notice when a block starts this much late
START_TOLERANCE_S = 300.0


def setting(default: Any, what: str, unit: str = "", **kw) -> Any:
    extra = {"unit": unit} if unit else None
    return Field(default=default, description=what, json_schema_extra=extra, **kw)


def secret(value: SecretStr | None) -> str | None:
    return None if value is None else value.get_secret_value()


def _span(v, whole_day: bool = False):
    """("06:00", "22:00") from "06:00-22:00" or from a list, there also "6:00"."""
    if isinstance(v, (list, tuple)):
        v = "-".join(str(t).zfill(5) for t in v)
    return parse_window(v, whole_day=whole_day) if isinstance(v, str) else v


class MqttConfig(BaseModel):
    enabled: bool = setting(False, "Publish the plan and take demands over MQTT")
    host: str = setting("localhost", "The broker")
    port: int = setting(1883, "Its port")
    base_topic: str = setting("flexd", "First part of every topic")
    discovery_prefix: str = setting(
        "homeassistant",
        "Every machine appears in Home Assistant by itself, through MQTT discovery under "
        "this topic; empty switches it off",
    )
    username: str | None = setting(
        None, "User at the broker; `flexd` when only a password is given"
    )
    password: SecretStr | None = setting(None, "Password at the broker")
    protocol: Literal["3.1.1", "5"] = setting(
        "3.1.1",
        "`5` lets the broker drop a retained setpoint when its time is over; needs "
        "Mosquitto 1.6 or later",
    )

    @field_validator("protocol", mode="before")
    @classmethod
    def _unquoted_five(cls, v):
        return str(v) if isinstance(v, (int, float)) else v  # YAML reads 5 as a number

    @field_validator("base_topic", "discovery_prefix")
    @classmethod
    def _topic_prefix(cls, v: str, info) -> str:
        name = f"mqtt.{info.field_name}"
        if not v and info.field_name == "discovery_prefix":
            return v
        # a prefix the bridge strips verbatim: no empty segments, no wildcards
        if not v or v.startswith("/") or v.endswith("/") or "//" in v:
            raise ValueError(
                f"{name} must be segments without leading, trailing or "
                f"empty parts, got {v!r}"
            )
        if "+" in v or "#" in v:
            raise ValueError(f"{name} must not contain wildcards, got {v!r}")
        return v


class StandingDefinition(BaseModel):
    """A need that returns daily; see models.Demand."""

    id: str = Field(pattern=ID_PATTERN)
    type: str = "generic"
    nominal_power_w: float = Field(gt=0)
    interruptible: bool = True
    modulating: bool = False

    @model_validator(mode="after")
    def _one_block_is_not_modulating(self):
        if self.modulating and not self.interruptible:
            raise ValueError(f"{self.id}: interruptible: false needs modulating: false")
        return self

    daily_hours: float | None = Field(default=None, gt=0)
    daily_energy_wh: float | None = Field(default=None, gt=0)
    window: tuple[str, str]

    _parse_window = field_validator("window", mode="before")(_span)

    def whole_steps_h(self, step_min: int) -> float:
        """Hours of the steps that lie wholly in the window; only those can be planned. A
        window past midnight ends on the next day."""
        opens, closes = map(minute_of_day, self.window)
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
    """Announced in this part of the day, ready by that hour."""

    if_started_between: tuple[str, str]  # may pass midnight
    not_before: str | None = None
    # "06:30", or with the days on which it is to be ready, as in `at_home`: "sat-sun 07:00"
    finish_by: str

    @field_validator("if_started_between", mode="before")
    @classmethod
    def _parse_bracket(cls, v):
        return _span(v, whole_day=True)

    @field_validator("finish_by")
    @classmethod
    def _parse_finish(cls, v):
        parse_hhmm(parse_days(v)[1])
        return v


def _minutes(span: tuple[str, str]) -> set[int]:
    """The minutes of the day in it; it may pass midnight."""
    a, b = map(minute_of_day, span)
    return {*range(a, b)} if a < b else {*range(a, 24 * 60), *range(b)}


def _no_bracket_overlap(rules: list[DeadlineRule]) -> list[DeadlineRule]:
    """One with days and one without may meet: the days count."""
    seen: set[tuple[int, int | None]] = set()
    for rule in rules:
        days, _ = parse_days(rule.finish_by)
        minutes = _minutes(rule.if_started_between)
        minutes = {(m, day) for m in minutes for day in days or [None]}
        if seen & minutes:
            raise ValueError(
                f"deadline_rules brackets overlap at {rule.if_started_between}"
            )
        seen |= minutes
    return rules


Rules = Annotated[list[DeadlineRule], AfterValidator(_no_bracket_overlap)]


MOST = 30  # programs, rules or windows of one machine


class DeviceDefinition(BaseModel):
    """A machine with one or more programs (flexd.needs, flexd.devices). flexd suggests
    and records; the household starts it."""

    model_config = ConfigDict(extra="forbid")

    type: DeviceType | None = None
    id: str = Field(pattern=ID_PATTERN)  # the type when not given
    name: Text | None = Field(default=None, max_length=60)
    # people start it when they like, for example because it cannot be started from outside:
    # flexd suggests nothing and says from its power meter how long it runs
    watch_only: bool = False
    # those of the type when not given; none is enough for one that is only watched
    programs: list[Program] = Field(default=[], max_length=MOST)
    default_program: str | None = None  # the first one when not given
    # those flexd may choose from when somebody asks for `any`, a learned one by its name;
    # all but `quick` when not given
    any_programs: list[str] | None = Field(default=None, min_length=1, max_length=MOST)
    # when it has to be ready; the type's or the house's rules when not given, [] for none
    deadline_rules: Rules | None = Field(default=None, max_length=MOST)
    quiet: list[str] = Field(
        default=[], max_length=MOST
    )  # daily windows in which it must not run, "22:00-06:00"
    # what somebody has to be at home for (`at_home`): the type's when not given
    attended: Literal["no", "end", "run"] = "no"
    # its own timer: hours until it starts or until it is ready, the time of day, or none.
    # Not given: nobody has said
    delay: Literal["start-in", "ready-in", "clock", "none"] | None = None
    delay_step_min: int = Field(default=60, ge=1, le=180)
    # Nobody has described it: a report named its power and how long it runs. It goes again
    # a week after its last run, unless somebody saves it without this.
    on_trial: Literal[True] | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_type(cls, data):
        kind = data.get("type") if isinstance(data, dict) else None
        if not isinstance(kind, str) or kind not in DEVICE_TYPES:
            return data
        # the time a watched one still runs is read from what it has really shown
        programs = {} if data.get("watch_only") else {"programs": DEVICE_TYPES[kind]}
        times = {"attended": ATTENDED.get(kind, "no")} | TYPE_TIMES.get(kind, {})
        return {"id": kind} | programs | times | data

    @field_validator("quiet")
    @classmethod
    def _windows(cls, v: list[str]) -> list[str]:
        for window in v:
            parse_window(window)
        return v

    @model_validator(mode="after")
    def _names(self):
        ids = [p.id for p in self.programs]
        if not ids and not self.watch_only:
            raise ValueError(
                f"device {self.id}: programs: give at least one, or a type that has some"
            )
        if len(set(ids)) != len(ids):
            raise ValueError(f"device {self.id}: program ids must differ, got {ids}")
        if self.default_program is None:
            self.default_program = ids[0] if ids else None
        elif self.default_program not in ids:
            raise ValueError(
                f"device {self.id}: default_program {self.default_program!r} is none of "
                f"{ids}"
            )
        return self

    @property
    def safety(self) -> dict | None:
        """The quiet times its type has for safety, why, and whether it keeps them."""
        if self.type not in SAFETY:
            return None
        quiet = TYPE_TIMES[self.type]["quiet"]
        wanted, kept = (
            set().union(*(_minutes(parse_window(w)) for w in windows))
            for windows in (quiet, self.quiet)
        )
        return {"quiet": quiet, "why": SAFETY[self.type], "kept": wanted <= kept}

    def least_peak_w(self, step: timedelta) -> float:
        """What it draws at least once in a step, with its lightest program."""
        return min((max(p.on_grid(step)) for p in self.programs), default=0.0)


class PowerGroupConfig(BaseModel):
    """Loads that together must not draw more than `max_power_w`, on the average of each
    step, or devices of which only one runs at a time. A planning rule: it protects no
    circuit."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=ID_PATTERN)
    max_power_w: float | None = Field(default=None, gt=0, le=MAX_POWER_W)
    one_at_a_time: bool = False
    members: list[str] = Field(min_length=1)  # ids of devices or demands

    @model_validator(mode="after")
    def _says_something(self):
        if self.max_power_w is None and not self.one_at_a_time:
            raise ValueError(f"{self.id}: give max_power_w or one_at_a_time: true")
        return self


class RuntimeParamsProviderConfig(BaseModel):
    path: Path | None = setting(
        None, "A file; relative means under `data_dir`. Either this or `url`"
    )
    url: str | None = setting(None, "An address to GET it from")
    max_age_s: float = setting(
        900.0,
        "How old the document may be when flexd plans",
        "s",
        gt=0,
        allow_inf_nan=False,
    )

    @model_validator(mode="after")
    def _exactly_one_source(self):
        if (self.path is None) == (self.url is None):
            raise ValueError("runtime_params_provider needs exactly one of path or url")
        return self


class EvccOptimizerConfig(BaseModel):
    enabled: bool = setting(
        False,
        "Plan evcc's cars: be the server in its `OPTIMIZER_URI`. Read "
        "docs/evcc.md first",
    )
    evcc_url: str | None = setting(
        None,
        "Where evcc answers, to see which batteries it controls, what its cars are called "
        "and where its page is; when not given, port 7070 of the caller, without names",
    )


HOUSE_RULES = [
    DeadlineRule(if_started_between="05:00-14:00", finish_by="18:00"),
    DeadlineRule(if_started_between="14:00-05:00", finish_by="06:30"),
]


class FlexdConfig(BaseModel):
    # an error about one key must not print the tokens and passwords beside it
    model_config = ConfigDict(hide_input_in_errors=True)

    emhass_url: str = setting("http://localhost:5000", "Where EMHASS answers")
    emhass_token: SecretStr | None = setting(
        None, "EMHASS's API token, the value of `EMHASS_API_TOKEN` there"
    )
    timezone: str = setting(
        "UTC", "The house's clock, an IANA name such as `Europe/Berlin`"
    )
    language: Language = setting(
        "en",
        "Of the messages for the household and for whoever looks after flexd: `en` or `de`",
    )
    currency: str | None = setting(
        None,
        "Of the prices, such as `EUR`, for the page. When not given: the one evcc names, "
        "else amounts have no sign",
        pattern=r"^[A-Z]{3}$",
    )
    # None: what EMHASS says, see agree_with_emhass
    timestep_min: int | None = setting(
        None, "Length of a step, `optimization_time_step` in EMHASS", "min", gt=0
    )
    ts_round: Rounding | None = setting(
        None, "How a plan's first step is rounded, `method_ts_round` in EMHASS"
    )
    horizon_steps: int | None = setting(
        None, "How far ahead to plan; 24 hours when not given", "steps", gt=0
    )
    data_dir: Path = setting(Path("/data"), "Where flexd keeps its files")
    port: int = setting(8321, "Port of REST and the simple API")
    log_level: str = setting("INFO", "`DEBUG`, `INFO`, `WARNING` or `ERROR`")
    api_token: SecretStr | None = setting(
        None, "Changes over HTTP need this token; at least 16 characters"
    )
    api_token_for_reads: bool = setting(False, "Reading needs the token too")
    allowed_hosts: list[str] = setting(
        [], "Public names flexd is reached by; addresses and local names need no entry"
    )
    mqtt: MqttConfig = MqttConfig()
    deadline_rules: Rules = setting(
        HOUSE_RULES,
        "Ready by when, for machines without rules of their own. `finish_by` may name the "
        "days on which it holds, like `sat-sun 07:00`; a holiday is a Sunday",
    )
    min_saving: float = setting(
        0.02,
        "Shown start times stay until others save the house more than this",
        "currency of the prices",
        ge=0,
        allow_inf_nan=False,
    )
    worth_waiting: float = setting(
        0.05,
        "A machine is suggested to start at once unless waiting saves the house this much",
        "currency of the prices",
        ge=0,
        allow_inf_nan=False,
    )
    at_home: list[str] = setting(
        [],
        "When somebody is usually at home and awake, like `06:30-22:00` or `mon-fri "
        "16:00-22:00`: washing ends then, a dryer runs only then. When empty, washing ends "
        "between 05:15 and 22:00, and a dryer keeps to its quiet times",
    )
    cycle_offset_s: float = setting(
        5.0, "flexd plans this long after each step begins", "s", ge=0
    )
    planning_budget_s: float = setting(
        300.0,
        "What one cycle may take, all its calculations",
        "s",
        ge=30,
        allow_inf_nan=False,
    )
    stale_after_cycles: int = setting(
        2, "A plan may be used for this long when no newer one comes", "steps", ge=0
    )
    default_ttl_s: int = setting(
        3600, "How long a simple-API demand outlives its deadline", "s"
    )
    max_demands: int = setting(
        32, "More needs at a time are refused, so that EMHASS can cope", ge=1
    )
    save_debounce_s: float = setting(
        5.0, "Refreshes within this time share one write to the disk", "s", ge=0
    )
    runtime_params_provider: RuntimeParamsProviderConfig | None = None
    extra_runtime_params: dict = setting(
        {}, "Sent to EMHASS with every request, for values that never change"
    )
    fixed_loads: int = setting(
        0,
        "How many loads EMHASS plans without flexd; they keep the first numbers",
        ge=0,
    )
    fixed_load_names: list[str] = setting(
        [],
        "What the page and agents call them, in their order; also those of an automation "
        "that asks through flexd",
    )
    solve_without_demands: bool = setting(
        False, "Plan also while nothing is needed, for fixed loads and a battery"
    )
    evcc_optimizer: EvccOptimizerConfig = EvccOptimizerConfig()
    devices: list[DeviceDefinition] = setting([], "Machines with a program")
    # sixteen are what EMHASS takes
    power_groups: list[PowerGroupConfig] = setting(
        [], "Loads that together stay below a power", max_length=16
    )
    standing_demands: list[StandingDefinition] = setting([], "Needs that return daily")

    _origins: dict[str, str] = PrivateAttr(default_factory=dict)

    @field_validator("at_home")
    @classmethod
    def _presence(cls, v: list[str]) -> list[str]:
        for window in v:
            parse_presence(window)
        return v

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
    def _divides_the_hour(cls, v: int | None) -> int | None:
        # aggregator.grid_anchor aligns on the UTC clock, which equals EMHASS's
        # wall-clock alignment only for steps that divide 60
        if v is not None and 60 % v:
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


# -- every setting by name -----------------------------------------------------------------


def _leaves(model=FlexdConfig, path: tuple[str, ...] = ()) -> Iterator[tuple]:
    """(path, field) of each setting; the blocks mqtt, evcc_optimizer and
    runtime_params_provider are entered, lists are one setting."""
    for name, field in model.model_fields.items():
        block = next(
            (
                t
                for t in (field.annotation, *get_args(field.annotation))
                if isinstance(t, type) and issubclass(t, BaseModel)
            ),
            None,
        )
        if block and field.description is None:
            yield from _leaves(block, (*path, name))
        else:
            yield (*path, name), field


def env_name(path: tuple[str, ...]) -> str:
    return "FLEXD_" + "_".join(path).upper().replace("PARAMS_PROVIDER", "PARAMS")


# lists of objects are too much for one variable
_ENV_MAP = {
    env_name(path): path
    for path, field in _leaves()
    if path[-1] == "allowed_hosts" or not isinstance(field.default, (list, dict))
}
_PROVIDER = "runtime_params_provider"


def settings(cfg: FlexdConfig) -> list[dict]:
    """Every setting with its value and where that comes from. Secrets only say whether
    they are set."""
    out = []
    for path, field in _leaves():
        value: Any = cfg
        for key in path:
            value = getattr(value, key, None)
        name = ".".join(path)
        out.append(
            {
                "name": name,
                "value": _plain(value),
                "default": _plain(field.default),
                "unit": (field.json_schema_extra or {}).get("unit"),
                "what": field.description,
                "env": env_name(path) if env_name(path) in _ENV_MAP else None,
                "origin": cfg._origins.get(name, "default"),
            }
        )
    return out


def _plain(value: Any) -> Any:
    """As JSON can say it, without what may be a secret: tokens, the user and the query of
    an address, and whatever somebody sends to EMHASS along with a name."""
    if isinstance(value, SecretStr):
        return "set"
    if isinstance(value, dict):
        return sorted(map(str, value))
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_none=True)
    if isinstance(value, Path):
        return value.as_posix()
    return without_secrets(value) if isinstance(value, str) else value


def without_secrets(text: str) -> str:
    """Addresses in it lose the user and the query: tokens hide there."""
    text = re.sub(r"(\w://)[^/@\s]*@", r"\1***@", text)
    return re.sub(r"(\w://[^\s?'\"]*)\?[^\s'\"]*", r"\1?***", text)


def reference() -> str:
    """docs/settings.md"""
    lines = [
        "# Settings",
        "",
        "<!-- written by `python -m flexd.config`; change src/flexd/config.py instead -->",
        "",
        "flexd needs none of these in a normal house except where EMHASS is, its token and",
        "your time zone. Put them into `flexd.yaml` or into the environment, which wins.",
        "`GET /api/v1/settings` shows what a running flexd uses and where it comes from.",
        "",
        "| Setting | Default | What it is for | Environment |",
        "|---|---|---|---|",
    ]
    for item in settings(FlexdConfig()):
        default = item["default"]
        if item["name"] in ("timestep_min", "ts_round"):
            shown = "as EMHASS"
        elif item["name"] == "deadline_rules":
            shown = "; ".join(
                f"{'-'.join(r['if_started_between'])} by {r['finish_by']}"
                for r in default
            )
        elif default in (None, [], {}):
            shown = "-"
        else:
            shown = f"`{json.dumps(default) if isinstance(default, bool) else default}`"
        if default not in (None, [], {}) and item["unit"]:
            shown += f" {item['unit']}"
        env = f"`{item['env']}`" if item["env"] else "-"
        lines.append(f"| `{item['name']}` | {shown} | {item['what']} | {env} |")
    kinds = ", ".join(f"`{k}`" for k in DEVICE_TYPES)
    lines += [
        "",
        f"Device types with programs of their own: {kinds}. What goes into the lists is in",
        "[devices](devices.md) and in `flexd.yaml.example`.",
        "",
        "`FLEXD_CONFIG` names the file (`/config/flexd.yaml`). Without a file the defaults",
        "and the environment count.",
        "",
    ]
    return "\n".join(lines)


# -- reading -------------------------------------------------------------------------------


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
    needs = {d.id: d.least_peak_w(step) for d in cfg.devices}
    needs |= {
        d.id: 0 if d.modulating else d.nominal_power_w for d in cfg.standing_demands
    }
    seen = set()
    for group in cfg.power_groups:
        if group.id in seen:
            raise ValueError(f"duplicate power group id {group.id!r}")
        seen.add(group.id)
        others = {d.id for d in cfg.standing_demands}
        if group.one_at_a_time and (wrong := others & {*group.members}):
            raise ValueError(
                f"power group {group.id}: one_at_a_time is for devices, not for "
                f"{', '.join(sorted(wrong))}"
            )
        for member in group.members:
            if member not in needs:
                log.warning(
                    "power group %s: %r is no device or standing demand; it "
                    "counts only while a demand has this id",
                    group.id,
                    member,
                )
            elif group.max_power_w and needs[member] > group.max_power_w:
                raise ValueError(
                    f"power group {group.id}: {member} alone draws "
                    f"{needs[member]:.0f} W, more than {group.max_power_w:.0f} W"
                )


def _read_file(path: Path) -> dict:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise SystemExit(
            f"flexd: config root must be a mapping, got {type(raw).__name__}"
        )
    return raw


def _set_from_env(raw: dict) -> dict[str, str]:
    """Environment over file. Returns the origin of every setting that is given."""
    origins = {}
    for path, _ in _leaves():
        node: Any = raw
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        if node is not None:
            origins[".".join(path)] = "file"
    given = {}
    for env, path in _ENV_MAP.items():
        value = os.environ.get(env)
        # compose passes "" for what .env does not have
        if value is not None and value.strip():
            given[env] = path
            node = raw
            for key in path[:-1]:
                node = node.setdefault(key, {})
            node[path[-1]] = value
            origins[".".join(path)] = "environment"
    sources = [env for env, path in given.items() if path[-1] in ("path", "url")]
    if len(sources) > 1:
        raise SystemExit(f"flexd: set only one of {', '.join(sorted(sources))}")
    if sources:  # it takes the place of the other one in the file
        other = "url" if given[sources[0]][-1] == "path" else "path"
        raw[_PROVIDER].pop(other, None)
        origins.pop(f"{_PROVIDER}.{other}", None)
    return origins


def load_config(path: Path | str | None) -> FlexdConfig:
    """`None`: no file. What EMHASS has to say is still missing, see
    agree_with_emhass."""
    if path is not None and not Path(path).is_file():
        raise SystemExit(f"flexd: config file not found at {path}")
    raw = {} if path is None else _read_file(Path(path))
    _warn_of_unknown(raw)
    origins = _set_from_env(raw)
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
    # without fixed_loads they are for those of an automation that asks through flexd
    if cfg.fixed_loads and len(cfg.fixed_load_names) > cfg.fixed_loads:
        raise ValueError(
            f"fixed_load_names has {len(cfg.fixed_load_names)} names, fixed_loads is "
            f"{cfg.fixed_loads}"
        )
    if cfg.fixed_loads:
        if provider is None:
            check_complete(cfg.extra_runtime_params, cfg.fixed_loads)
        else:  # the document may bring what is missing here; checked per solve
            check_lists(cfg.extra_runtime_params, cfg.fixed_loads)
        log_defaults(cfg.extra_runtime_params, cfg.fixed_loads)
    _check_names(cfg)
    cfg._origins = origins
    return cfg


REMOVED = {
    "templates": "0.7.0 and does nothing: make a device of each (docs/devices.md), or register a "
    "demand with its deadline (docs/clients)",
}


def _warn_of_unknown(raw: dict) -> None:
    """A mistyped api_token would leave the door open without a word."""
    known: dict[str, set[str]] = {}
    for path, _ in _leaves():
        known.setdefault(".".join(path[:-1]), set()).add(path[-1])
    known[""] |= {name for name in known if name}
    for block, names in known.items():
        given = raw.get(block) if block else raw
        for key in given if isinstance(given, dict) else ():
            if not block and key in REMOVED:
                log.warning("flexd.yaml: %s is gone since %s", key, REMOVED[key])
            elif key not in names:
                near = difflib.get_close_matches(str(key), names, 1)
                hint = f"; do you mean {near[0]}?" if near else ""
                where = f"{block}." if block else ""
                log.warning("flexd.yaml: no setting %s%s, ignored%s", where, key, hint)


def _check_names(cfg: FlexdConfig) -> None:
    """One id, one thing: a machine that is also a standing demand would be planned twice."""
    owner: dict[str, str] = {}
    for kind, entries in (
        ("standing demand", cfg.standing_demands),
        ("device", cfg.devices),
    ):
        for entry in entries:
            if owner.get(entry.id) == kind:
                raise ValueError(f"duplicate {kind} id {entry.id!r}")
            if entry.id in owner:
                raise ValueError(
                    f"{kind} id {entry.id!r} collides with a {owner[entry.id]}; it "
                    "would be planned twice"
                )
            owner[entry.id] = kind


FALLBACK = {"timestep_min": 30, "ts_round": "nearest"}  # EMHASS's own defaults


def emhass_values(emhass: dict | None) -> dict[str, Any]:
    """What EMHASS's configuration says about the settings both sides must share, None
    where it says nothing. ValueError when flexd cannot work with it."""
    said = {
        "timestep_min": (emhass or {}).get("optimization_time_step"),
        "ts_round": (emhass or {}).get("method_ts_round"),
    }
    checked = FlexdConfig.model_validate(said)
    return {name: getattr(checked, name) for name in said}


def agree_with_emhass(cfg: FlexdConfig, emhass: dict | None) -> None:
    """Take from EMHASS's configuration what nobody gave, and name what differs. With a
    different step or rounding flexd refuses every plan. The rest of the checks that
    need the length of a step follow here."""
    theirs = emhass_values(emhass)
    for name, value in theirs.items():
        own = getattr(cfg, name)
        if own is None:
            setattr(cfg, name, FALLBACK[name] if value is None else value)
            cfg._origins[name] = "default" if value is None else "EMHASS"
            if value is None:
                log.warning(
                    "EMHASS does not say %s; %s is a guess", name, FALLBACK[name]
                )
        elif value not in (None, own):
            log.error(
                "%s is %s here and %s in EMHASS: no plan will fit. Remove it from "
                "flexd's settings, then EMHASS's value counts",
                name,
                own,
                value,
            )
    if cfg.horizon_steps is None:
        cfg.horizon_steps = 24 * 60 // cfg.timestep_min
    uses_clock = cfg.devices or cfg.standing_demands
    if uses_clock and "timezone" not in cfg._origins:
        log.warning("timezone is not set: times of day are read as UTC")
    _check_power_groups(cfg)
    _check_standing(cfg)


def _check_standing(cfg: FlexdConfig) -> None:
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
        elif cfg.cycle_offset_s > START_TOLERANCE_S and (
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


if __name__ == "__main__":
    print(reference(), end="")
