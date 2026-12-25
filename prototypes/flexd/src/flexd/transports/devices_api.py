"""Devices and needs over REST and plain text (flexd.devices). No business logic here."""

from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from flexd.devices import DeviceManager, UnknownNeed, WrongState
from flexd.models import ID_PATTERN, utcnow
from flexd.registry import RegistryFull

REFUSED = (UnknownNeed, WrongState, RegistryFull, ValueError)
SOURCE = Field(pattern=ID_PATTERN)


class Announce(BaseModel):
    """Times are ISO 8601 with an offset, or HH:MM for the next occurrence."""

    model_config = ConfigDict(extra="forbid")

    source: str = SOURCE
    program: str | None = None  # the device's default when left out
    ready_by: str | None = None  # the device's rule when left out
    not_before: str | None = None


class SetStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str  # a time, or "now"


class Running(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = SOURCE
    started_at: str | None = None  # ISO 8601 with an offset; now when left out
    program: str | None = None  # only for a run nobody announced


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, UnknownNeed):
        return HTTPException(404, detail=str(exc))
    if isinstance(exc, (WrongState, RegistryFull)):
        return HTTPException(409, detail=str(exc))
    return HTTPException(422, detail=str(exc))


def create_devices_router(devices: DeviceManager) -> APIRouter:
    router = APIRouter()

    def answer(action, *args, **kw):
        now = utcnow()
        try:
            return devices.describe(action(*args, now=now, **kw), now)
        except REFUSED as exc:
            raise _http(exc)

    @router.get("/api/v1/devices")
    def list_devices():
        return devices.devices(now=utcnow())

    @router.get("/api/v1/needs")
    def list_needs(ended: bool = False):
        """Everything the house needs, energy and programs. `ended` adds the runs of the
        last days."""
        return devices.needs(now=utcnow(), ended=ended)

    @router.post("/api/v1/devices/{device}/announce", status_code=201)
    def announce(device: str, body: Announce, response: Response):
        """201 for a new need, 200 when the device already has one: that one is returned
        unchanged."""
        now = utcnow()
        try:
            need, new = devices.announce(device, now=now, **body.model_dump())
        except REFUSED as exc:
            raise _http(exc)
        if not new:
            response.status_code = 200
        return devices.describe(need, now)

    # `need` below is the id of a need, or of a device for its newest one

    @router.post("/api/v1/needs/{need}/set")
    def set_start(need: str, body: SetStart):
        return answer(devices.set, need, start=body.start)

    @router.post("/api/v1/needs/{need}/running")
    def running(need: str, body: Running):
        return answer(devices.running, need, **body.model_dump())

    @router.post("/api/v1/needs/{need}/done")
    def done(need: str):
        return answer(devices.done, need)

    @router.post("/api/v1/needs/{need}/cancel")
    def cancel(need: str):
        return answer(devices.cancel, need)

    text = APIRouter(
        prefix="/simple/devices/{device}", default_response_class=PlainTextResponse
    )

    @text.post("/announce", status_code=201)
    def simple_announce(
        device: str,
        response: Response,
        source: str = Query(pattern=ID_PATTERN),
        program: str | None = None,
        ready_by: str | None = None,
        not_before: str | None = None,
    ):
        body = Announce(
            source=source, program=program, ready_by=ready_by, not_before=not_before
        )
        announce(device, body, response)
        return "1"

    @text.post("/set")
    def simple_set(device: str, start: str):
        answer(devices.set, device, start=start)
        return "1"

    @text.post("/running")
    def simple_running(device: str, source: str = Query(pattern=ID_PATTERN)):
        """`late` when it will not be ready in time."""
        run = answer(devices.running, device, source=source)
        return "late" if run["misses_ready_by"] else "1"

    @text.post("/done")
    def simple_done(device: str):
        answer(devices.done, device)
        return "1"

    @text.post("/cancel")
    def simple_cancel(device: str):
        answer(devices.cancel, device)
        return "1"

    @text.get("/{value}")
    def simple_value(device: str, value: str):
        """One value of the newest need. `-` is "none", -1 "no minutes left"."""
        now = utcnow()
        try:
            need = devices.newest(device, now) or {}
        except REFUSED as exc:
            raise _http(exc)
        name = value.removesuffix("_in_min")
        if name in ("start_at", "ready_at", "latest_start"):
            at = need.get(name)
            if name == value:
                return at or "-"
            if at is None:
                return "-1"
            left = (datetime.fromisoformat(at) - now).total_seconds()
            return str(int(left // 60)) if left >= 0 else "-1"
        if value == "state":
            return need.get("state") or "none"
        if value == "reason":
            return need.get("reason") or "-"
        raise HTTPException(404, detail="unknown value")

    router.include_router(text)
    return router
