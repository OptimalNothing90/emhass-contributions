"""One plain value per URL, for clients like Loxone that cannot read JSON."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from flexd.actions import Actions
from flexd.cars import BY_HAND
from flexd.household import REMIND_MIN
from flexd.models import ID_PATTERN, MAX_ENERGY_WH, MAX_POWER_W, MAX_TTL_S
from flexd.localtime import minutes_left
from flexd.needs import LIVE, MAX_DURATION_MIN
from flexd.transports import loxone

MAX_HOURS = MAX_TTL_S / 3600
SOURCE = Field(pattern=ID_PATTERN)


def _number(default=None, **bounds):
    """A bounded, finite query number: "Infinity" and 1e308 pass as floats and break
    the arithmetic with times."""
    return Query(default=default, allow_inf_nan=False, **bounds)


class Wishes(BaseModel):
    """Times are ISO 8601 with an offset, or HH:MM for the next occurrence."""

    source: str = SOURCE
    # the device's default when left out; "any": flexd chooses
    program: str | None = None
    ready_by: str | None = None  # the device's rule when left out
    not_before: str | None = None
    # the device or need whose load it takes over, for example the washing machine
    after: str | None = None
    transfer_min: float | None = None  # 15 when left out
    load: str | None = None  # what is in it: "sports kit"
    another: bool = False  # one more load, which waits until the machine is free
    then: str | None = None  # the device that takes it over: wash, then dry
    take: bool = False  # I do what flexd says: the first time it finds is taken
    loaded: bool = False  # it is in the machine now, for a load that had to wait


def _as_lines(values: dict[str, int]) -> str:
    return "".join(f"{name}={value}\n" for name, value in values.items())


def create_simple_router(actions: Actions) -> APIRouter:
    router = APIRouter(prefix="/simple", default_response_class=PlainTextResponse)

    @router.get("/status")
    def status():
        return actions.state()

    # -- energy ----------------------------------------------------------------------
    @router.post("/demands/register", status_code=201)
    def register(
        source: str = Query(...),
        id: str = Query(...),
        power_w: float | None = _number(gt=0, le=MAX_POWER_W),
        energy_wh: float | None = _number(gt=0, le=MAX_ENERGY_WH),
        hours: float | None = _number(gt=0, le=MAX_HOURS),
        deadline_in_h: float = _number(8, gt=0, le=MAX_HOURS),
        window_start_in_h: float | None = _number(ge=0, le=MAX_HOURS),
        modulating: bool = False,
    ):
        """Either `energy_wh` or `hours`; the energy counts when both are given."""
        if power_w is None:
            raise HTTPException(status_code=400, detail="power_w required")
        if energy_wh is None and hours is None:
            raise HTTPException(status_code=400, detail="energy_wh or hours required")
        actions.register_in(
            id=id,
            source=source,
            nominal_power_w=power_w,
            energy_target_wh=hours * power_w if energy_wh is None else energy_wh,
            deadline_in_h=deadline_in_h,
            window_start_in_h=window_start_in_h,
            modulating=modulating,
        )
        return "1"

    # Reading never answers 404: a Loxone input takes "0" as off whatever its error
    # settings are. Whether flexd works is what /simple/status says.

    @router.get("/demands/{demand_id}/setpoint")
    def setpoint(demand_id: str):
        dv, _ = actions.setpoint(demand_id)
        return str(round(dv.setpoint_w)) if dv else "0"

    @router.get("/demands/{demand_id}/on")
    def on(demand_id: str):
        dv, _ = actions.setpoint(demand_id)
        return "1" if dv and dv.on else "0"

    @router.get("/demands/{demand_id}/valid_for_s")
    def valid_for_s(demand_id: str):
        """Seconds the on/off value holds if flexd falls silent; 0 when off."""
        now = actions.clock()
        dv, _ = actions.setpoint(demand_id, now)
        if not (dv and dv.on and dv.valid_until):
            return "0"
        return str(int((dv.valid_until - now).total_seconds()))

    @router.post("/demands/{demand_id}/refresh")
    def refresh(demand_id: str, source: str = Query(...)):
        actions.refresh(demand_id, source)
        return "1"

    @router.post("/demands/{demand_id}/done")
    def done(demand_id: str, source: str = Query(...)):
        actions.withdraw(demand_id, source)
        return "1"

    # -- machines --------------------------------------------------------------------
    @router.post("/devices/{device}/announce", status_code=201)
    def announce(device: str, wishes: Annotated[Wishes, Query()]):
        _, new = actions.announce(device, **wishes.model_dump())
        return PlainTextResponse("1", 201 if new else 200)

    @router.post("/needs/{need}/loaded")
    def loaded(need: str, moved_over: bool = False):
        """A load that waited is in the machine, and I do what flexd says."""
        actions.loaded(need, source=BY_HAND, moved_over=moved_over)
        return "1"

    @router.post("/needs/{need}/first")
    def go_first(need: str):
        """A load that waits, by the id of its need: before the others."""
        actions.go_first(need)
        return "1"

    @router.post("/devices/{device}/set")
    def set_start(device: str, start: str, program: str | None = None):
        actions.set_start(device, start, program=program)
        return "1"

    @router.post("/devices/{device}/running")
    def running(
        device: str,
        source: str = Query(pattern=ID_PATTERN),
        program: str | None = None,
        name: str | None = Query(default=None, max_length=60),
        power_w: float | None = _number(gt=0, le=MAX_POWER_W),
        duration_min: float | None = _number(gt=0, le=MAX_DURATION_MIN),
    ):
        """`late` when it will not be ready in time. The last three: for a machine flexd does
        not know."""
        size = {"name": name, "power_w": power_w, "duration_min": duration_min}
        run = actions.running(device, source=source, program=program, **size)
        return "late" if run["misses_ready_by"] else "1"

    @router.post("/devices/{device}/power")
    def power(
        device: str,
        watts: float | None = _number(ge=0, le=MAX_POWER_W),
        kw: float | None = _number(ge=0, le=MAX_POWER_W / 1000),
    ):
        """What the machine draws now, as often as its meter says it."""
        if (watts is None) == (kw is None):
            raise HTTPException(status_code=400, detail="watts or kw required")
        actions.reading(device, 1000 * kw if watts is None else watts)
        return "1"

    @router.post("/devices/{device}/program")
    def choose(
        device: str, number: float | None = _number(ge=0), program: str | None = None
    ):
        """The program of the load that waits and of the next one, by its name or by its
        number; 0 is none and changes nothing."""
        if (number is None) == (not program) or number and number % 1:
            raise HTTPException(400, detail="a whole number or a program required")
        program = program or actions.catalog.program_of(device, int(number))
        if program:
            actions.choose(device, program, source=BY_HAND)
        return "1"

    @router.post("/devices/{device}/done")
    def device_done(device: str, if_running: bool = False):
        actions.done(device, if_running=if_running)
        return "1"

    @router.post("/devices/{device}/taken-out")
    def taken_out(device: str):
        actions.taken_out(device)
        return "1"

    @router.post("/devices/{device}/remind")
    def remind(device: str, in_min: float = REMIND_MIN):
        actions.remind(device, in_min=in_min)
        return "1"

    @router.post("/exceptions/{kind}")
    def exception(kind: str, until: str = ""):
        """Until HH:MM or a date; without one it is over."""
        actions.set_exception(kind, until=until or None)
        return "1"

    @router.post("/devices/{device}/cancel")
    def cancel(device: str):
        actions.cancel(device)
        return "1"

    @router.get("/devices/{device}/recommendation/{value}")
    async def recommend(
        device: str,
        value: str,
        program: str | None = None,
        ready_by: str | None = None,
        not_before: str | None = None,
    ):
        """One value of what flexd says about starting it now or later, announced or not."""
        wishes = {"program": program, "ready_by": ready_by, "not_before": not_before}
        said = await actions.recommend(device, **wishes)
        if value == "start_at_in_min":  # never sooner than it may start
            return "-1" if said["delay_min"] is None else str(said["delay_min"])
        return one_of(said, value)

    @router.get("/devices/{device}/values")
    def values(device: str):
        """All that is a number, one per line, for one request: "start_now=0". A machine flexd
        does not know has nothing to say, and that is no error."""
        need, number, is_full = {}, 0, False
        with actions.devices.held():  # all of it from one moment
            now = actions.clock()
            if actions.catalog.knows(device):
                need = actions.device_view.newest(device, now) or {}
                name = need["program"] if need.get("state") in LIVE else None
                number = actions.catalog.number_of(device, name)
                is_full = device in actions.devices.full(now)
        return _as_lines(loxone.values(need, number, is_full, now))

    @router.get("/house/values")
    async def house_values():
        """What the plan says for the house at this moment, one line for each value."""
        return _as_lines(loxone.house_lines(actions))

    @router.get("/devices/{device}/to_empty")
    def to_empty(device: str):
        return "1" if device in actions.devices.full(actions.clock()) else "0"

    @router.get("/devices/{device}/{value}")
    def value(device: str, value: str):
        """One value of the newest need."""
        return one_of(actions.newest_need(device) or {}, value)

    def one_of(need: dict, value: str) -> str:
        """`-` is "none", -1 "no minutes left"."""
        if value == "start_at_in_min":
            return str(loxone.start_in_min(need, actions.clock()))
        name = value.removesuffix("_in_min")
        if name in ("start_at", "ready_at", "latest_start"):
            at = need.get(name)
            if name == value:
                return at or "-"
            return str(minutes_left(at, actions.clock()))
        if value == "state":
            return need.get("state") or "none"
        if value == "start_now":
            return "1" if need.get("start_now_until") else "0"
        if value in ("program", "reason", "waits_for"):
            return need.get(value) or "-"
        raise HTTPException(404, detail="unknown value")

    return router
