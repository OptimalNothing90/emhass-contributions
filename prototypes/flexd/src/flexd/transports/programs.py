"""Ask, confirm and report over REST, plain text and MQTT (flexd.start_times).

One translation from the outside: every transport builds the same request and turns the
same exceptions into its own errors.
"""

from datetime import datetime

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from flexd.models import ID_PATTERN, utcnow
from flexd.programs import Program
from flexd.registry import OwnershipError, RegistryFull
from flexd.start_times import Conflict, NotFound, StartAdvisor

ACTIONS = ("ask", "confirm", "running", "finished", "cancel")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # a template of flexd.yaml, or any id when `program` describes the machine
    machine: str | None = Field(default=None, pattern=ID_PATTERN)
    program: Program | None = None


class AskBody(_Body):
    """Times are ISO 8601 with an offset, or HH:MM for the next occurrence."""

    ready_by: str | None = None
    not_before: str | None = None
    quiet: list[str] | None = None  # ["22:00-06:00"]


class ConfirmBody(AskBody):
    source: str = Field(pattern=ID_PATTERN)
    answer: str | None = None
    start: str = "best"  # a time, now, best or latest


class RunningBody(_Body):
    machine: str = Field(pattern=ID_PATTERN)
    source: str = Field(pattern=ID_PATTERN)
    started_at: AwareDatetime | None = None


def request_of(body: BaseModel) -> dict:
    request = {name: getattr(body, name) for name in type(body).model_fields}
    if isinstance(request.get("started_at"), datetime):
        request["started_at"] = request["started_at"].isoformat()
    return request


def http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFound):
        return HTTPException(404, detail=str(exc))
    if isinstance(exc, (OwnershipError, RegistryFull)):
        return HTTPException(409, detail=str(exc))
    return HTTPException(422, detail=str(exc))


REFUSED = (NotFound, OwnershipError, RegistryFull, ValueError)


async def perform(
    advisor: StartAdvisor, action: str, machine: str, source: str, data: dict
) -> dict:
    """One MQTT action. The topic names machine and source; the payload cannot."""
    data = {**data, "machine": machine}
    if action == "ask":
        return await advisor.ask(request_of(AskBody(**data)))
    if action == "confirm":
        body = ConfirmBody(**{**data, "source": source})
        return await advisor.confirm(request_of(body))
    if action == "running":
        return advisor.running(request_of(RunningBody(**{**data, "source": source})))
    advisor.remove(machine, source)
    return {"machine": machine, "state": action}


def create_programs_router(advisor: StartAdvisor) -> APIRouter:
    router = APIRouter()

    @router.post("/api/v1/suggestions")
    async def ask(body: AskBody):
        try:
            return await advisor.ask(request_of(body))
        except REFUSED as exc:
            raise http_error(exc)

    @router.post("/api/v1/runs", status_code=201)
    async def confirm(body: ConfirmBody):
        try:
            return await advisor.confirm(request_of(body))
        except Conflict as exc:
            return JSONResponse(
                {"detail": str(exc), "suggestion": exc.suggestion}, status_code=409
            )
        except REFUSED as exc:
            raise http_error(exc)

    @router.get("/api/v1/runs")
    def runs():
        return advisor.list_runs()

    @router.post("/api/v1/runs/running")
    def running(body: RunningBody):
        try:
            return advisor.running(request_of(body))
        except REFUSED as exc:
            raise http_error(exc)

    @router.delete("/api/v1/runs/{machine}", status_code=204)
    def remove(machine: str, source: str = Query(...)):
        """Cancelled or finished."""
        try:
            advisor.remove(machine, source)
        except REFUSED as exc:
            raise http_error(exc)

    text = APIRouter(
        prefix="/simple/programs/{machine}", default_response_class=PlainTextResponse
    )

    @text.post("/ask")
    async def simple_ask(
        machine: str,
        ready_by: str | None = None,
        not_before: str | None = None,
        quiet: str | None = None,
    ):
        """1 when there is a best start, 0 when not; `reason` says why."""
        request = {"machine": machine, "ready_by": ready_by, "not_before": not_before}
        request["quiet"] = quiet.split(",") if quiet else None
        try:
            answer = await advisor.ask(request)
        except REFUSED as exc:
            raise http_error(exc)
        return "1" if answer["best"] else "0"

    @text.get("/{what}")
    def simple_read(machine: str, what: str):
        """The last answer, one value per URL. Never an error for a known name: `-` is
        "no time", -1 "no minutes"."""
        answer = advisor.last_answer(machine) or {}
        best = answer.get("best") or {}
        times = {"best": best.get("start"), "latest_start": answer.get("latest_start")}
        if what in times:
            return times[what] or "-"
        if what.endswith("_in_min") and what.removesuffix("_in_min") in times:
            at = times[what.removesuffix("_in_min")]
            if at is None:
                return "-1"
            left = (datetime.fromisoformat(at) - utcnow()).total_seconds()
            return str(int(left // 60)) if left >= 0 else "-1"
        if what == "extra_cost":
            cost = best.get("extra_cost")
            return "-" if cost is None else f"{cost:.2f}"
        if what == "reason":
            return answer.get("reason") or ""
        if what == "state":
            runs = {r["machine"]: r["state"] for r in advisor.list_runs()}
            return runs.get(machine, "none")
        raise HTTPException(404, detail="unknown value")

    @text.post("/confirm", status_code=201)
    async def simple_confirm(machine: str, source: str, start: str = "best"):
        """1 when the run is in the plan. 409 when it no longer fits; the values above
        then show the new suggestion."""
        answer = advisor.last_answer(machine)
        if answer is None:
            raise HTTPException(409, detail="ask first")
        request = {"answer": answer["id"], "source": source, "start": start}
        try:
            await advisor.confirm(request)
        except Conflict as exc:
            raise HTTPException(409, detail=str(exc))
        except REFUSED as exc:
            raise http_error(exc)
        return "1"

    @text.post("/running")
    def simple_running(machine: str, source: str):
        try:
            run = advisor.running({"machine": machine, "source": source})
        except REFUSED as exc:
            raise http_error(exc)
        return "late" if run["misses_ready_by"] else "1"

    def simple_remove(machine: str, source: str):
        try:
            advisor.remove(machine, source)
        except REFUSED as exc:
            raise http_error(exc)
        return "1"

    text.post("/finished")(simple_remove)
    text.post("/cancel")(simple_remove)
    router.include_router(text)
    return router


def error_of(exc: Exception) -> dict:
    """The same refusals for MQTT, which has no status codes."""
    if isinstance(exc, Conflict):
        return {"error": str(exc), "suggestion": exc.suggestion}
    if isinstance(exc, ValidationError):
        return {"error": "; ".join(e["msg"] for e in exc.errors())}
    return {"error": str(exc)}
