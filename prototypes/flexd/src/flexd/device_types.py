"""Machines flexd knows, so that `type: dishwasher` is enough to begin with.

The programs are typical courses of current European machines, rounded: enough to find a
good hour, not to predict a bill. They are marked as estimates until somebody enters or
learns the real ones.
"""

from typing import Literal

from flexd.needs import Program

DeviceType = Literal["dishwasher", "washing-machine", "dryer"]


def _program(name: str, step_min: float, *watts: float) -> Program:
    return Program(id=name, step_min=step_min, profile_w=watts, origin="typical")


# For a few things only: no replacement for a full load, so `any` leaves it out as long as
# the device does not list it (DeviceDefinition.any_programs).
SMALL_LOADS = {"quick"}

# the first program of each is the default
DEVICE_TYPES: dict[DeviceType, list[Program]] = {
    "dishwasher": [
        _program("eco", 30, 900, 100, 60, 60, 60, 700, 20, 10),  # 4 h, 0.95 kWh
        _program("auto", 30, 1300, 150, 100, 800, 20),  # 2.5 h, 1.2 kWh
        _program("quick", 15, 1900, 400, 1700, 200),  # 1 h, 1.05 kWh
    ],
    "washing-machine": [
        _program("eco", 30, 700, 300, 120, 120, 120, 150, 250),  # 3.5 h, 0.9 kWh
        _program("cotton", 30, 1500, 300, 120, 120, 250),  # 2.5 h, 1.1 kWh
        _program("quick", 15, 800, 200, 250),  # 45 min, 0.3 kWh
    ],
    "dryer": [  # with a heat pump
        _program("cupboard", 30, 550, 600, 600, 550, 500, 300),  # 3 h, 1.6 kWh
        _program("quick", 15, 550, 600, 600, 450),  # 1 h, 0.55 kWh
    ],
}

# Times of a type; each one holds until the device has its own. Dryers do not run at night,
# when a fire is hardest to notice (audits/2026-12-25-appliance-model.md has the source);
# "ready by 06:30" would leave them no hour, so one that is loaded late has the next
# morning too.
TYPE_TIMES: dict[str, dict] = {
    "dryer": {
        "quiet": ["22:00-06:00"],
        "deadline_rules": [
            {"if_started_between": "05:00-17:00", "finish_by": "22:00"},
            {"if_started_between": "17:00-05:00", "finish_by": "14:00"},
        ],
    }
}

# What somebody has to be there for, awake: a dryer's whole "run", or the "end" of a program
# whose load does not keep. DeviceDefinition.attended is the device's own.
ATTENDED = {"dryer": "run", "washing-machine": "end"}

# Quiet times that are there for safety, and what to tell somebody who removes them.
SAFETY = {
    "dryer": "Dryers can catch fire, and at night nobody notices: insurers and fire "
    "brigades advise against running one while everybody sleeps or is out."
}
