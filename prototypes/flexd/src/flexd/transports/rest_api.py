"""JSON over HTTP. Routes only: what they do is in flexd.actions."""

import re
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException, Path, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from flexd import __version__, journal
from flexd.access import DOOR
from flexd.actions import Actions
from flexd.devices import Which
from flexd.errors import Invalid, Refused
from flexd.household import REMIND_MIN
from flexd.links import View
from flexd.models import ID_PATTERN, MAX_POWER_W, Demand
from flexd.needs import MAX_DURATION_MIN
from flexd.runtime_params import MAX_DOC_BYTES
from flexd.transports import loxone
from flexd.transports.simple_api import create_simple_router

SOURCE = Field(pattern=ID_PATTERN)
DelayStep = Annotated[int, Field(ge=1, le=24 * 60)]
MAX_BODY_BYTES = 64 * 1024  # a demand is a few hundred bytes; anything bigger is abuse


class BodyLimitMiddleware:
    """Refuse bodies that are too long before a handler reads them. By the header alone:
    a chunked body has no length and is refused too; no client of flexd sends one."""

    def __init__(self, app):
        self._app = app

    async def __call__(self, scope, receive, send):
        refusal = None
        if scope["type"] == "http" and scope.get("method") in ("POST", "PUT", "PATCH"):
            headers = {k.lower(): v for k, v in scope.get("headers", [])}
            length = headers.get(b"content-length")
            if length is None:
                if b"chunked" in headers.get(b"transfer-encoding", b"").lower():
                    refusal = 411, "Content-Length required"
            else:
                # what EMHASS is asked has a value for every step in every list
                goes_on = scope["path"].startswith(f"{DOOR}/")
                most = MAX_DOC_BYTES if goes_on else MAX_BODY_BYTES
                if not length.isdigit() or int(length) > most:
                    refusal = 413, f"request body exceeds {most} bytes"
        if refusal is None:
            await self._app(scope, receive, send)
            return
        status, detail = refusal
        await JSONResponse({"detail": detail}, status)(scope, receive, send)


class PressMiddleware:
    """`Flexd-Press: <name>` at a change: `undo` below takes it back by that name."""

    def __init__(self, app):
        self._app = app

    async def __call__(self, scope, receive, send):
        headers = dict(scope.get("headers", [])) if scope["type"] == "http" else {}
        name = headers.get(b"flexd-press", b"").decode("latin-1") or None
        if name and not re.fullmatch(ID_PATTERN, name):
            refusal = JSONResponse({"detail": f"Flexd-Press is {ID_PATTERN}"}, 422)
            return await refusal(scope, receive, send)
        with journal.pressing(name):
            await self._app(scope, receive, send)


def _lean_errors(errors: list[dict]) -> list[dict]:
    """Without `input` and `ctx`: they repeat what was sent, which may hold a secret or
    a number JSON cannot write."""
    return [
        {
            "loc": list(err.get("loc", ())),
            "msg": str(err.get("msg", "")),
            "type": str(err.get("type", "")),
        }
        for err in errors
    ]


class Announce(BaseModel):
    """Times are ISO 8601 with an offset, or HH:MM for the next occurrence."""

    model_config = ConfigDict(extra="forbid")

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


class AnnounceAndWait(Announce):
    wait_s: float = Field(default=0, ge=0, le=300)  # for the start time


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    program: str  # or "any"
    source: str = Field(default="household", pattern=ID_PATTERN)


class SetStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str | None = None  # a time, "suggested" or "now"
    in_min: float | None = Field(default=None, ge=0, le=7 * 24 * 60)  # a delay instead
    program: str | None = None  # when it is another one than suggested

    @model_validator(mode="after")
    def _one(self):
        if (self.start is None) == (self.in_min is None):
            raise ValueError("give start or in_min")
        return self


