import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx

from flexd.emhass_driver import FIRST_BOOT_SLACK, EmhassDriver, PlanRejected

FIX = Path(__file__).parent / "fixtures"
BASE = "http://emhass:5000"


def fixture(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


@pytest.fixture
def driver():
    return EmhassDriver(BASE)


@respx.mock
async def test_run_cycle_ok(driver):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_ok.json"))
    plan = await driver.run_cycle({"prediction_horizon": 48})
    assert plan["status"] == "ok"
    assert len(plan["plan"]) == 2


@respx.mock
async def test_no_run_raises(driver):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_no_run.json"))
    with pytest.raises(PlanRejected, match="no-run"):
        await driver.run_cycle({})


@respx.mock
async def test_unknown_schema_rejected(driver):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_bad_schema.json"))
    with pytest.raises(PlanRejected, match="schema"):
        await driver.run_cycle({})


def _plan_with_schema(version):
    plan = fixture("plan_ok.json")
    plan["emhass_schema_version"] = version
    return plan


# upstream docs/plan_output_schema.md: consumers pin to a major version
@respx.mock
@pytest.mark.parametrize("version", ["1.0", "1.0.1", "1.1", "1.2", "1.10"])
async def test_every_schema_with_major_1_adopted(driver, version):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=_plan_with_schema(version))
    plan = await driver.run_cycle({})
    assert plan["emhass_schema_version"] == version


@respx.mock
@pytest.mark.parametrize("version", ["2.0", "10.0", "0.9", "", None])
async def test_other_schema_majors_rejected_with_the_version_in_the_reason(
    driver, version
):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=_plan_with_schema(version))
    with pytest.raises(PlanRejected) as exc:
        await driver.run_cycle({})
    assert "schema" in str(exc.value)
    assert repr(version) in str(exc.value)


# -- EMHASS API token (EMHASS v0.18.10 and later refuse requests without one) --
TOKEN = "unit-test-token-0123456789"
UNAUTHORIZED = (
    "EMHASS >> Authentication required. Send the header "
    "'Authorization: Bearer <emhass_api_token>'.\n"
)
NOT_CONFIGURED = (
    "EMHASS >> API authentication is not configured correctly. See the log.\n"
)


@respx.mock
async def test_token_sent_as_bearer_on_post_and_plan_get():
    post = respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    get = respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_ok.json"))
    await EmhassDriver(BASE, token=TOKEN).run_cycle({})
    assert post.calls.last.request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert get.calls.last.request.headers["Authorization"] == f"Bearer {TOKEN}"


@respx.mock
async def test_no_authorization_header_without_a_token(driver):
    post = respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    get = respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_ok.json"))
    await driver.run_cycle({})
    assert "Authorization" not in post.calls.last.request.headers
    assert "Authorization" not in get.calls.last.request.headers


@respx.mock
async def test_401_with_a_token_says_the_token_was_refused():
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(401, text=UNAUTHORIZED)
    with pytest.raises(PlanRejected, match="API token.*401.*refused") as exc:
        await EmhassDriver(BASE, token=TOKEN).run_cycle({})
    assert TOKEN not in str(exc.value)


@respx.mock
async def test_401_without_a_token_says_none_is_set(driver):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(401, text=UNAUTHORIZED)
    with pytest.raises(PlanRejected, match="API token.*401.*FLEXD_EMHASS_TOKEN"):
        await driver.run_cycle({})


@respx.mock
async def test_401_on_the_plan_get_is_a_token_problem_too():
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(401, text=UNAUTHORIZED)
    with pytest.raises(PlanRejected, match="API token.*401"):
        await EmhassDriver(BASE, token=TOKEN).run_cycle({})


@respx.mock
async def test_503_from_the_token_check_is_a_token_problem():
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(503, text=NOT_CONFIGURED)
    with pytest.raises(PlanRejected, match="API token.*503"):
        await EmhassDriver(BASE, token=TOKEN).run_cycle({})


@respx.mock
async def test_other_503_stays_an_http_error():
    # a proxy or a restarting EMHASS is an outage, not a token problem
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(503, text="upstream down")
    with pytest.raises(httpx.HTTPStatusError):
        await EmhassDriver(BASE, token=TOKEN).run_cycle({})


@respx.mock
async def test_stale_generated_at_rejected(driver):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_ok.json"))
    with pytest.raises(PlanRejected, match="not newer"):
        await driver.run_cycle({}, last_generated_at="2026-07-05T12:00:05Z")


