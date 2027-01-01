"""The house's own automation asks EMHASS through flexd (C3): it changes one address, keeps its
plan and its sensors, and the machines are in the same plan."""

import asyncio
import copy
import json
import time
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from flexd.aggregator import grid_anchor
from flexd.caller import Caller, understood
from flexd.runtime_params import StaleInputs
from flexd.scheduler import NOT_ASKED
from tests.house import ECO, SEVEN, House, device, forecasts, served

TOKEN = {"Authorization": "Bearer the-token-of-emhass"}
SAVED = {
    "optimization_time_step": 15,
    "method_ts_round": "nearest",
    "number_of_deferrable_loads": 2,
    "nominal_power_of_deferrable_loads": [2500, 1000],
    "operating_hours_of_each_deferrable_load": [3, 0],
    "start_timesteps_of_each_deferrable_load": [0, 0],
    "end_timesteps_of_each_deferrable_load": [0, 0],
    "treat_deferrable_load_as_semi_cont": [False, True],
    "set_deferrable_load_single_constant": [False, True],
    "def_load_config": [{"thermal_config": {"heating_rate": 4}}, {}],
    "deferrable_load_groups": [
        {"names": ["deferrable0", "deferrable1"], "max_power": 4000}
    ],
}
DONE = "EMHASS >> Action naive-mpc-optim executed... \n"
STEPS = "operating_timesteps_of_each_deferrable_load"


class Emhass:
    """What flexd needs of its driver, with EMHASS's own answers to what is passed on."""

    def __init__(self, house):
        self.house, self.passed, self.sent, self.saved = house, [], [], dict(SAVED)
        self.last_answer, self.is_there = None, True
        self.live = house.driver
        self.signed_in = {"authorization": TOKEN["Authorization"]}

    def __getattr__(self, name):
        return getattr(self.live, name)

    async def config(self):
        return self.saved

    async def run_cycle(self, payload):
        if not self.is_there:
            raise httpx.ConnectError("no route")
        self.sent.append(payload)
        plan = await self.live.run_cycle(self.filled(payload))
        self.last_answer = httpx.Response(200, text=DONE)
        return plan

    def filled(self, payload):
        """What is left out comes from its settings, as far as the stand-in reads it."""
        steps = payload.get(STEPS)
        hours = {
            "operating_hours_of_each_deferrable_load": [n / 4 for n in steps or []]
        }
        return {
            "prediction_horizon": 10,
            **SAVED,
            **(hours if steps else {}),
            **payload,
        }

    async def pass_on(self, method, path, *, query, headers, body):
        if not self.is_there:
            raise httpx.ConnectError("no route")
        self.passed.append((method, path, query, body))
        if headers.get("authorization") != TOKEN["Authorization"]:
            challenge = {"www-authenticate": 'Bearer realm="EMHASS"'}
            return httpx.Response(
                401, text="EMHASS >> Authentication", headers=challenge
            )
        return httpx.Response(200, text=DONE if path.startswith("action") else "{}")

    def asked_verbatim(self):
        return [json.loads(b) for m, p, _, b in self.passed if p.endswith("-optim")]


def the_house(path, *machines, **config):
    house = House(path, list(machines or [device("washer", ECO)]), **config)
    emhass = house.driver = Emhass(house)
    house.restart()
    house.scheduler._provider = None
    return house, emhass, TestClient(house.flexd.web_app())


def request(house, **more):
    steps = 96
    body = {"prediction_horizon": steps, **forecasts(house.anchor())}
    return body | {STEPS: [12, 8], "soc_init": 0.4} | more


def ask(web, body, path="action/naive-mpc-optim", **how):
    return web.post(f"/emhass/{path}", json=body, headers=TOKEN, **how)


