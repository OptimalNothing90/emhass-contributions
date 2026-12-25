"""EMHASS client. POST optim (awaited, single writer upstream), then read the plan.

EMHASS answers the POST without the plan and keeps the last good plan when a solve fails,
so the plan has to be tied to the request. flexd notes the plan before the POST, reads
/api/v1/last-run after it and adopts only when that run is a successful naive-mpc-optim,
the plan carries the same timestamp (EMHASS stamps both with one) and it is not the plan
from before. Two callers that solve in turn can still swap plans between the POST and the
reads: one caller per EMHASS instance (README).
"""

import asyncio
import logging

import httpx

from flexd.models import parse_generated_at

log = logging.getLogger(__name__)

OPTIM_TIMEOUT_S = 300.0
ACTION = "naive-mpc-optim"
# EMHASS stamps runs with whole seconds. A solve within the same second as the one before
# it cannot be told from "nothing new", so it is repeated once after this pause.
SAME_SECOND_PAUSE_S = 1.1
MAX_RETRY_AFTER_S = 5.0
MAX_REASON_CHARS = 500
# Upstream's version policy (docs/plan_output_schema.md): a minor version only adds
# columns, a major one removes, renames or redefines them. Consumers pin to the major.
SUPPORTED_SCHEMA_MAJOR = "1"
# EMHASS answers 503 with this text when its own token is missing, too short or a
# published placeholder (upstream api_auth._unavailable). Any other 503 is an outage.
AUTH_NOT_CONFIGURED = "API authentication is not configured"


class PlanRejected(Exception):
    """Plan response failed a contract guard; do not adopt."""


class NoSolution(PlanRejected):
    """EMHASS ran the dry run and found no plan, or refused the request."""


class TokenProblem(PlanRejected):
    """EMHASS's API token check turned the request away, whatever the payload."""


class EmhassDriver:
    def __init__(self, base_url: str, *, token: str | None = None):
        self._base = base_url.rstrip("/")
        self._has_token = token is not None
        self._headers = {} if token is None else {"Authorization": f"Bearer {token}"}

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
            return
        raise TokenProblem(
            f"EMHASS API token problem (HTTP {resp.status_code}): {detail}"
        )

    async def _get(self, client: httpx.AsyncClient, what: str) -> dict:
        resp = await client.get(f"{self._base}/api/v1/{what}", timeout=10.0)
        self._check_token_accepted(resp)
        resp.raise_for_status()
        try:
            body = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise PlanRejected(f"EMHASS answered /api/v1/{what} without a JSON object")
        return body

    def _check_belongs(self, run: dict, plan: dict, before: str | None) -> None:
        """Raise PlanRejected unless `plan` is what the run just requested produced."""
        if run.get("status") != "ok":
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
        elif before is not None and plan.get("generated_at") == before:
            msg = f"plan of {before} is the one from before the request"
        else:
            return
        log.warning(msg)
        raise PlanRejected(msg)

    async def run_cycle(
        self,
        runtimeparams: dict,
        last_generated_at: str | None = None,
    ) -> dict:
        """POST the optim, GET the plan, enforce the adopt-guards.

        `last_generated_at` is the plan flexd adopted last, None when there is none.
        """
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(OPTIM_TIMEOUT_S, connect=10.0),
            headers=self._headers,
        ) as client:
            before = (await self._get(client, "plan")).get("generated_at")
            for attempt in (1, 2):
                resp = await client.post(
                    f"{self._base}/action/{ACTION}", json=runtimeparams
                )
                self._check_token_accepted(resp)
                resp.raise_for_status()
                run = await self._get(client, "last-run")
                plan = await self._get(client, "plan")
                same_second = before is not None and run.get("timestamp") == before
                if attempt == 1 and same_second and run.get("status") == "ok":
                    await asyncio.sleep(SAME_SECOND_PAUSE_S)
                    continue
                break
        self._check_belongs(run, plan, before)
        if plan.get("status") != "ok":
            msg = f"plan status is {plan.get('status')!r} (no-run or invalid)"
            log.warning(msg)
            raise PlanRejected(msg)
        self._check_schema(plan.get("emhass_schema_version"))
        if not plan.get("generated_at"):
            msg = "ok plan without generated_at"
            log.warning(msg)
            raise PlanRejected(msg)
        # Compare instants, not strings: a format change (date layout, local-time
        # offsets) inverts lexicographic order, and the rejection would persist with the
        # adopted plan across restarts (#1 Medium 8).
        try:
            generated = parse_generated_at(str(plan["generated_at"]))
        except ValueError:
            msg = f"plan generated_at {plan['generated_at']!r} is unparseable"
            log.warning(msg)
            raise PlanRejected(msg) from None
        if last_generated_at is not None:
            try:
                last = parse_generated_at(last_generated_at)
            except ValueError:
                log.warning(
                    "persisted last_generated_at %r is unparseable; ignored",
                    last_generated_at,
                )
            else:
                if generated <= last:
                    msg = (
                        f"plan generated_at {plan['generated_at']} not newer than "
                        f"{last_generated_at}"
                    )
                    log.warning(msg)
                    raise PlanRejected(msg)
        return plan

    async def dry_run(self, runtimeparams: dict, *, timeout_s: float) -> list[dict]:
        """Solve without a trace: the plan records, or PlanRejected with the reason.
        EMHASS keeps nothing, so neither its live plan nor flexd's changes."""
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s, connect=5.0), headers=self._headers
        ) as client:
            url = f"{self._base}/api/v1/dry-run/{ACTION}"
            resp = await client.post(url, json=runtimeparams)
            if resp.status_code == 429:  # one dry run at a time on an EMHASS
                try:
                    pause = float(resp.headers.get("Retry-After", 1))
                except ValueError:
                    pause = 1.0
                await asyncio.sleep(min(max(pause, 0.0), MAX_RETRY_AFTER_S))
                resp = await client.post(url, json=runtimeparams)
        self._check_token_accepted(resp)
        if resp.status_code == 404:
            raise PlanRejected("this EMHASS has no dry run; it needs v0.18.7 or later")
        if resp.status_code == 429:
            raise PlanRejected("EMHASS is busy with another dry run")
        try:
            body = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("errors"), list):
            resp.raise_for_status()
            raise PlanRejected("EMHASS answered the dry run without its JSON object")
        if body.get("status") != "ok":
            why = "; ".join(map(str, body["errors"]))[:MAX_REASON_CHARS]
            raise NoSolution(
                f"dry run is {body.get('status')!r}" + (f" ({why})" if why else "")
            )
        self._check_schema(body.get("schema_version"))
        return body.get("plan") or []

    def _check_schema(self, version: object) -> None:
        if str(version).split(".")[0] != SUPPORTED_SCHEMA_MAJOR:
            msg = (
                f"unsupported emhass schema version {version!r}, flexd reads "
                f"{SUPPORTED_SCHEMA_MAJOR}.x"
            )
            log.warning(msg)
            raise PlanRejected(msg)

    async def healthy(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{self._base}/healthz")
                return resp.status_code == 200
        except httpx.HTTPError:
            return False
