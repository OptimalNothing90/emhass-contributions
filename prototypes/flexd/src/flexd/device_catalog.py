"""Which machines there are, which programs they have, and what is chosen for the next load.

A machine is described in flexd.yaml or was saved by a client; what the file describes is only
changed there. Its programs are those of the description and those its meter has shown
(flexd.learned). Nothing here knows whether a machine runs or waits: that is flexd.devices.
"""

import contextlib
import hashlib
import json
import logging
import threading
from collections.abc import Container
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter, ValidationError

from flexd.config import DeviceDefinition
from flexd.device_types import ATTENDED, SMALL_LOADS
from flexd.errors import ChangedSince, Conflict, Invalid, Refused, Unknown
from flexd.learned import Group, Learned
from flexd.localtime import as_iso
from flexd.metering import BIN, QUIET
from flexd.needs import ANY, JUST_NOW, Program, ProgramNeed
from flexd.storage import read_json, write_json
from flexd.words import Language, Words

log = logging.getLogger(__name__)

_FILE = TypeAdapter(dict[str, str])
_NUMBERS = TypeAdapter(dict[str, dict[str, int]])
# A machine that flexd has not seen running yet. The run goes on for as long as the meter
# says so (DeviceManager.runs_on); nobody can tell its end.
UNKNOWN = Program(
    id="unknown", energy_wh=100, duration_min=QUIET / JUST_NOW, origin="unknown"
)


def _numbers(raw: object) -> dict[str, dict[str, int]]:
    """device -> program -> its number; ValueError when two have the same."""
    found = _NUMBERS.validate_python(raw)
    for known in found.values():
        if len({*known.values()}) < len(known) or min(known.values(), default=1) < 1:
            raise ValueError("two programs with one number")
    return found


def as_json(device: DeviceDefinition) -> dict:
    return device.model_dump(mode="json", exclude_none=True)