def test_with_nothing_waiting_it_is_as_if_flexd_were_not_there(tmp_path):
    house, emhass, web = the_house(tmp_path)
    body = request(house)
    answer = ask(web, copy.deepcopy(body))
    assert (answer.status_code, answer.text) == (200, DONE)
    assert emhass.sent == [body]  # once, and nothing added
    assert house.scheduler.last_result == "ok" and emhass.asked_verbatim() == []


def test_the_machines_come_behind_the_loads_of_the_house(tmp_path):
    house, emhass, web = the_house(tmp_path)
    house.announce("washer")
    ask(web, request(house))
    sent = emhass.sent[-1]
    assert sent["number_of_deferrable_loads"] == 3
    assert sent["nominal_power_of_deferrable_loads"][:2] == [2500, 1000]
    assert sent["operating_hours_of_each_deferrable_load"][:2] == [3, 2]
    assert sent["def_load_config"] == [*SAVED["def_load_config"], {}]
    assert sent["set_deferrable_load_single_constant"][:2] == [False, True]
    assert sent["deferrable_load_groups"] == SAVED["deferrable_load_groups"]
    assert STEPS not in sent and sent["soc_init"] == 0.4
    assert house.view_of("washer")["start_at"]


def test_the_house_gets_its_plan_when_the_machines_have_none(tmp_path):
    house, emhass, web = the_house(tmp_path)
    house.announce("washer")
    house.solver.errors = [OSError("away")] * 20
    from flexd.emhass_driver import PlanRejected

    house.driver.live.live_errors = [PlanRejected("no")] * 20
    body = request(house)
    answer = ask(web, body)
    assert (answer.status_code, answer.text) == (200, DONE)
    assert emhass.asked_verbatim() == [body]
    assert house.view_of("washer")["reason"]


@pytest.mark.parametrize(
    "more, why",
    [
        ({"heat_topology": {"loads": []} | {"x": 1}}, "heat_topology"),
        ({"optimization_time_step": 5}, "steps of 5 min"),
        ({"method_ts_round": "up"}, "none of nearest, first, last"),
        ({"first_time_step_effective_time": 0.1}, "first step"),
        ({"number_of_deferrable_loads": "two"}, "no whole number"),
        ({"number_of_deferrable_loads": 100_000_000}, "from 0 to 100"),
        ({"prediction_horizon": 10**9}, "no whole number"),
        ({"def_load_config": [{}, {}, {}], "num_def_loads": 2}, "3 of 2 loads"),
        ({STEPS: [1.5, 0]}, "no whole number"),
        ({"def_current_power": "[500,0]"}, "is a text"),
        ({"number_of_batteries": "2"}, "no whole number"),
        ({"number_of_batteries": 0}, "from 1 to 100"),
        ({"prediction_horizon": 5761}, "from 2 to 5760"),
        ({"def_previous_power": [1000]}, "fewer values"),
    ],
)
def test_what_flexd_cannot_add_to_goes_on_as_it_came(tmp_path, more, why):
    house, emhass, web = the_house(tmp_path)
    house.announce("washer")
    body = request(house, **more)
    assert ask(web, body).status_code == 200
    assert emhass.asked_verbatim() == [body]
    assert why in house.scheduler.last_reason


def test_a_body_that_is_none(tmp_path):
    house, emhass, web = the_house(tmp_path)
    path, how = "/emhass/action/naive-mpc-optim", {"content-type": "application/json"}
    for text in ("{", "[1]", "[" * 200_000):
        assert web.post(path, content=text, headers=TOKEN | how).status_code == 200
        assert emhass.passed[-1][-1] == text.encode()  # EMHASS plans by its settings
        assert "no JSON object" in house.scheduler.last_reason
    assert emhass.sent == []
    how = {"content-type": "application/vnd.home+json; charset=utf-8"}
    web.post(path, content="null", headers=TOKEN | how)
    assert emhass.sent == [{}]
    body = json.dumps(request(house))  # EMHASS refuses it without its content type
    how = {"content-type": "text/plain", **TOKEN}
    web.post("/emhass/action/naive-mpc-optim", content=body, headers=how)
    assert emhass.passed[-1][-1] == body.encode()
    assert emhass.sent == [{}]


