"""EMHASS client. POST optim (awaited, single writer upstream), then read the plan.

EMHASS answers the POST without the plan and keeps the last good plan when a solve
fails, so the plan has to be tied to the request. flexd reads /api/v1/last-run before
and after the POST. The plan counts only when that record is a new one, a successful
naive-mpc-optim, and the plan carries its timestamp (EMHASS stamps both with one). The
whole record is compared, not its timestamp: that has whole seconds, and two solves can
share one, while the measured durations differ. Two callers that solve in turn can still
swap plans between the POST and the reads: one caller per EMHASS instance (docs/emhass.md).
"""

import asyncio
import logging
from datetime import datetime

import httpx

from flexd.models import parse_generated_at

log = logging.getLogger(__name__)

OPTIM_TIMEOUT_S = 300.0
ACTION = "naive-mpc-optim"
MAX_RETRY_AFTER_S = 5.0
MAX_REASON_CHARS = 500
# Upstream's version policy (docs/plan_output_schema.md): a minor version only adds
# columns, a major one removes, renames or redefines them. Consumers pin to the major.
SUPPORTED_SCHEMA_MAJOR = "1"
NEXT_SECOND_S = 1.1  # EMHASS stamps runs and plans with whole seconds
# EMHASS answers 503 with this text when its own token is missing, too short or a
# published placeholder (upstream api_auth._unavailable). Any other 503 is an outage.
AUTH_NOT_CONFIGURED = "API authentication is not configured"


# EMHASS calls all of these "ok" (upstream last_run.OK_OPTIM_STATUSES)
SOUND = {"Optimal", "Optimal (Incumbent)"}  # the second: best one when time was up
DEGRADED = {"Optimal (Relaxed)", "Optimal_Inaccurate"}  # on/off rules may be broken


class PlanRejected(Exception):
    """Plan response failed a contract guard; do not adopt."""


class NoSolution(PlanRejected):
    """The dry run was solved and there is no plan for it. A timeout is not this: no
    result is no proof that nothing fits."""


class TokenProblem(PlanRejected):
    """EMHASS's API token check turned the request away, whatever the payload."""


def solver_status(records: list[dict]) -> str:
    """The one `optim_status` all records carry; "" when they carry none or several."""
    found = {rec.get("optim_status") for rec in records}
    return found.pop() or "" if len(found) == 1 else ""


def _json(resp: httpx.Response) -> object:
    try:
        return resp.json()
    except ValueError:
        return None


def _instant(value: object) -> datetime | None:
    try:
        return parse_generated_at(str(value))
    except ValueError:
        return None


async def _post(client: httpx.AsyncClient, url: str, body: dict) -> httpx.Response:
    """Once more after a while when EMHASS is busy with another run."""
    resp = await client.post(url, json=body)
    if resp.status_code != 429:
        return resp
    try:
        pause = float(resp.headers.get("Retry-After", 1))
    except ValueError:
        pause = 1.0
    await asyncio.sleep(min(max(pause, 0.0), MAX_RETRY_AFTER_S))
    return await client.post(url, json=body)