@respx.mock
async def test_ok_without_generated_at_rejected(driver):
    bad = fixture("plan_ok.json")
    bad["generated_at"] = None
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=bad)
    with pytest.raises(PlanRejected, match="generated_at"):
        await driver.run_cycle({})


@respx.mock
async def test_emhass_down_raises_httpx(driver):
    respx.post(f"{BASE}/action/naive-mpc-optim").mock(
        side_effect=httpx.ConnectError("down")
    )
    with pytest.raises(httpx.HTTPError):
        await driver.run_cycle({})


@respx.mock
async def test_healthz(driver):
    respx.get(f"{BASE}/healthz").respond(200, json={"status": "ok"})
    assert await driver.healthy() is True
    respx.get(f"{BASE}/healthz").mock(side_effect=httpx.ConnectError("down"))
    assert await driver.healthy() is False


# -- #1 Medium 7: first boot must not adopt an arbitrarily old re-served plan --
@respx.mock
async def test_first_boot_rejects_plan_older_than_one_cycle(driver):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_ok.json"))
    two_days_later = datetime(2026, 7, 7, 12, 0, tzinfo=timezone.utc)
    with pytest.raises(PlanRejected, match="older than"):
        await driver.run_cycle(
            {}, last_generated_at=None, now=two_days_later, timestep_min=30
        )


@respx.mock
async def test_first_boot_accepts_plan_generated_this_cycle(driver):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_ok.json"))
    now = datetime(2026, 7, 5, 12, 10, tzinfo=timezone.utc)  # 10 min after generated_at
    plan = await driver.run_cycle({}, last_generated_at=None, now=now, timestep_min=30)
    assert plan["status"] == "ok"


@respx.mock
async def test_first_boot_tolerance_is_one_cycle_plus_slack(driver):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_ok.json"))
    gen = datetime(2026, 7, 5, 12, 0, 5, tzinfo=timezone.utc)
    within = gen + timedelta(minutes=30) + FIRST_BOOT_SLACK - timedelta(seconds=1)
    beyond = gen + timedelta(minutes=30) + FIRST_BOOT_SLACK + timedelta(seconds=1)
    await driver.run_cycle({}, now=within, timestep_min=30)
    with pytest.raises(PlanRejected, match="older than"):
        await driver.run_cycle({}, now=beyond, timestep_min=30)


# -- #1 Medium 8: generated_at ordering was a lexicographic string compare --
def _plan_with_generated_at(value):
    plan = fixture("plan_ok.json")
    plan["generated_at"] = value
    return plan


@respx.mock
async def test_newer_plan_in_negative_offset_accepted_despite_string_order(driver):
    # 11:30:05-01:00 is 12:30:05Z, newer than the last plan; as strings "11:30" < "12:00"
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(
        200, json=_plan_with_generated_at("2026-07-05T11:30:05-01:00")
    )
    plan = await driver.run_cycle({}, last_generated_at="2026-07-05T12:00:05Z")
    assert plan["generated_at"] == "2026-07-05T11:30:05-01:00"


@respx.mock
async def test_same_instant_in_positive_offset_rejected_despite_string_order(driver):
    # 14:00:05+02:00 is exactly 12:00:05Z, the last plan; as strings "14:00" > "12:00"
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(
        200, json=_plan_with_generated_at("2026-07-05T14:00:05+02:00")
    )
    with pytest.raises(PlanRejected, match="not newer"):
        await driver.run_cycle({}, last_generated_at="2026-07-05T12:00:05Z")


@respx.mock
async def test_unparseable_generated_at_rejected(driver):
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(
        200, json=_plan_with_generated_at("yesterday")
    )
    with pytest.raises(PlanRejected, match="unparseable"):
        await driver.run_cycle({}, last_generated_at=None)
    with pytest.raises(PlanRejected, match="unparseable"):
        await driver.run_cycle({}, last_generated_at="2026-07-05T12:00:05Z")


@respx.mock
async def test_unparseable_last_generated_at_falls_back_to_first_boot_guard(driver):
    # a persisted value no current parser accepts must not pin the service to
    # "rejected" until someone removes the adopted-plan file
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_ok.json"))
    now = datetime(2026, 7, 5, 12, 10, tzinfo=timezone.utc)
    plan = await driver.run_cycle(
        {}, last_generated_at="garbage", now=now, timestep_min=30
    )
    assert plan["status"] == "ok"
    with pytest.raises(PlanRejected, match="older than"):
        await driver.run_cycle(
            {},
            last_generated_at="garbage",
            now=now + timedelta(days=2),
            timestep_min=30,
        )