def test_without_a_token_of_flexd_it_is_that_of_emhass(tmp_path):
    house, emhass, web = the_house(tmp_path)
    refused = web.post("/emhass/action/naive-mpc-optim", json=request(house))
    assert refused.status_code == 401
    assert refused.headers["www-authenticate"] == 'Bearer realm="EMHASS"'
    assert emhass.sent == [] and not house.scheduler.follows


def test_flexds_token_opens_this_door_too(tmp_path):
    """And EMHASS gets the one flexd has for it."""
    own = {"Authorization": "Bearer flexds-own-token-1234"}
    house, emhass, web = the_house(
        tmp_path,
        api_token="flexds-own-token-1234",
        emhass_token=TOKEN["Authorization"].removeprefix("Bearer "),
    )
    body = request(house)
    for path in ("action/naive-mpc-optim", "action/publish-data"):
        assert web.post(f"/emhass/{path}", json=body).status_code == 401
        wrong = {"Authorization": "Bearer something-else-1234"}
        assert web.post(f"/emhass/{path}", json=body, headers=wrong).status_code == 401
    assert web.get("/emhass/api/v1/plan").status_code == 401
    link = {"Authorization": f"Bearer {house.actions.make_link('house', '')['key']}"}
    assert web.get("/emhass/api/v1/plan", headers=link).status_code == 403
    assert emhass.passed == [] and not house.scheduler.follows
    assert web.get("/emhass/api/v1/plan", headers=own).status_code == 200
    done = web.post("/emhass/action/naive-mpc-optim", json=body, headers=own)
    assert done.status_code == 200 and house.scheduler.follows
    # whoever knows EMHASS's goes on with that
    assert ask(web, body).status_code == 200
    emhass.signed_in = {}  # flexd's token of EMHASS is not the right one any more
    answer = web.get("/emhass/api/v1/plan", headers=own)
    assert answer.status_code == 502 and "FLEXD_EMHASS_TOKEN" in answer.text
    # and it opens nothing of flexd's
    assert web.post("/api/v1/cycle", headers=TOKEN).status_code == 401


def test_everything_else_goes_on_and_the_pages_do_not(tmp_path):
    house, emhass, web = the_house(tmp_path)
    ask(web, {"a": 1}, path="action/publish-data")
    web.get("/emhass/api/v1/plan?x=1", headers=TOKEN)
    assert emhass.passed[-2:] == [
        ("POST", "action/publish-data", "", b'{"a":1}'),
        ("GET", "api/v1/plan", "x=1", b""),
    ]
    before = len(emhass.passed)
    for path in ("", "set-config", "configuration", "action/../set-config", "static/x"):
        assert web.get(f"/emhass/{path}", headers=TOKEN).status_code == 404
    assert len(emhass.passed) == before


def test_emhass_away(tmp_path):
    house, emhass, web = the_house(tmp_path)
    emhass.is_there = False
    assert ask(web, request(house)).status_code == 502


def test_flexd_does_not_ask_by_itself_any_more(tmp_path):
    house, emhass, web = the_house(tmp_path)
    ask(web, request(house))
    solved = len(emhass.sent)
    house.announce("washer")
    house.cycle()  # in the same step the lists are still right
    assert len(emhass.sent) == solved + 1
    assert house.view_of("washer")["start_at"]
    house.now += timedelta(minutes=16)
    assert house.cycle() == NOT_ASKED  # it will ask, and the plan holds
    assert house.scheduler.last_result == "ok"
    assert len(emhass.sent) == solved + 1
    house.restart()
    house.scheduler._provider = None
    assert house.scheduler.follows  # also after a restart, and before the first call
    house.now += timedelta(hours=1)
    assert house.cycle() == "stale_inputs"
    assert "has asked last at" in house.scheduler.last_reason
    assert len(emhass.sent) == solved + 1
    house.scheduler.caller.leave()
    assert not house.scheduler.follows
    house.scheduler._provider = house
    assert house.cycle() == "ok"  # with its own horizon, and no loads but its own
    assert emhass.sent[-1]["number_of_deferrable_loads"] == 1


