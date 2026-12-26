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


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(emhass_driver, "NEXT_SECOND_S", 0)


def serve(plan, *, run=None, ran=True, plan_before=None):
    """EMHASS as flexd sees it: a last run until the POST, then another one and `plan`."""
    posted = []
    earlier = {"status": "ok", "timestamp": plan.get("generated_at"), "duration": 0.2}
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

    def on_run(request):
        return httpx.Response(200, json=run if posted and ran else earlier)

    respx.get(f"{BASE}/api/v1/last-run").mock(side_effect=on_run)

    def on_plan(request):
        old = plan_before or fixture("plan_no_run.json")
        return httpx.Response(200, json=plan if posted else old)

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
    serve(fixture("plan_ok.json"))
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
    with pytest.raises(PlanRejected, match="is older than"):
        await driver.run_cycle({}, last_generated_at="2026-07-05T12:00:06Z")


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
    serve(
        fixture("plan_ok.json"),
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
async def test_infeasible_run_answered_with_400_names_the_outcome(driver):
    """EMHASS v0.21.0 answers a solve without a solution with HTTP 400."""
    runs = [
        {"status": "ok", "timestamp": "2026-07-05T11:30:05Z"},
        {"status": "infeasible", "timestamp": "2026-07-05T12:00:05Z"},
    ]
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=fixture("plan_ok.json"))
    route = respx.get(f"{BASE}/api/v1/last-run")
    route.mock(side_effect=[httpx.Response(200, json=r) for r in runs])
    respx.post(f"{BASE}/action/naive-mpc-optim").respond(400, text="log tail")
    with pytest.raises(PlanRejected, match="no plan: last run is 'infeasible'"):
        await driver.run_cycle({})
    # refused before the solver: nothing ran, the HTTP error stays what it is
    route.mock(side_effect=[httpx.Response(200, json=runs[0])] * 2)
    with pytest.raises(httpx.HTTPStatusError):
        await driver.run_cycle({})


@respx.mock
async def test_nothing_ran_for_the_request(driver):
    serve(fixture("plan_ok.json"), ran=False)
    with pytest.raises(PlanRejected, match="ran nothing for this request"):
        await driver.run_cycle({})


@respx.mock
async def test_two_solves_in_one_second_are_two_plans(driver):
    """Whole-second stamps: the plan of the second solve looks as old as the first."""
    new = fixture("plan_ok.json")
    old = {**new, "plan": new["plan"][:1]}
    post, _ = serve(new, plan_before=old)
    plan = await driver.run_cycle({}, last_generated_at="2026-07-05T12:00:05Z")
    assert len(plan["plan"]) == 2
    assert post.call_count == 1


@respx.mock
async def test_new_run_with_the_old_plan_is_solved_again(driver):
    """EMHASS records the run first. When storing the plan fails, it still says ok and
    keeps serving the plan of the run before, here from the same second."""
    old = fixture("plan_ok.json")
    stamps = ["2026-07-05T12:00:05Z", "2026-07-05T12:00:05Z", "2026-07-05T12:00:07Z"]
    runs = [
        {"status": "ok", "action": "naive-mpc-optim", "timestamp": t, "duration": i}
        for i, t in enumerate(stamps)
    ]
    respx.get(f"{BASE}/api/v1/last-run").mock(
        side_effect=[httpx.Response(200, json=r) for r in runs]
    )
    respx.get(f"{BASE}/api/v1/plan").respond(200, json=old)
    post = respx.post(f"{BASE}/action/naive-mpc-optim").respond(200, text="ok")
    with pytest.raises(PlanRejected, match="not the plan of the last run"):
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
async def test_older_plan_in_positive_offset_rejected_despite_string_order(driver):
    # 14:00:04+02:00 is 12:00:04Z, before the last plan; as strings "14:00" > "12:00"
    serve(_plan_with_generated_at("2026-07-05T14:00:04+02:00"))
    with pytest.raises(PlanRejected, match="is older than"):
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


@respx.mock
async def test_a_busy_emhass_is_asked_once_more_by_the_live_cycle(monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr("flexd.emhass_driver.asyncio.sleep", sleep)
    base = "http://emhass:5000"
    stamp = "2026-07-06T07:00:00+02:00"
    plan = {"status": "ok", "generated_at": stamp, "emhass_schema_version": "1.2"}
    ran = {"status": "ok", "action": "naive-mpc-optim", "timestamp": stamp}
    respx.get(f"{base}/api/v1/last-run").side_effect = [
        httpx.Response(200, json=body) for body in ({}, ran)
    ]
    respx.get(f"{base}/api/v1/plan").side_effect = [
        httpx.Response(200, json=body) for body in ({}, plan)
    ]
    post = respx.post(f"{base}/action/naive-mpc-optim")
    post.side_effect = [
        httpx.Response(429, headers={"Retry-After": "2"}),
        httpx.Response(201),
    ]
    assert await EmhassDriver(base).run_cycle({}) == plan
    assert post.call_count == 2 and slept == [2.0]
