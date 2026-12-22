"""EMHASS client. POST optim (awaited, single writer upstream) then GET /api/v1/plan.

Guards enforce the spec: adopt a plan only if status=ok, schema major supported,
generated_at strictly newer than the last adopted plan, and on first boot (no plan
ever adopted) generated within one cycle of now.
"""

import logging
from datetime import datetime, timedelta

import httpx

from flexd.models import parse_generated_at

log = logging.getLogger(__name__)

OPTIM_TIMEOUT_S = 300.0
# First boot has no last_generated_at to compare against, so a days-old plan that
# /api/v1/plan re-serves after an infeasible first solve would be adopted as current
# (#1 Medium 7). A plan generated within one cycle plus this slack is fresh enough.
FIRST_BOOT_SLACK = timedelta(minutes=5)
# Upstream's version policy (docs/plan_output_schema.md): a minor version only adds
# columns, a major one removes, renames or redefines them. Consumers pin to the major.
SUPPORTED_SCHEMA_MAJOR = "1"
# EMHASS answers 503 with this text when its own token is missing, too short or a
# published placeholder (upstream api_auth._unavailable). Any other 503 is an outage.
AUTH_NOT_CONFIGURED = "API authentication is not configured"


class PlanRejected(Exception):
    """Plan response failed a contract guard; do not adopt."""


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

    async def run_cycle(
        self,
        runtimeparams: dict,
        last_generated_at: str | None = None,
        *,
        now: datetime | None = None,
        timestep_min: int | None = None,
    ) -> dict:
        """POST the optim, GET the plan, enforce the adopt-guards.

        Pass last_generated_at whenever any plan was ever adopted; None only
        on true first-run — otherwise a stale previous plan re-served after an
        Infeasible solve would be adopted as fresh. On first run, `now` and
        `timestep_min` bound how old a plan may be (absolute freshness).
        """
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(OPTIM_TIMEOUT_S, connect=10.0),
            headers=self._headers,
        ) as client:
            resp = await client.post(
                f"{self._base}/action/naive-mpc-optim", json=runtimeparams
            )
            self._check_token_accepted(resp)
            resp.raise_for_status()
            plan_resp = await client.get(f"{self._base}/api/v1/plan", timeout=10.0)
            self._check_token_accepted(plan_resp)
            plan_resp.raise_for_status()
        plan = plan_resp.json()
        if plan.get("status") != "ok":
            msg = f"plan status is {plan.get('status')!r} (no-run or invalid)"
            log.warning(msg)
            raise PlanRejected(msg)
        version = plan.get("emhass_schema_version")
        if str(version).split(".")[0] != SUPPORTED_SCHEMA_MAJOR:
            msg = (
                f"unsupported emhass schema version {version!r}, flexd reads "
                f"{SUPPORTED_SCHEMA_MAJOR}.x"
            )
            log.warning(msg)
            raise PlanRejected(msg)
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
        last = None
        if last_generated_at is not None:
            try:
                last = parse_generated_at(last_generated_at)
            except ValueError:
                log.warning(
                    "persisted last_generated_at %r is unparseable; falling back to "
                    "the first-boot freshness guard",
                    last_generated_at,
                )
        if last is not None and generated <= last:
            msg = f"plan generated_at {plan['generated_at']} not newer than {last_generated_at}"
            log.warning(msg)
            raise PlanRejected(msg)
        if last is None and now is not None and timestep_min is not None:
            max_age = timedelta(minutes=timestep_min) + FIRST_BOOT_SLACK
            if now - generated > max_age:
                msg = (
                    f"first boot: plan generated_at {plan['generated_at']} is older than "
                    f"one cycle plus slack ({max_age}) relative to {now.isoformat()}"
                )
                log.warning(msg)
                raise PlanRejected(msg)
        return plan

    async def healthy(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{self._base}/healthz")
                return resp.status_code == 200
        except httpx.HTTPError:
            return False