def test_a_full_disk_costs_the_house_nothing(tmp_path, monkeypatch):
    house, emhass, web = the_house(tmp_path)

    def full(*args, **kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("flexd.storage.tempfile.mkstemp", full)
    assert ask(web, request(house)).status_code == 200
    assert house.scheduler.follows and len(emhass.sent) == 1


def test_a_fault_of_flexd_costs_the_house_nothing(tmp_path):
    house, emhass, web = the_house(tmp_path)

    def broken(*args, **kw):
        raise RuntimeError("a fault of flexd")

    house.registry.sweep = broken
    body = request(house)
    assert ask(web, body).status_code == 200 and emhass.asked_verbatim() == [body]


def test_after_a_failure_flexd_waits_for_the_next_call(tmp_path):
    house, emhass, web = the_house(tmp_path)
    assert ask(web, request(house)).is_success  # it is the one that leads
    house.announce("washer")
    house.now += timedelta(minutes=15)

    async def refused(*args, **kw):
        return httpx.Response(400 if args[0] == "POST" else 200, text="no")

    emhass.pass_on, before = refused, len(emhass.sent)
    assert ask(web, request(house, heat_topology={"x": 1})).status_code == 400
    assert house.cycle(by_the_clock=True) == NOT_ASKED
    assert len(emhass.sent) == before


def test_after_a_call_flexd_is_quiet_until_something_changes(tmp_path):
    house, emhass, web = the_house(tmp_path)
    house.announce("washer")
    ask(web, request(house))
    solved = len(emhass.sent)
    house.now += timedelta(seconds=5)
    assert house.cycle(by_the_clock=True) == NOT_ASKED and len(emhass.sent) == solved


def test_a_plan_without_the_machine_starts_none(tmp_path):
    house, emhass, web = the_house(tmp_path)
    house.announce("washer")
    ask(web, request(house))
    assert house.view_of("washer")["start_at"] and house.view.usable(house.now)
    ask(web, request(house, first_time_step_effective_time=0.1))
    seen = house.view_of("washer")
    assert not seen["start_at"] and "first step" in seen["reason"]
    assert not house.view.usable(house.now)
    ask(web, request(house))  # the next one that flexd can read
    assert house.view_of("washer")["start_at"]


def test_a_solve_that_is_still_under_way_is_waited_for(tmp_path, monkeypatch):
    house, emhass, web = the_house(tmp_path)
    house.announce("washer")
    waited, asked = [], []

    async def nap(seconds):
        waited.append(seconds)

    async def busy(method, path, **request):
        asked.append(path)
        if path.endswith("-optim") and len(asked) < 4:
            return httpx.Response(429, text="Another live optimization is running")
        return httpx.Response(200, text=DONE)

    monkeypatch.setattr("flexd.scheduler.asyncio.sleep", nap)
    emhass.pass_on = busy
    assert ask(web, request(house, heat_topology={"x": 1})).status_code == 200
    assert waited == [2, 2]


def test_a_step_that_ends_while_the_request_waits(tmp_path):
    house, emhass, web = the_house(tmp_path)
    house.announce("washer")
    body, config = request(house), emhass.config

    async def slowly():
        house.now += timedelta(minutes=16)
        return await config()

    emhass.config = slowly
    assert ask(web, body).status_code == 200
    # its lists begin a step too early for the machines, and it is not asked twice
    assert emhass.sent == [] and emhass.asked_verbatim() == [body]


async def test_whoever_waits_for_a_time_waits_for_the_next_call(tmp_path):
    house, emhass, web = the_house(tmp_path)
    ask(web, request(house))
    house.now += timedelta(minutes=16)
    house.announce("washer")
    waits = asyncio.create_task(house.actions.wait_for_times(20))
    await asyncio.sleep(0.2)
    assert not waits.done()  # and does not come back with "planning"
    await asyncio.to_thread(ask, web, request(house))
    await waits
    assert house.view_of("washer")["start_at"]


def test_what_the_page_says_and_how_flexd_leads_again(tmp_path):
    house, emhass, web = the_house(tmp_path, fixed_load_names=[], api_token=None)
    assert web.get("/api/v1/status").json()["caller"] is None
    ask(web, request(house))
    said = web.get("/api/v1/status").json()
    assert said["caller"]["last"].startswith("2026-07-06T07:00") and not said["problem"]
    fixed = [
        r for r in web.get("/api/v1/timeline").json()["rows"] if r["kind"] == "fixed"
    ]
    assert [r["number"] for r in fixed] == [1, 2]
    house.now += timedelta(hours=1)
    house.cycle()
    said = web.get("/api/v1/status").json()["problem"]
    assert said["code"] == "caller" and "07:00" in said["details"]
    assert web.delete("/api/v1/caller").status_code == 204
    assert web.get("/api/v1/status").json()["caller"] is None


def test_one_who_has_told_flexd_to_lead(tmp_path):
    house, emhass, web = the_house(tmp_path, extra_runtime_params={"soc_init": 0.5})
    answer = ask(web, request(house))
    assert answer.status_code == 409 and "extra_runtime_params" in answer.text
    assert emhass.passed == [] and not house.scheduler.follows


# -- how a request is read ----------------------------------------------------------------


def test_lists_are_read_as_emhass_reads_them():
    said = understood(
        {
            "number_of_deferrable_loads": 3,
            "P_deferrable_nom": [1, 2, 3],
            "treat_deferrable_load_as_semi_cont": False,
            "def_current_state": [True],
        },
        SAVED,
        15,
    )
    assert (said.loads, said.steps) == (3, 10)
    extra = said.extra
    assert extra["nominal_power_of_deferrable_loads"] == [1, 2, 3]
    assert extra["treat_deferrable_load_as_semi_cont"] == [False] * 3
    assert extra["operating_hours_of_each_deferrable_load"] == [3, 0, 0]
    assert extra["def_current_state"] == [True, False, False]
    assert extra["def_load_config"] == [*SAVED["def_load_config"], {}]
    assert "P_deferrable_nom" not in extra


def test_null_is_the_same_as_nothing():
    with pytest.raises(StaleInputs, match="heat_topology"):
        understood({"heat_topology": None}, SAVED | {"heat_topology": {"x": 1}}, 15)
    said = understood({"heat_topology": {}, "def_previous_power": 5}, SAVED, 15)
    assert said.extra["def_previous_power"] == [5, 5]


def test_a_house_without_loads_of_its_own():
    said = understood({}, SAVED | {"number_of_deferrable_loads": 0}, 15)
    assert (said.loads, said.extra) == (0, {})  # flexd's lists are the only ones
    said = understood({"number_of_deferrable_loads": 0}, SAVED, 15)
    assert (said.loads, said.extra) == (0, {})


def test_what_counts_when_a_request_says_it_twice():
    assert understood({"def_load_config": [{}, {}, {}]}, SAVED, 15).loads == 3
    said = understood({"deferrable_load_groups": []}, SAVED, 15)
    assert said.extra["deferrable_load_groups"] == []  # and not the saved limit
    new, old = "nominal_power_of_deferrable_loads", "P_deferrable_nom"
    for body in ({new: [2000], old: [500]}, {old: [500], new: [2000]}):
        assert understood(body, SAVED, 15).extra[new] == [2000, 0]
    assert understood({"prediction_horizon": 96.0}, SAVED, 15).steps == 96


@pytest.mark.parametrize("text", ["{", "", '{"last": 5}'])
def test_a_broken_file_still_says_that_somebody_asks(tmp_path, text):
    (tmp_path / "caller.json").write_text(text)
    assert Caller(tmp_path / "caller.json", 15).last is not None


def test_a_caller_nobody_has_configured_for(tmp_path):
    caller = Caller(tmp_path / "caller.json", 15)
    caller.called({}, None, SEVEN, SEVEN)
    with pytest.raises(StaleInputs, match="how it is configured"):
        caller.inputs(SEVEN)


# -- what the first reader from outside asked (R4) ----------------------------------------


@pytest.mark.parametrize("rule", ["first", "last"])
def test_the_rounding_of_the_request_counts(tmp_path, rule):
    """EMHASS has saved `nearest`; its plan begins where the request says."""
    house, emhass, web = the_house(tmp_path)
    house.now += timedelta(minutes=10 if rule == "first" else 5)
    house.solver.anchor = lambda: grid_anchor(house.now, 15, rule)
    house.announce("washer")
    lists = forecasts(house.solver.anchor())
    body = request(house, **lists, method_ts_round=rule)
    assert ask(web, body).status_code == 200
    assert house.scheduler.last_reason is None and emhass.asked_verbatim() == []
    assert emhass.sent[-1]["method_ts_round"] == rule
    assert house.view_of("washer")["start_at"]
    # something new in the same step is planned by the same rule
    house.now += timedelta(minutes=2)
    house.announce("washer")
    assert house.cycle() == "ok"
    # and a request without one goes by what EMHASS has saved
    house.solver.anchor = house.anchor
    assert ask(web, request(house)).status_code == 200
    assert house.scheduler.last_reason is None and emhass.asked_verbatim() == []


def test_the_automation_hangs_up_while_flexd_searches(tmp_path):
    """flexd goes on, so the plan EMHASS has in the end is one it knows, and says that it is
    there meanwhile."""
    house, emhass, _ = the_house(tmp_path)
    house.announce("washer")
    dry_run = house.driver.live.dry_run

    async def slowly(payload, *, timeout_s):
        await asyncio.sleep(0.5)
        return await dry_run(payload, timeout_s=timeout_s)

    house.driver.live.dry_run = slowly
    with served(house, cycles=False) as address:
        with pytest.raises(httpx.ReadTimeout):
            url = f"{address}/emhass/action/naive-mpc-optim"
            httpx.post(url, json=request(house), headers=TOKEN, timeout=0.4)
        assert not emhass.sent
        assert httpx.get(f"{address}/healthz").json()["status"] == "ok"
        for _ in range(200):
            if house.view_of("washer")["start_at"]:
                break
            time.sleep(0.1)
    assert house.view_of("washer")["start_at"] and house.scheduler.last_result == "ok"
    assert len(emhass.sent) == 1 and emhass.asked_verbatim() == []


@pytest.mark.parametrize("waited, has", [(0, 90), (40, 50), (80, None)])
def test_waiting_for_a_cycle_counts(tmp_path, monkeypatch, waited, has):
    """It comes off the time for the machines, not on top of it."""
    house, emhass, web = the_house(tmp_path)
    config, run, had = emhass.config, house.scheduler._run, []

    async def after_a_while():
        house.now += timedelta(seconds=waited)
        return await config()

    async def seen(*args, **how):
        had.append(house.scheduler._has_s)
        return await run(*args, **how)

    emhass.config = after_a_while
    monkeypatch.setattr(house.scheduler, "_run", seen)
    assert ask(web, request(house)).status_code == 200
    assert had == ([has] if has else [])
    assert len(emhass.asked_verbatim()) == (not has)
    house.scheduler.caller.called(None, None, SEVEN, house.anchor())
    house.cycle()
    assert had[-1] == 60  # one of flexd's own does not keep it waiting for long
