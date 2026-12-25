import json
from pathlib import Path

import httpx
import pytest
import respx

from flexd import emhass_driver
from flexd.emhass_driver import EmhassDriver, PlanRejected

FIX = Path(__file__).parent / "fixtures"
BASE = "http://emhass:5000"


def fixture(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def serve(plan, *, before=None, run=None):
    """EMHASS as flexd sees it: `before` until the POST, then `plan` and its run."""
    posted = []
    run = {
        "status": "ok",
        "action": "naive-mpc-optim",
        "timestamp": plan.get("generated_at"),
        "error_message": None,
        **(run or {}),
    }

    def on_post(request):
        posted.append(request)
        return httpx.Response(200, text="ok")

    def on_plan(request):
        old = before or fixture("plan_no_run.json")
        return httpx.Response(200, json=plan if posted else old)

    respx.get(f"{BASE}/api/v1/last-run").respond(200, json=run)
    get = respx.get(f"{BASE}/api/v1/plan").mock(side_effect=on_plan)
    return respx.post(f"{BASE}/action/naive-mpc-optim").mock(side_effect=on_post), get


@pytest.fixture
def driver():
    return EmhassDriver(BASE)


@respx.mock
async def test_run_cycle_ok(driver):
    serve(fixture("plan_ok.json"))
    plan = await driver.run_cycle({"prediction_horizon": 48})
    assert plan["status"] == "ok"
    assert len(plan["plan"]) == 2


@respx.mock
async def test_no_run_raises(driver):
    serve(fixture("plan_no_run.json"))
    with pytest.raises(PlanRejected, match="no-run"):
        await driver.run_cycle({})


@respx.mock
async def test_unknown_schema_rejected(driver):
    serve(fixture("plan_bad_schema.json"))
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
    serve(_plan_with_schema(version))
    plan = await driver.run_cycle({})
    assert plan["emhass_schema_version"] == version


@respx.mock
@pytest.mark.parametrize("version", ["2.0", "10.0", "0.9", "", None])
async def test_other_schema_majors_rejected_with_the_version_in_the_reason(
    driver, version
):
    serve(_plan_with_schema(version))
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
    post, get = serve(fixture("plan_ok.json"))
    await EmhassDriver(BASE, token=TOKEN).run_cycle({})
    assert post.calls.last.request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert get.calls.last.request.headers["Authorization"] == f"Bearer {TOKEN}"


@respx.mock
async def test_no_authorization_header_without_a_token(driver):
    post, get = serve(fixture("plan_ok.json"))
    await driver.run_cycle({})
    assert "Authorization" not in post.calls.last.request.headers
    assert "Authorization" not in get.calls.last.request.headers


@respx.mock
async def test_401_with_a_token_says_the_token_was_refused():
    serve(fixture("plan_ok.json"))
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(401, text=UNAUTHORIZED)
    with pytest.raises(PlanRejected, match="API token.*401.*refused") as exc:
        await EmhassDriver(BASE, token=TOKEN).run_cycle({})
    assert TOKEN not in str(exc.value)


@respx.mock
async def test_401_without_a_token_says_none_is_set(driver):
    serve(fixture("plan_ok.json"))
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
    serve(fixture("plan_ok.json"))
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(503, text=NOT_CONFIGURED)
    with pytest.raises(PlanRejected, match="API token.*503"):
        await EmhassDriver(BASE, token=TOKEN).run_cycle({})


@respx.mock
async def test_other_503_stays_an_http_error():
    # a proxy or a restarting EMHASS is an outage, not a token problem
    serve(fixture("plan_ok.json"))
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(503, text="upstream down")
    with pytest.raises(httpx.HTTPStatusError):
        await EmhassDriver(BASE, token=TOKEN).run_cycle({})


@respx.mock
async def test_stale_generated_at_rejected(driver):
    serve(fixture("plan_ok.json"))
    with pytest.raises(PlanRejected, match="not newer"):
        await driver.run_cycle({}, last_generated_at="2026-07-05T12:00:05Z")


@respx.mock
async def test_ok_without_generated_at_rejected(driver):
    bad = fixture("plan_ok.json")
    bad["generated_at"] = None
    serve(bad)
    with pytest.raises(PlanRejected, match="generated_at"):
        await driver.run_cycle({})


@respx.mock
async def test_emhass_down_raises_httpx(driver):
    serve(fixture("plan_ok.json"))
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


# -- the plan belongs to the request -------------------------------------------------
@respx.mock
async def test_first_start_does_not_take_a_young_plan_of_somebody_else(driver):
    """The solve fails, EMHASS keeps a plan that is a minute old."""
    old = fixture("plan_ok.json")
    serve(
        old,
        before=old,
        run={"status": "infeasible", "timestamp": "2026-07-05T12:01:00Z"},
    )
    with pytest.raises(PlanRejected, match="no plan: last run is 'infeasible'"):
        await driver.run_cycle({})


@respx.mock
@pytest.mark.parametrize(
    "run, words",
    [
        ({"action": "dayahead-optim"}, "another caller"),
        ({"timestamp": "2026-07-05T12:00:09Z"}, "not the plan of the last run"),
        ({"status": "error", "error_message": "solver crashed"}, "solver crashed"),
    ],
)
async def test_plan_of_another_run_rejected(driver, run, words):
    serve(fixture("plan_ok.json"), run=run)
    with pytest.raises(PlanRejected, match=words):
        await driver.run_cycle({})


@respx.mock
async def test_unchanged_plan_is_asked_for_again_then_rejected(driver, monkeypatch):
    """Whole-second stamps: a second solve in the same second looks like none."""
    monkeypatch.setattr(emhass_driver, "SAME_SECOND_PAUSE_S", 0)
    old = fixture("plan_ok.json")
    post, _ = serve(old, before=old)
    with pytest.raises(PlanRejected, match="from before the request"):
        await driver.run_cycle({})
    assert post.call_count == 2


# -- #1 Medium 8: generated_at ordering was a lexicographic string compare --
def _plan_with_generated_at(value):
    plan = fixture("plan_ok.json")
    plan["generated_at"] = value
    return plan


@respx.mock
async def test_newer_plan_in_negative_offset_accepted_despite_string_order(driver):
    # 11:30:05-01:00 is 12:30:05Z, newer than the last plan; as strings "11:30" < "12:00"
    serve(_plan_with_generated_at("2026-07-05T11:30:05-01:00"))
    plan = await driver.run_cycle({}, last_generated_at="2026-07-05T12:00:05Z")
    assert plan["generated_at"] == "2026-07-05T11:30:05-01:00"


@respx.mock
async def test_same_instant_in_positive_offset_rejected_despite_string_order(driver):
    # 14:00:05+02:00 is exactly 12:00:05Z, the last plan; as strings "14:00" > "12:00"
    serve(_plan_with_generated_at("2026-07-05T14:00:05+02:00"))
    with pytest.raises(PlanRejected, match="not newer"):
        await driver.run_cycle({}, last_generated_at="2026-07-05T12:00:05Z")


@respx.mock
async def test_unparseable_generated_at_rejected(driver):
    serve(_plan_with_generated_at("yesterday"))
    with pytest.raises(PlanRejected, match="unparseable"):
        await driver.run_cycle({}, last_generated_at=None)
    serve(_plan_with_generated_at("yesterday"))
    with pytest.raises(PlanRejected, match="unparseable"):
        await driver.run_cycle({}, last_generated_at="2026-07-05T12:00:05Z")


@respx.mock
async def test_unparseable_last_generated_at_is_ignored(driver):
    # a persisted value no current parser accepts must not pin the service to
    # "rejected" until someone removes the adopted-plan file
    serve(fixture("plan_ok.json"))
    plan = await driver.run_cycle({}, last_generated_at="garbage")
    assert plan["status"] == "ok"
