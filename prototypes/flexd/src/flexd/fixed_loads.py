"""Loads EMHASS already plans without flexd (heat pump, hot water), as the first slots.

`fixed_loads: N` in flexd.yaml says how many there are. Their per-load lists use EMHASS's
own key names and come from extra_runtime_params or, per solve, from the provider
document. flexd keeps them as slots 0..N-1 and appends its demands behind them.

EMHASS pads a short per-load list with its default and only logs that, so a wrong length
would plan the house with invented values. Here it is an error. For the same reason every
request carries every per-load list EMHASS could otherwise take from its saved settings:
a saved list is numbered for EMHASS's own loads, not for flexd's.
"""

import logging

log = logging.getLogger(__name__)

# What flexd appends per demand to a list it does not compute itself. Values are EMHASS's
# own neutral defaults (v0.21.0: utils.DEF_LOAD_ARRAY_PARAMS, passing_data.md).
# These have a counterpart in EMHASS's saved settings and are always sent.
SAVED = {
    "minimum_power_of_deferrable_loads": 0,
    "overhead_power_of_deferrable_loads": 0,
    "def_load_config": {},
    "is_electric_load": True,
    "cost_forecast_per_deferrable_load": None,
    "set_deferrable_load_single_constant": False,
    "set_deferrable_startup_penalty": 0,
    "deferrable_power_change_cost": 0,
    "deferrable_load_max_cost": 0,
    "set_deferrable_max_startups": 0,
    "def_minimum_on_time": 0,
    "def_minimum_off_time": 0,
}
# runtime-only: absent means the default, so sent only when the user gives them
APPENDED = {
    **SAVED,
    "def_availability": None,
    "def_current_state": False,
    "def_current_on_timesteps": 0,
    "def_current_off_timesteps": 0,
    "def_current_operating_timesteps": 0,
    "def_previous_power": 0,
    "def_previous_power_valid": False,
}
# Read by index, thermal loads and names of Home Assistant sensors: the length is checked,
# nothing is appended (EMHASS numbers the missing sensors itself).
CHECKED_ONLY = {
    "heater_desired_temperatures",
    "heater_start_temperatures",
    "custom_deferrable_forecast_id",
    "custom_deferrable_state_id",
    "custom_predicted_temperature_id",
    "custom_heating_demand_id",
}
# flexd sends these for its demands, so EMHASS never falls back to its saved settings:
# without a value for the fixed loads their configuration would be lost.
REQUIRED = (
    "nominal_power_of_deferrable_loads",
    "operating_hours_of_each_deferrable_load",
    "treat_deferrable_load_as_semi_cont",
    "start_timesteps_of_each_deferrable_load",
    "end_timesteps_of_each_deferrable_load",
)
# sent too, but a runtime-only key: absent means "not running", the same as 0
OPTIONAL = {"def_current_power"}
PER_LOAD_KEYS = {*APPENDED, *CHECKED_ONLY, *REQUIRED, *OPTIONAL}

_TIMESTEPS = "operating_timesteps_of_each_deferrable_load"
LEGACY_NAMES = {
    "P_deferrable_nom": "nominal_power_of_deferrable_loads",
    "def_total_hours": "operating_hours_of_each_deferrable_load",
    "def_start_timestep": "start_timesteps_of_each_deferrable_load",
    "def_end_timestep": "end_timesteps_of_each_deferrable_load",
    "treat_def_as_semi_cont": "treat_deferrable_load_as_semi_cont",
    "set_def_constant": "set_deferrable_load_single_constant",
    "def_start_penalty": "set_deferrable_startup_penalty",
}


GROUPS = "deferrable_load_groups"


def _check_groups(groups, count: int) -> None:
    """A group names loads by number, and only the fixed ones keep theirs."""
    if not isinstance(groups, list) or not all(isinstance(g, dict) for g in groups):
        raise ValueError(f"{GROUPS} must be a list of objects")
    for group in groups:
        for name in group.get("names") or []:
            if str(name).startswith("battery"):
                continue
            try:  # read as EMHASS does (utils.parse_deferrable_group_member)
                number = int(str(name).replace("deferrable", ""))
            except ValueError:
                raise ValueError(f"{GROUPS}: {name!r} names no load") from None
            if not 0 <= number < count:
                raise ValueError(
                    f"{GROUPS}: {name} is not a fixed load (fixed_loads is {count})"
                )


def check_lists(params: dict, count: int) -> None:
    """Raise ValueError when a per-load list in `params` does not describe exactly
    `count` loads. Lists that are absent are not judged here."""
    if params.get("heat_topology"):
        raise ValueError(
            "heat_topology does not work with fixed_loads: EMHASS adds or replaces loads "
            "itself in that mode. Describe the loads with def_load_config"
        )
    if GROUPS in params:
        _check_groups(params[GROUPS], count)
    for key, value in params.items():
        if key in LEGACY_NAMES:
            raise ValueError(f"{key}: use the name {LEGACY_NAMES[key]}")
        if key == _TIMESTEPS:
            # EMHASS zeroes the hours of every load once this key is present
            raise ValueError(f"{key}: use operating_hours_of_each_deferrable_load")
        if key not in PER_LOAD_KEYS:
            continue
        if not isinstance(value, list):
            raise ValueError(
                f"{key} must be a list with one entry per fixed load, "
                f"got {type(value).__name__}"
            )
        if len(value) != count:
            raise ValueError(f"{key} has {len(value)} entries, fixed_loads is {count}")


def check_complete(params: dict, count: int) -> None:
    """check_lists, plus: every list flexd sends itself has values for the fixed loads."""
    check_lists(params, count)
    missing = [key for key in REQUIRED if key not in params]
    if missing:
        raise ValueError(
            f"fixed_loads is {count}, but nothing describes them in {', '.join(missing)}"
        )


def fixed_lists(params: dict, count: int) -> dict[str, list]:
    """Every per-load list a request has to carry, with the fixed loads' entries."""
    check_complete(params, count)
    lists = {k: v for k, v in params.items() if k in PER_LOAD_KEYS}
    return {
        "def_current_power": [0] * count,
        **{key: [default] * count for key, default in SAVED.items()},
        **lists,
    }


def log_defaults(params: dict, count: int) -> None:
    """Once at start: what flexd fills in for the fixed loads."""
    missing = [key for key in (*SAVED, GROUPS) if key not in params]
    if missing:
        log.info(
            "fixed_loads: EMHASS's defaults are sent for lists nobody gives: %s",
            ", ".join(missing),
        )