class EmhassDriver:
    def __init__(self, base_url: str, *, token: str | None = None):
        # /healthz is public. Remember refusals on authenticated calls even before
        # the first demand, without polling a protected endpoint from every page.
        self.token_problem: str | None = None
        self._base = base_url.rstrip("/")
        self._has_token = token is not None
        self._headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        self.last_answer: httpx.Response | None = None  # to the last run_cycle()

    async def pass_on(
        self, method: str, path: str, *, query: str, headers: dict, body: bytes
    ) -> httpx.Response:
        """Somebody else's request, with their token and not flexd's."""
        timeout = httpx.Timeout(OPTIM_TIMEOUT_S, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            url = httpx.URL(f"{self._base}/{path}", query=query.encode() or None)
            return await client.request(method, url, headers=headers, content=body)

    def _check_token_accepted(self, resp: httpx.Response) -> None:
        """Raise TokenProblem when the answer comes from EMHASS's token check."""
        if resp.status_code == 401:
            detail = (
                "the token flexd sent was refused; FLEXD_EMHASS_TOKEN (emhass_token) "
                "must equal EMHASS_API_TOKEN on EMHASS"
                if self._has_token
                else "EMHASS requires a token and flexd has none; set "
                "FLEXD_EMHASS_TOKEN (emhass_token)"
            )
        elif resp.status_code == 503 and AUTH_NOT_CONFIGURED in resp.text:
            detail = (
                "EMHASS cannot use its own token (missing, shorter than 16 characters "
                "or a published placeholder); see the EMHASS log"
            )
        else:
            if resp.is_success:
                self.token_problem = None
            return
        self.token_problem = (
            f"EMHASS API token problem (HTTP {resp.status_code}): {detail}"
        )
        raise TokenProblem(self.token_problem)

    async def _get(self, client: httpx.AsyncClient, what: str) -> dict:
        resp = await client.get(f"{self._base}/api/v1/{what}", timeout=10.0)
        self._check_token_accepted(resp)
        resp.raise_for_status()
        body = _json(resp)
        if not isinstance(body, dict):
            raise PlanRejected(f"EMHASS answered /api/v1/{what} without a JSON object")
        return body

    def _check_belongs(self, run: dict, plan: dict, run_before: dict) -> None:
        """Raise PlanRejected unless `plan` is what the run just requested produced."""
        if run == run_before:
            msg = "EMHASS ran nothing for this request; its plan is an earlier one"
        elif run.get("status") != "ok":
            detail = run.get("error_message")
            msg = f"EMHASS found no plan: last run is {run.get('status')!r}" + (
                f" ({detail})" if detail else ""
            )
        elif run.get("action") != ACTION:
            msg = (
                f"the last EMHASS run is {run.get('action')!r}, not flexd's {ACTION}; "
                "another caller uses this instance"
            )
        elif plan.get("generated_at") != run.get("timestamp"):
            msg = (
                f"plan of {plan.get('generated_at')} is not the plan of the last run "
                f"at {run.get('timestamp')}"
            )
        else:
            return
        raise PlanRejected(msg)

    async def run_cycle(
        self, runtimeparams: dict, last_generated_at: str | None = None
    ) -> dict:
        """POST the optim, GET the plan, enforce the adopt-guards.

        `last_generated_at` is the plan flexd adopted last, None when there is none.
        """
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(OPTIM_TIMEOUT_S, connect=10.0),
            headers=self._headers,
        ) as client:
            run_before = await self._get(client, "last-run")
            plan_before = await self._get(client, "plan")
            for attempt in (1, 2):
                url = f"{self._base}/action/{ACTION}"
                resp = await _post(client, url, runtimeparams)
                self.last_answer = resp
                self._check_token_accepted(resp)
                run = await self._get(client, "last-run")
                if resp.status_code == 400 and run != run_before:
                    # it did solve: say what came out, not that the request was refused
                    self._check_belongs(run, {}, run_before)
                resp.raise_for_status()
                plan = await self._get(client, "plan")
                if attempt == 2 or plan != plan_before or run == run_before:
                    break
                # The plan did not change although a run is new: solved twice within one
                # second with the same result, or EMHASS failed to store the new plan
                # and still says ok. In the next second the timestamps tell them apart.
                await asyncio.sleep(NEXT_SECOND_S)
        self._check_belongs(run, plan, run_before)
        if plan.get("status") != "ok":
            raise PlanRejected(f"plan status is {plan.get('status')!r}")
        self._check_schema(plan.get("emhass_schema_version"))
        # instants, not texts: another spelling of the time would refuse every plan
        generated = _instant(plan.get("generated_at"))
        if generated is None:
            raise PlanRejected(
                f"plan generated_at {plan.get('generated_at')!r} is unparseable"
            )
        last = _instant(last_generated_at)
        if last is not None and generated < last:
            raise PlanRejected(
                f"plan generated_at {plan['generated_at']} is older than "
                f"{last_generated_at}"
            )
        return plan

    def _check_schema(self, version: object) -> None:
        if str(version).split(".")[0] != SUPPORTED_SCHEMA_MAJOR:
            raise PlanRejected(
                f"unsupported emhass schema version {version!r}, flexd reads "
                f"{SUPPORTED_SCHEMA_MAJOR}.x"
            )

    async def dry_run(self, runtimeparams: dict, *, timeout_s: float) -> list[dict]:
        """Solve without a trace: EMHASS keeps nothing, so neither its live plan nor
        flexd's changes. The plan records; their `optim_status` says how good they are
        (solver_status). NoSolution, or PlanRejected when nothing was solved."""
        url = f"{self._base}/api/v1/dry-run/{ACTION}"
        async with (
            asyncio.timeout(timeout_s),
            httpx.AsyncClient(
                timeout=httpx.Timeout(timeout_s, connect=10.0), headers=self._headers
            ) as client,
        ):
            resp = await _post(client, url, runtimeparams)
        self._check_token_accepted(resp)
        if resp.status_code == 404:
            raise PlanRejected("this EMHASS has no dry run; it needs v0.18.7 or later")
        if resp.status_code == 429:
            raise PlanRejected("EMHASS is busy with another dry run")
        body = _json(resp)
        if not isinstance(body, dict) or not isinstance(body.get("errors"), list):
            resp.raise_for_status()
            raise PlanRejected("EMHASS answered the dry run without its JSON object")
        why = "; ".join(map(str, body["errors"]))[:MAX_REASON_CHARS]
        if body.get("status") == "infeasible":
            raise NoSolution("EMHASS found no plan" + (f" ({why})" if why else ""))
        if body.get("status") != "ok":
            raise PlanRejected(f"dry run is {body.get('status')!r} ({why})")
        self._check_schema(body.get("schema_version"))
        if not isinstance(body.get("plan"), list) or not body["plan"]:
            raise PlanRejected("the dry run has no plan records")
        return body["plan"]

    async def config(self) -> dict | None:
        """EMHASS's saved configuration, None when it does not give one."""
        try:
            async with httpx.AsyncClient(timeout=10.0, headers=self._headers) as client:
                resp = await client.get(f"{self._base}/get-config")
                self._check_token_accepted(resp)
                resp.raise_for_status()
        except (httpx.HTTPError, TokenProblem) as exc:
            log.warning("no configuration from EMHASS: %s", exc)
            return None
        body = _json(resp)
        return body if isinstance(body, dict) else None

    async def healthy(self) -> bool:
        return await self.reach() == "ok"

    async def reach(self) -> str:
        """ "ok", "no-run" (EMHASS answers, but has planned nothing yet) or "down"."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{self._base}/healthz")
        except httpx.HTTPError:
            return "down"
        body = _json(resp)
        if resp.status_code == 503 and isinstance(body, dict) and "boot_ts" in body:
            return "no-run"
        return "ok" if resp.status_code == 200 else "down"