def version_of(device: DeviceDefinition) -> str:
    """Another one after every change."""
    text = json.dumps(as_json(device), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def in_short(exc: ValidationError) -> str:
    """Where and what, without repeating the input."""
    return "; ".join(
        f"{'.'.join(map(str, e['loc'])) or 'device'}: {e['msg']}" for e in exc.errors()
    )


@contextmanager
def refusing():
    try:
        yield
    except ValidationError as exc:
        raise Invalid(in_short(exc)) from exc


def programs_in_short(definition: dict) -> list[dict]:
    """How long and how much, instead of whole profiles."""
    return [
        {
            "id": p.id,
            "duration_min": round(p.duration / timedelta(minutes=1)),
            "energy_wh": round(p.mean_w * (p.duration / timedelta(hours=1))),
            "estimate": p.is_estimate,
        }
        for p in DeviceDefinition.model_validate(definition).programs
    ]


def _to_its_end(
    defn: DeviceDefinition, described: Program | None, group: Group
) -> Program:
    """A learned program for planning. Dishes dry at the end with next to no power, and a
    meter takes that for the end: it is not ready before the described program is over. A
    typical one counts only when the runs can have been that."""
    seen = group.program
    if defn.type != "dishwasher" or described is None:
        return seen
    if described.origin == "typical" and not group.typical.may_be(described):
        return seen
    dries = max(0, -(-(described.duration - seen.duration) // BIN))
    return seen.model_copy(update={"profile_w": [*seen.profile_w, *[0.0] * dries]})


class DeviceCatalog:
    def __init__(
        self,
        definitions: list[DeviceDefinition],
        *,
        tz: ZoneInfo,
        lock: threading.RLock,
        path: Path | None,
        reserved: Container[str],
        learned: Learned,
        language: Language,
        choices_path: Path | None,
        numbers_path: Path | None,
    ):
        self._tz = tz
        self._lock = lock  # the manager's: a number is given to what is there
        self.words = Words(language)
        self._numbers_path = numbers_path  # of programs, see numbered()
        self._numbers: dict[str, dict[str, int]] = {}
        if numbers_path is not None and numbers_path.exists():
            found = read_json(numbers_path, _numbers)
            if found is None:
                # Nobody knows any more which number was which. None of them may mean
                # another program now, so all new ones are far away, also after the next
                # time; the entry without a name says from where on.
                days = (datetime.now(UTC) - datetime(2026, 1, 1, tzinfo=UTC)).days
                found = {"": {"": 1000 * (days + 1) + 1}}
            self._numbers = found
        self._choices_path = choices_path
        self._choices: dict[str, str] = (
            choices_path and read_json(choices_path, _FILE.validate_python)
        ) or {}
        self.learned = learned
        self._from_file = {d.id: d for d in definitions}
        self._path = path  # None: nothing can be saved
        self.reserved = reserved  # ids of standing demands
        self.saved = self._load()
        self.learned.check_names(self._misnamed)

    def _misnamed(self, device_id: str, group: Group) -> bool:
        """It has the name of an estimate, takes its place, and cannot be it."""
        defn = self.definitions.get(device_id)
        # what was learned may be as wrong as this
        own = {p.id: p for p in defn.programs} if defn else {}
        if group.id not in own or not own[group.id].is_estimate:
            return False
        return not group.typical.is_rightly(group.id, own)

    # -- the machines ------------------------------------------------------------------------
    @property
    def definitions(self) -> dict[str, DeviceDefinition]:
        free = {k: d for k, d in self.saved.items() if k not in self.reserved}
        return free | self._from_file

    def knows(self, device_id: str) -> bool:
        return device_id in self.definitions

    def definition(self, device_id: str) -> DeviceDefinition:
        try:
            return self.definitions[device_id]
        except KeyError:
            known = ", ".join(sorted(self.definitions)) or "none yet"
            raise Unknown(f"unknown device {device_id!r}; known: {known}") from None

    def _load(self) -> dict[str, DeviceDefinition]:
        def check(raw: object) -> dict[str, DeviceDefinition]:
            if not isinstance(raw, list):
                raise TypeError("not a list of devices")
            found: dict[str, DeviceDefinition] = {}
            for entry in raw:
                try:
                    device = DeviceDefinition.model_validate(entry)
                except ValidationError as exc:
                    log.error("saved device skipped: %s", in_short(exc))
                    continue
                if device.id in found:
                    raise ValueError(f"device {device.id} is in it twice")
                found[device.id] = device
            return found

        saved = {} if self._path is None else read_json(self._path, check) or {}
        for name in saved:
            if name in self._from_file or name in self.reserved:
                log.error("saved device %s: flexd.yaml uses this id and counts", name)
        return saved

    def check_saved(self, device_id: str) -> None:
        if device_id in self._from_file:
            raise Conflict(
                f"device {device_id!r} is described in flexd.yaml; change it there"
            )

    def redescribed(
        self,
        device_id: str,
        definition: dict,
        *,
        keep: bool,
        only_new: bool,
        version: str | None,
    ) -> DeviceDefinition:
        """What DeviceManager.save_device() is to save, by what is there and what changes."""
        self.check_saved(device_id)
        if only_new and device_id in self.saved:
            raise Conflict(f"there is a device {device_id!r} already")
        there = self.saved.get(device_id)
        if version is not None and (there is None or version != version_of(there)):
            raise ChangedSince(
                f"{device_id} was changed by somebody else meanwhile; read it again"
            )
        if keep and device_id in self.saved:
            before = as_json(self.saved[device_id])
            before.pop("on_trial", None)  # whoever changes it wants it
            other_type = definition.get("type", before.get("type")) != before.get(
                "type"
            )
            if other_type:  # brings its own programs, and times nobody has changed
                before.pop("programs", None)
                before.pop("any_programs", None)
                kind, usual = before.get("type"), {"quiet": []}
                if kind:
                    usual = as_json(DeviceDefinition(type=kind))
                for key in ("quiet", "deadline_rules"):
                    if before.get(key) == usual.get(key):
                        before.pop(key, None)
            if other_type or "programs" in definition:
                before.pop("default_program", None)
            definition = before | definition
        if definition.get("id", device_id) != device_id:
            raise Invalid("an id cannot change; save a new device, remove the old one")
        with refusing():
            return DeviceDefinition.model_validate(definition | {"id": device_id})

    def write(self, saved: dict[str, DeviceDefinition]) -> None:
        if self._path is None:
            raise Conflict("flexd has no place to save devices")
        kept = [as_json(d) for d in saved.values()]
        for device in kept:  # the version before can read what nobody has set
            if device["attended"] == ATTENDED.get(device.get("type"), "no"):
                del device["attended"]
            if "delay" not in device:
                del device["delay_step_min"]
        write_json(self._path, kept, backup=True)
        self.saved = saved

    def describe_device(self, device_id: str) -> dict:
        """The machine without its needs."""
        return self.describe(self.definition(device_id))

    def describe(self, d: DeviceDefinition) -> dict:
        groups = self.learned.of(d.id)  # once: somebody may name one meanwhile
        programs = self.programs_of(d, groups)
        any_programs = [p.id for p in self._any_programs(d, groups)]
        return {
            "id": d.id,
            "name": self._name(d),
            "programs": list(programs),
            # what somebody can choose from
            "choices": self._choices_of(d, groups),
            "default_program": d.default_program,
            # what is announced without a program
            "next_program": self.next_program(d) or d.default_program,
            "any_programs": any_programs,
            "watch_only": d.watch_only,
            "on_trial": bool(d.on_trial),
            # from its power meter (flexd.learned); `used`: flexd plans with it
            "learned": [
                {
                    "id": g.id,
                    # nobody has said yet which program it was
                    "needs_name": g.is_nameless,
                    "runs": len(g.runs),
                    "duration_min": round(g.typical.minutes),
                    "energy_wh": round(g.typical.energy_wh),
                    "last_seen": as_iso(g.runs[-1].ended_at, self._tz),
                    "used": programs[g.id].origin == "learned",
                }
                for g in groups
            ],
            # is what the meter saw that program? See name_learned()
            "asks": self._question(d, groups),
            # "file": described in flexd.yaml and read-only here
            "origin": "file" if d.id in self._from_file else "saved",
            "definition": as_json(d),
            "version": version_of(d),
            "safety": d.safety,
        }

    @staticmethod
    def _question(d: DeviceDefinition, groups: list[Group]) -> dict | None:
        """When what was seen last can have been exactly one of the programs that are
        described, and nobody has said so."""
        known = {g.id for g in groups if g.named}
        for group in reversed([g for g in groups if not g.named]):
            can_be = [p.id for p in d.programs if group.typical.may_be(p)]
            if len(can_be) == 1 and can_be[0] not in known:
                return {"learned": group.id, "program": can_be[0]}
        return None

    def names(self) -> dict[str, str]:
        return {d.id: self._name(d) for d in self.definitions.values()}

    def _name(self, defn: DeviceDefinition) -> str:
        return defn.name or self.words.machine(
            defn.type, defn.id, not self.has_twin(defn)
        )

    def has_twin(self, defn: DeviceDefinition) -> bool:
        """Another one of the kind has no name either."""
        others = (d for d in self.definitions.values() if d.id != defn.id)
        return any(d.type == defn.type and not d.name for d in others)

    # -- their programs ----------------------------------------------------------------------
    @staticmethod
    def programs_of(
        defn: DeviceDefinition, groups: list[Group], *, as_metered: bool = False
    ) -> dict[str, Program]:
        """Those of the definition, then those only a meter has seen. A learned course of
        power takes the place of an estimate, never of one that somebody wrote. To plan
        with, or `as_metered`, to compare readings with."""
        own = {p.id: p for p in defn.programs}
        seen = {
            g.id: g.program if as_metered else _to_its_end(defn, own.get(g.id), g)
            for g in groups
        }
        better = {k: p for k, p in seen.items() if k not in own or own[k].is_estimate}
        return own | better

    def metered_programs(self, defn: DeviceDefinition) -> dict[str, Program]:
        return self.programs_of(defn, self.learned.of(defn.id), as_metered=True)

    def program(self, defn: DeviceDefinition, name: str | None) -> Program:
        groups = self.learned.of(defn.id)
        name = name or defn.default_program
        if name is None:  # only watched: what it has shown most often
            if not groups:
                return UNKNOWN
            name = max(groups, key=lambda g: len(g.runs)).id
        programs = self.programs_of(defn, groups)
        if name in programs:
            return programs[name]
        known = ", ".join(programs)
        raise Unknown(f"device {defn.id} has no program {name!r}; it has: {known}")

    def _any_programs(
        self, defn: DeviceDefinition, groups: list[Group]
    ) -> list[Program]:
        """What `any` may use, the default first: a tie goes to it."""
        nameless = {g.id for g in groups if g.is_nameless}
        there = self.programs_of(defn, groups)
        wanted = defn.any_programs
        if wanted is None:
            wanted = [k for k in there if k not in nameless | SMALL_LOADS]
        found = [there[k] for k in dict.fromkeys(wanted) if k in there]
        return sorted(found, key=lambda p: p.id != defn.default_program)

    def other_programs(
        self, defn: DeviceDefinition, need: ProgramNeed
    ) -> list[Program]:
        allowed = self._any_programs(defn, self.learned.of(defn.id))
        return [p for p in allowed if p.id != need.program.id]

    def pick(
        self, defn: DeviceDefinition, name: str | None
    ) -> tuple[Program, list[Program]]:
        """(the program, what flexd may choose from when it is `any`)"""
        if name != ANY or ANY in (p.id for p in defn.programs):
            return self.program(defn, name), []
        if found := self._any_programs(defn, self.learned.of(defn.id)):
            return found[0], found
        raise Invalid(f"device {defn.id} has none of the programs in its any_programs")

    def _choices_of(
        self, d: DeviceDefinition, groups: list[Group] | None = None
    ) -> list[str]:
        groups = self.learned.of(d.id) if groups is None else groups
        names = [*self.programs_of(d, groups)]
        # a program of the machine that has this name counts as itself
        if len(self._any_programs(d, groups)) > 1 and ANY not in names:
            names.append(ANY)
        return names

    def name_learned(self, device_id: str, learned: str, program: str) -> dict:
        """`program` the same as `learned`: it is none of those that are described."""
        defn = self.definition(device_id)
        self.learned.name(device_id, learned, program)
        return self.describe(defn)

    def forget_learned(self, device_id: str, learned: str) -> None:
        self.definition(device_id)
        self.learned.forget(device_id, learned)

    # -- the one for the next load -----------------------------------------------------------
    def next_program(self, defn: DeviceDefinition) -> str | None:
        """Chosen for the next load, as long as the machine has it."""
        wanted = self._choices.get(defn.id)
        with contextlib.suppress(Refused):
            if wanted and self.pick(defn, wanted):
                return wanted
        return None

    def keep_choice(self, device_id: str, program: str | None) -> None:
        choices = {k: p for k, p in self._choices.items() if k != device_id}
        if program is not None:
            choices[device_id] = program
        if choices != self._choices and self._choices_path is not None:
            write_json(self._choices_path, choices)
        self._choices = choices

    # -- programs as numbers -----------------------------------------------------------------
    def numbered(self, device_id: str) -> dict[int, str]:
        """number -> program, for clients that know nothing but numbers. A program keeps its
        number for good: whatever is added gets the next one, and that of one that is gone is
        not used again, not even when the machine is removed and comes back."""
        with self._lock:
            names = self._choices_of(self.definition(device_id))
            known = self._numbers.get(device_id, {})
            if new := [name for name in names if name not in known]:
                begins = self._numbers.get("", {}).get("", 1)
                first = max(known.values(), default=begins - 1) + 1
                known = known | {name: i for i, name in enumerate(new, first)}
                numbers = self._numbers | {device_id: known}
                if self._numbers_path is not None:
                    write_json(self._numbers_path, numbers)
                self._numbers = numbers
            return dict(sorted((known[name], name) for name in names))

    def number_of(self, device_id: str, program: str | None) -> int:
        """None: the one that is announced without a program. 0: there is none."""
        defn = self.definition(device_id)
        name = program or self.next_program(defn) or defn.default_program
        with self._lock:  # also one that runs, and the machine has it no more
            self.numbered(device_id)
            return self._numbers.get(device_id, {}).get(name, 0)

    def program_of(self, device_id: str, number: int) -> str | None:
        """None for 0; what a radio button gives when nothing is chosen."""
        named = self.numbered(device_id)
        if number and number not in named:
            known = ", ".join(f"{n} = {name}" for n, name in named.items())
            raise Invalid(f"{device_id} has no program {number}; it has {known}")
        return named.get(number)