class Running(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = SOURCE
    started_at: str | None = None  # ISO 8601 with an offset; now when left out
    program: str | None = None  # when it is another one than suggested or announced
    # "this" load and no other, 409 when it is over; or a "new" one that flexd does not know
    which: Which | None = None


class RunningHere(Running):
    """Also for a machine nobody has described: its power and how long it runs."""

    name: str | None = Field(default=None, max_length=60)
    power_w: float | None = Field(default=None, gt=0, le=MAX_POWER_W)
    duration_min: float | None = Field(default=None, gt=0, le=MAX_DURATION_MIN)


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    do: str  # one of the message's `answers`


class Loaded(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(default="household", pattern=ID_PATTERN)
    moved_over: bool = False  # what was in there goes on in the next machine now


class Remind(BaseModel):
    model_config = ConfigDict(extra="forbid")

    in_min: float = REMIND_MIN


class Until(BaseModel):
    """Times as in Announce."""

    model_config = ConfigDict(extra="forbid")

    until: str
    since: str | None = None  # now when left out


class Power(BaseModel):
    model_config = ConfigDict(extra="forbid")

    watts: float = Field(ge=0, le=MAX_POWER_W, allow_inf_nan=False)
    at: str | None = None  # ISO 8601 with an offset; now when left out


class Car(BaseModel):
    """`energy_wh` from the socket, still missing in the car. Times as in Announce."""

    model_config = ConfigDict(extra="forbid")

    energy_wh: float
    max_w: float
    min_w: float = 0
    ready_by: str
    not_before: str | None = None
    name: str | None = None
    reserve_wh: float | None = None  # so much of it is charged at once


class NewLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    view: View
    name: str = Field(default="", max_length=60)  # "tablet in the kitchen"


class LearnedName(BaseModel):
    model_config = ConfigDict(extra="forbid")

    program: str = Field(pattern=ID_PATTERN)


def create_app(actions: Actions, *, routes=(), lifespan=None) -> FastAPI:
    """`routes` and `lifespan` of what shares the app (MCP)."""
    app = FastAPI(
        title="flexd", version=__version__, routes=[*routes], lifespan=lifespan
    )
    app.add_middleware(PressMiddleware)
    app.add_middleware(BodyLimitMiddleware)

    @app.exception_handler(RequestValidationError)
    async def _validation_422(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422, content={"detail": _lean_errors(exc.errors())}
        )

    @app.exception_handler(Refused)
    async def _refused(request: Request, exc: Refused):
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)})

    # -- energy ----------------------------------------------------------------------
    @app.post("/api/v1/demands", status_code=201)
    def register(demand: Demand):
        return actions.register(demand)

    @app.get("/api/v1/demands")
    def list_demands():
        return actions.list_demands()

    @app.put("/api/v1/demands/{demand_id}")
    def update(demand_id: str, demand: Demand):
        """Replaces the demand, `expires_at` included. For a standing demand, sent with
        source "config": what it still needs today."""
        if demand.id != demand_id:
            raise HTTPException(status_code=400, detail="id mismatch")
        hours = actions.correct(
            demand_id,
            demand.source,
            remaining_wh=demand.energy_target_wh,
            power_w=demand.nominal_power_w,
        )
        if hours is None:
            return actions.register(demand)
        return {"corrected": True, "applies": "next cycle", "remaining_hours": hours}

    @app.post("/api/v1/demands/{demand_id}/refresh")
    def refresh(demand_id: str, source: str = Query(...)):
        """Keeps the demand for another `ttl_s`; nothing else changes."""
        return actions.refresh(demand_id, source)

    @app.delete("/api/v1/demands/{demand_id}", status_code=204)
    def withdraw(demand_id: str, source: str = Query(...)):
        actions.withdraw(demand_id, source)
        return Response(status_code=204)

    @app.post("/api/v1/templates/{template_id}/start", status_code=201)
    def template_start(template_id: str, body: dict):
        if not body.get("source"):
            raise HTTPException(status_code=422, detail="source required")
        return actions.start_template(template_id, body["source"])

    # -- machines --------------------------------------------------------------------
    @app.get("/api/v1/devices")
    def list_devices():
        return actions.list_devices()

    @app.get("/api/v1/device-types")
    def device_types():
        return actions.device_types()

    @app.put("/api/v1/devices/{device}")
    def save_device(
        device: str,
        definition: dict,
        response: Response,
        if_none_match: Literal["*"] | None = Header(default=None),
        if_match: str | None = Header(default=None),
    ):
        """The whole definition, as in flexd.yaml: 201 for a new device, 200 otherwise.
        409 for one that flexd.yaml describes, and with `If-None-Match: *` for any that
        exists. 412 with `If-Match: <version>` when it was changed since it had that."""
        saved, new = actions.save_device(
            device,
            definition,
            only_new=if_none_match is not None,
            version=None if if_match is None else if_match.strip('"'),
        )
        response.status_code = 201 if new else 200
        return saved

    @app.delete("/api/v1/devices/{device}", status_code=204)
    def remove_device(device: str):
        actions.remove_device(device)
        return Response(status_code=204)

    @app.put("/api/v1/devices/{device}/program")
    def choose(device: str, body: Choice):
        """The program of the load that waits, and of those that are announced without one."""
        return actions.choose(device, body.program, source=body.source)

    @app.get("/api/v1/devices/{device}/recommendation")
    async def recommend(
        device: str,
        program: str | None = None,
        ready_by: str | None = None,
        not_before: str | None = None,
        delay_step_min: DelayStep = 1,
    ):
        """When to start it: for a load that is announced what holds for that one, else what
        flexd would say if it were announced now. Registers nothing."""
        return await actions.recommend(
            device,
            program=program,
            ready_by=ready_by,
            not_before=not_before,
            delay_step_min=delay_step_min,
        )

    @app.post("/api/v1/devices/{device}/running")
    def device_running(device: str, body: RunningHere):
        """It runs, also without an announcement, and also a machine flexd does not know."""
        return actions.running(device, **body.model_dump())

    @app.get("/api/v1/devices/{device}/loxone/{kind}.xml")
    def loxone_file(
        device: str,
        kind: Literal["read", "press"],
        request: Request,
        address: str | None = None,
        with_token: bool = False,
    ):
        """A template for Loxone Config: `read` for its values, `press` for its buttons.
        `address`: that of flexd as the Miniserver reaches it, this one when left out.
        `with_token`: the token this request came with goes into the file."""
        token = request.scope.get("flexd.token") if with_token else None
        if with_token and not token:
            raise Invalid(
                "with_token takes the token this request came with; it has none"
            )
        where = address or str(request.base_url)
        text = loxone.template(actions, device, kind, where, token)
        name = f"{'VI' if kind == 'read' else 'VO'}_flexd_{device}.xml"
        kept = {"Content-Disposition": f'attachment; filename="{name}"'}
        return Response(text, media_type="application/xml", headers=kept)

    @app.get("/api/v1/devices/{device}/explain")
    def explain(device: str):
        """The newest need of the device, what its run costs at other times, and why."""
        return actions.explain(device)

    @app.get("/api/v1/devices/{device}/choices")
    async def choices(device: str):
        """Up to three other starts for a machine that waits, now, and the best one of each
        other program that will do, each with what it costs more than the suggested one.
        Takes some seconds: EMHASS plans each."""
        return await actions.choices(device)

    @app.post("/api/v1/what-if")
    async def what_if(demand: Demand):
        """The body of a registration, tried out: the slots it would get, the extra cost,
        and what would move. Changes nothing."""
        return await actions.what_if(demand)

    @app.post("/api/v1/devices/{device}/power", status_code=204)
    def power(device: str, body: Power):
        """A reading of the machine's meter, whenever there is one. flexd knows from it when
        the machine runs, and learns its programs."""
        actions.reading(device, body.watts, body.at)

    @app.put("/api/v1/devices/{device}/learned/{learned}")
    def name_learned(device: str, learned: str, body: LearnedName):
        """These runs were this program; the same name as in the path when they were none of
        those that are described."""
        return actions.name_learned(device, learned, body.program)

    @app.delete("/api/v1/devices/{device}/learned/{learned}", status_code=204)
    def forget_learned(device: str, learned: str):
        actions.forget_learned(device, learned)
        return Response(status_code=204)

    @app.get("/api/v1/needs")
    def list_needs(ended: bool = False):
        """Everything the house needs, energy and programs. `ended` adds the runs of the
        last days."""
        return actions.list_needs(ended)

    @app.post("/api/v1/devices/{device}/announce", status_code=201)
    async def announce(device: str, body: AnnounceAndWait, response: Response):
        """201 for a new need, 200 when the device already has one. `announced` says whether
        that was `changed` to what this body says, or is `unchanged`; `changed-since` when
        somebody else has announced it differently while this one waited. With `wait_s` the answer comes when it has a start or a reason, at
        the latest after so many seconds."""
        wishes = body.model_dump(exclude={"wait_s"})
        # it writes to the disk; nobody else has to wait for that
        need, new = await run_in_threadpool(actions.announce, device, **wishes)
        if body.wait_s:
            await actions.wait_for_times(body.wait_s, need=need["id"])
            later = actions.need(need["id"])
            since = {"announced": actions.announced_since(need, later)}
            need = later | since | ({"then": need["then"]} if "then" in need else {})
        if not new:
            response.status_code = 200
        return need

    # `need` below is the id of a need, or of a device for its newest one

    @app.get("/api/v1/needs/{need}")
    def one_need(need: str, delay_step_min: DelayStep | None = None):
        """404 when a device has announced nothing yet. `delay_step_min`: the steps in
        which the machine's own delay is set; `delay_min` is then the delay to set."""
        return actions.need(need, delay_step_min=delay_step_min)

    @app.post("/api/v1/devices/{need}/set")
    @app.post("/api/v1/needs/{need}/set")
    def set_start(need: str, body: SetStart):
        return actions.set_start(need, **body.model_dump())

    @app.post("/api/v1/needs/{need}/running")
    def running(need: str, body: Running):
        return actions.running(need, **body.model_dump())

    @app.post("/api/v1/needs/{need}/first")
    def go_first(need: str):
        """Urgent: before the others that wait for the machine, and as soon as it can."""
        return actions.go_first(need)

    @app.post("/api/v1/needs/{need}/loaded")
    def loaded(need: str, body: Loaded):
        """A load that waited is in the machine, and I do what flexd says."""
        return actions.loaded(need, **body.model_dump())

    @app.post("/api/v1/needs/{need}/taken-out")
    def taken_out(need: str):
        """The machine is empty again; its run was done."""
        return actions.taken_out(need)

    @app.post("/api/v1/needs/{need}/remind")
    def remind(need: str, body: Remind):
        """Tell the household later that the machine is full."""
        return actions.remind(need, in_min=body.in_min)

    @app.post("/api/v1/undo/{press}", status_code=204)
    def undo(press: str = Path(pattern=ID_PATTERN)):
        """Takes back the change that was sent with the header `Flexd-Press: {press}`, for a
        minute. 409 when somebody has changed the same since, or it is too late."""
        actions.undo(press)
        return Response(status_code=204)

    @app.get("/api/v1/messages")
    def messages():
        """What somebody has to know now, `to` the household or the keeper of flexd, with
        the `answers` it can have. Send each `id` once, and take it back when it is gone."""
        return actions.messages()

    @app.get("/api/v1/messages/news")
    def news(client: str = Query(pattern=ID_PATTERN), starts: bool = False):
        """For a client that hands them on: `new` since it asked last, `changed`, `gone`.
        `starts`: also when the best start of a machine has come."""
        return actions.news(client, actions.messages(starts=starts))

    @app.post("/api/v1/messages/{message}/answer")
    def answer(message: str, body: Answer):
        """The first one counts for everybody; 409 when it is settled already."""
        return actions.answer(message, body.do)

    @app.get("/api/v1/exceptions")
    def exceptions():
        return actions.exceptions()

    @app.put("/api/v1/exceptions/{kind}")
    def set_exception(kind: str, body: Until):
        """`quiet`, `away` or `holidays`, until a time. It ends by itself."""
        return actions.set_exception(kind, until=body.until, since=body.since)

    @app.delete("/api/v1/exceptions/{kind}", status_code=204)
    def end_exception(kind: str):
        actions.set_exception(kind)
        return Response(status_code=204)

    @app.post("/api/v1/devices/{need}/done")
    @app.post("/api/v1/needs/{need}/done")
    def done(need: str):
        return actions.done(need)

    @app.post("/api/v1/devices/{need}/cancel")
    @app.post("/api/v1/needs/{need}/cancel")
    def cancel(need: str):
        return actions.cancel(need)

    # -- the plan --------------------------------------------------------------------
    @app.get("/api/v1/plan")
    def plan():
        return actions.plan()

    @app.put("/api/v1/cars/{car}")
    def plan_car(
        car: str,
        body: Car,
        if_none_match: Literal["*"] | None = Header(default=None),
        if_match: Literal["*"] | None = Header(default=None),
    ):
        """A car that evcc does not manage: a demand of source `household`, withdrawn with
        `DELETE /api/v1/demands/{car}?source=household`. All cars are in `status`. 409
        with `If-None-Match: *` for one that is there already, and with `If-Match: *` for
        one that is not there any more."""
        known = True if if_match else False if if_none_match else None
        return actions.plan_car(car, known=known, **body.model_dump())

    @app.get("/api/v1/plan/demands/{demand_id}")
    def plan_demand(demand_id: str):
        """`pending`: registered and not solved for yet. `valid_until`: the value holds
        until then if flexd falls silent."""
        return actions.demand_plan(demand_id)

    @app.post("/api/v1/cycle")
    async def trigger_cycle():
        return {"result": await actions.solve()}

    @app.delete("/api/v1/caller", status_code=204)
    async def lead_again():
        """flexd has planned for the house's own automation; from now on it asks EMHASS by
        itself again, until the automation asks through flexd once more."""
        actions.lead_again()
        return Response(status_code=204)

    @app.get("/api/v1/settings")
    def settings():
        """What flexd uses and whether it comes from its default, the file, the
        environment or EMHASS. Secrets only say whether they are set."""
        return actions.settings

    @app.get("/api/v1/status")
    async def status():
        """Is flexd working: EMHASS, the last cycle, the plan's age, and what to do when
        something is wrong. `problem` is null when nothing is. `house` is the plan for this
        moment (W; `battery_w` and `grid_w` are positive when they give), `cars` has every
        car with its goal, charge and plan."""
        return await actions.overview()

    @app.get("/api/v1/timeline")
    def timeline():
        """The next 24 hours as planned: when each machine, demand and fixed load runs,
        `flows` of sun, house, battery and grid in W (battery and grid are positive when
        they give), the battery's charge, and the price."""
        return actions.timeline()

    # -- who may see and do what (flexd.access) ----------------------------------------
    @app.get("/api/v1/access")
    def access(request: Request):
        """The view this client has: `wall`, `family` or `house`, which is everything."""
        view = request.scope.get("flexd.view", "house")
        return {"now": actions.devices.iso(actions.clock()), "view": view}

    @app.get("/api/v1/wall")
    def wall():
        """For a display that everybody can see: `tasks` for somebody to do now, and what is
        `running`. Nothing about later, and nothing while everybody is away."""
        return actions.at_a_glance()

    @app.get("/api/v1/links")
    def links():
        return actions.links.all()

    @app.post("/api/v1/links", status_code=201)
    def make_link(body: NewLink):
        """The `key` is said this once: `http://<flexd>/#key=<key>` opens the view, and
        `Authorization: Bearer <key>` has its rights."""
        return actions.make_link(body.view, body.name)

    @app.delete("/api/v1/links/{link}", status_code=204)
    def revoke_link(link: str):
        actions.links.revoke(link)
        return Response(status_code=204)

    @app.post("/api/v1/check-token", status_code=204)
    def check_token():
        """Changes nothing. 401 when the token is wrong (flexd.access)."""

    @app.get("/healthz")
    async def healthz():
        return await actions.health()

    app.include_router(create_simple_router(actions))
    return app
