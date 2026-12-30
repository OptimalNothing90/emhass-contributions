"""EMHASS's own addresses, under /emhass: the house's automation asks here instead of there
(docs/one-address.md). Everything goes on as it came. Only when it asks for a plan does flexd
put the needs of the house behind its loads. Whoever flexd.access knows goes on with flexd's
token of EMHASS; without a token of its own flexd knows nobody, and EMHASS sees the caller's.

Whatever goes wrong with that, the house gets the plan it would have got without flexd.
"""

import json
import re

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from flexd.access import DOOR
from flexd.config import FlexdConfig
from flexd.emhass_driver import ACTION, EmhassDriver
from flexd.scheduler import Scheduler

# what an automation needs; the pages of EMHASS and its settings stay at EMHASS
PASSED_ON = re.compile(r"action/[a-z0-9-]+|api/v1/[a-z0-9/-]+|get-config|healthz")
JSON = re.compile(r"\s*application/(.+\+)?json\s*(;|$)", re.I)
KEPT = ("authorization", "content-type", "accept")


def leads_by(cfg: FlexdConfig) -> str | None:
    """The setting with which somebody has decided that flexd does the asking."""
    named = "runtime_params_provider", "fixed_loads", "extra_runtime_params"
    return next((name for name in named if getattr(cfg, name)), None)


def create_door(
    scheduler: Scheduler, driver: EmhassDriver, leads: str | None
) -> APIRouter:
    router = APIRouter(prefix=DOOR, include_in_schema=False)

    @router.api_route("/{path:path}", methods=["GET", "POST"])
    async def door(path: str, request: Request) -> Response:
        first_step = scheduler.first_step()  # where the lists of this request begin
        if not PASSED_ON.fullmatch(path):
            return PlainTextResponse("flexd does not pass this on; ask EMHASS\n", 404)
        headers = {k: v for k, v in request.headers.items() if k in KEPT}
        body = await request.body()
        if known := "flexd.known" in request.scope:
            headers.pop("authorization", None)
            headers |= driver.signed_in

        async def direct() -> httpx.Response:
            query = request.url.query
            answer = await driver.pass_on(
                request.method, path, query=query, headers=headers, body=body
            )
            if known and answer.status_code == 401:  # not the caller's token
                text = "EMHASS refuses flexd's token (FLEXD_EMHASS_TOKEN)\n"
                return httpx.Response(502, text=text)
            return answer

        try:
            if request.method != "POST" or path != f"action/{ACTION}":
                return _as_it_is(await direct())
            if leads:
                text = f"flexd asks EMHASS by itself here ({leads} is set)\n"
                return PlainTextResponse(text, 409)
            is_json = JSON.match(headers.get("content-type", ""))
            # may this one ask? EMHASS says so
            allowed = await driver.pass_on(
                "GET", "api/v1/last-run", query="", headers=headers, body=b""
            )
            if allowed.status_code != 200 or body.strip() and not is_json:
                return _as_it_is(await direct())  # and EMHASS says what is wrong
            asked, saved = _request(body), await driver.config()
            return _as_it_is(await scheduler.run_for(asked, saved, first_step, direct))
        except httpx.HTTPError as exc:
            text = f"flexd cannot reach EMHASS ({type(exc).__name__})\n"
            return PlainTextResponse(text, 502)

    return router


def _request(body: bytes) -> dict | None:
    """None when it is no JSON object. EMHASS may plan all the same, by its settings."""
    try:
        asked = json.loads(body.strip() or b"{}") or {}
    except (ValueError, RecursionError):
        return None
    return asked if isinstance(asked, dict) else None


def _as_it_is(answer: httpx.Response) -> Response:
    kept = {
        name: answer.headers[name]
        for name in ("www-authenticate", "retry-after", "cache-control")
        if name in answer.headers
    }
    kind = answer.headers.get("content-type")
    return Response(answer.content, answer.status_code, kept, media_type=kind)
