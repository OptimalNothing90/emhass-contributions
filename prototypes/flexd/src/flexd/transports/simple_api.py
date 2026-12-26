"""One plain value per URL, for clients like Loxone that cannot read JSON."""

from datetime import datetime

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse

from flexd.actions import Actions
from flexd.cars import BY_HAND
from flexd.household import REMIND_MIN
from flexd.models import ID_PATTERN, MAX_ENERGY_WH, MAX_POWER_W, MAX_TTL_S
from flexd.needs import JUST_NOW, MAX_DURATION_MIN

MAX_HOURS = MAX_TTL_S / 3600


def _number(default=None, **bounds):
    """A bounded, finite query number: "Infinity" and 1e308 pass as floats and break
    the arithmetic with times."""
    return Query(default=default, allow_inf_nan=False, **bounds)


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

    @router.post("/templates/{template_id}/start", status_code=201)
    def template_start(template_id: str, source: str = Query(...)):
        actions.start_template(template_id, source)
        return "1"

    # -- machines --------------------------------------------------------------------
    @router.post("/devices/{device}/announce", status_code=201)
    def announce(
        device: str,
        source: str = Query(pattern=ID_PATTERN),
        program: str | None = None,
        ready_by: str | None = None,
        not_before: str | None = None,
        after: str | None = None,
        transfer_min: float | None = None,
        load: str | None = None,
        another: bool = False,
        then: str | None = None,
        take: bool = False,
    ):
        _, new = actions.announce(
            device,
            source=source,
            program=program,
            ready_by=ready_by,
            not_before=not_before,
            after=after,
            transfer_min=transfer_min,
            load=load,
            another=another,
            then=then,
            take=take,
        )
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
    def power(device: str, watts: float = _number(ge=0, le=MAX_POWER_W)):
        """What the machine draws now, as often as its meter says it."""
        actions.reading(device, watts)
        return "1"

    @router.post("/devices/{device}/done")
    def device_done(device: str):
        actions.done(device)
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

    @router.get("/devices/{device}/to_empty")
    def to_empty(device: str):
        return "1" if device in actions.devices.full(actions.clock()) else "0"

    @router.get("/devices/{device}/{value}")
    def value(device: str, value: str):
        """One value of the newest need."""
        return one_of(actions.newest_need(device) or {}, value)

    def one_of(need: dict, value: str) -> str:
        """`-` is "none", -1 "no minutes left"."""
        name = value.removesuffix("_in_min")
        if name in ("start_at", "ready_at", "latest_start"):
            at = need.get(name)
            if name == value:
                return at or "-"
            if at is None:
                return "-1"
            left = (datetime.fromisoformat(at) - actions.clock()).total_seconds()
            # the minute that has just begun is 0, "now", and not passed
            return (
                str(max(0, int(left // 60)))
                if left > -JUST_NOW.total_seconds()
                else "-1"
            )
        if value == "state":
            return need.get("state") or "none"
        if value == "start_now":
            return "1" if need.get("start_now_until") else "0"
        if value in ("program", "reason", "waits_for"):
            return need.get(value) or "-"
        raise HTTPException(404, detail="unknown value")

    return router
