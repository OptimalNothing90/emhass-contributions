"""M1: flexd through MCP, asked with the SDK's own client."""

import asyncio
import json
import re
import socket
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import httpx2
import pytest
import uvicorn
from mcp import StdioServerParameters
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from flexd.main import Flexd
from flexd.transports.mcp_server import GUIDE, create_mcp, in_words
from tests.house import ECO, House, device
from tests.test_joint import local

DOCS = Path(__file__).parents[1] / "docs"
TOKEN = "unit-test-token-of-a-house"
WRITES = {"name_program", "plan_car", "announce", "go_first", "take_time", "report"}
WRITES |= {"save_device", "exception", "undo"}
REMOVES = {"cancel", "remove_device"}
READS = {"recommend", "overview", "explain", "what_if", "choices"}


class Agent:
    """An MCP client that reads answers as an agent does: as text."""

    def __init__(self, client: Client):
        self.client = client

    async def __call__(self, tool: str, **arguments):
        result = await self.client.call_tool(tool, arguments)
        (content,) = result.content
        if result.is_error:
            raise AssertionError(content.text)
        try:
            return json.loads(content.text)
        except ValueError:
            return content.text

    async def refused(self, tool: str, **arguments) -> str:
        result = await self.client.call_tool(tool, arguments)
        assert result.is_error, result.content
        return result.content[0].text


@asynccontextmanager
async def household(tmp_path):
    """One machine from flexd.yaml, and an agent that knows nothing else."""
    house = House(tmp_path, [device("washer", ECO)])
    async with Client(create_mcp(house.actions)) as client:
        yield house, Agent(client)


# -- what an agent is told -------------------------------------------------------------------


async def test_few_tools_and_each_says_whether_it_changes_something(tmp_path):
    async with household(tmp_path) as (_, ask):
        tools = (await ask.client.list_tools()).tools
        assert {t.name for t in tools} == READS | WRITES | REMOVES
        for t in tools:
            assert t.annotations.read_only_hint == (t.name in READS)
            assert bool(t.annotations.destructive_hint) == (t.name in REMOVES)
        listed = [
            t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools
        ]
        # characters keep the test free of a tokenizer; 7,000 were 1,890 of o200k_base
        assert len(json.dumps(listed)) < 12600
        assert "switch nothing" in ask.client.instructions


async def test_the_guide_is_written_once(tmp_path):
    async with household(tmp_path) as (_, ask):
        (resource,) = (await ask.client.list_resources()).resources
        read = await ask.client.read_resource(resource.uri)
        assert read.contents[0].text == GUIDE
        agents = (DOCS / "clients/agents.md").read_text("utf-8")
        assert agents.startswith(
            GUIDE
        ), "docs/clients/agents.md has to begin with guide.md"


def test_times_in_words():
    now = local(7)
    assert in_words(local(10, 10).isoformat(), now).endswith("(in 3 h 10 min)")
    assert in_words(local(7, 0).isoformat(), now).endswith("(now)")
    assert in_words(local(6, 45).isoformat(), now).endswith("(15 min ago)")
    assert in_words(local(8, 0, day=7).isoformat(), now).endswith("(in 1 d 1 h)")


# -- a day with an agent -----------------------------------------------------------------------


async def test_from_an_empty_house_to_a_running_machine(tmp_path):
    house = House(tmp_path, [])
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        assert "save_device" in (await ask("overview"))["next"]
        added = await ask("save_device", id="dishwasher", type="dishwasher")
        assert added["added"]["default_program"] == "eco"
        assert added["added"]["programs"][0] == {
            "id": "eco",
            "duration_min": 240,
            "energy_wh": 955,
            "estimate": True,
        }
        need = await ask("announce", device="dishwasher", ready_by="17:00")
        assert need["state"] == "open" and need["estimate"]
        assert re.search(r"\(in \d+ h( \d+ min)?\)$", need["start"])
        taken = await ask("take_time", device="dishwasher", start="10:00")
        assert taken["start"].startswith("2026-07-06T10:00:00+02:00")
        house.at(10, 1)
        run = await ask("report", device="dishwasher", state="running")
        assert run["state"] == "running" and "latest_start" not in run
        assert (await ask("report", device="dishwasher", state="done"))[
            "state"
        ] == "done"
        # what an agent saved is there after a restart
        house.restart()
        assert [d["id"] for d in house.actions.list_devices()] == ["dishwasher"]


async def test_announcing_waits_for_the_time_and_solves_once(tmp_path):
    async with household(tmp_path) as (house, ask):
        need = await ask("announce", device="washer", ready_by="17:00")
        assert need["start"].startswith("2026-07-06T1")
        assert len(house.driver.live) == 1
        again = await ask("announce", device="washer", ready_by="17:00")
        assert again["start"] == need["start"] and "nothing was" in again["note"]
        again = await ask("announce", device="washer", ready_by="12:00")
        assert again["ready"] < "2026-07-06T12:01" and "changed" in again["note"]


async def test_two_loads_at_once_share_a_solve(tmp_path):
    """And the first answer is not lost because the second machine came in between."""
    house = House(tmp_path, [device(n, ECO) for n in ("washer", "dryer")])
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        first, second = await asyncio.gather(
            ask("announce", device="washer", ready_by="17:00"),
            ask("announce", device="dryer", ready_by="17:00"),
        )
        assert first["start"] and second["start"]
        assert len(house.driver.live) == 1
        await ask("announce", device="washer")  # known already: nothing to solve
        assert len(house.driver.live) == 1


async def test_a_change_in_between_costs_no_answer(tmp_path):
    house = House(tmp_path, [device(n, ECO) for n in ("washer", "dryer")])

    def dryer_too():
        house.solver.meanwhile = None
        house.announce("dryer", ready_by="17:00")

    house.solver.meanwhile = dryer_too
    async with Client(create_mcp(house.actions)) as client:
        need = await Agent(client)("announce", device="washer", ready_by="17:00")
    assert need["start"] and house.start("dryer")


async def test_the_others_are_told_when_somebody_decides(tmp_path):
    """The newcomer's question: I'd rather start the dryer at eleven. Does the dishwasher
    stay where it is?"""
    names = ("washer", "dryer")
    group = {"id": "cellar", "max_power_w": 2500, "members": list(names)}
    house = House(tmp_path, [device(n, ECO) for n in names], power_groups=[group])
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        for name in names:
            await ask("announce", device=name, ready_by="17:00")
        washer = house.start("washer")
        taken = await ask("take_time", device="dryer", start=washer.isoformat())
        told = taken["other_starts"]["washer"]
        assert told.startswith(house.start("washer").isoformat(timespec="seconds"))
        assert f"was {washer.isoformat(timespec='seconds')}" in told
        solved = len(house.driver.live)
        # taken as suggested: nothing moves, nothing is solved, and it is said
        now = house.start("washer").isoformat(timespec="seconds")
        assert "other_starts" not in await ask("take_time", device="washer", start=now)
        assert len(house.driver.live) == solved


async def test_another_type_brings_its_own_programs(tmp_path):
    async with household(tmp_path) as (_, ask):
        await ask("save_device", id="m", type="dishwasher", name="Machine")
        changed = (await ask("save_device", id="m", type="dryer"))["changed"]
        assert (changed["name"], changed["default_program"]) == ("Machine", "cupboard")
        own = [{"id": "mine", "energy_wh": 900, "duration_min": 60}]
        changed = (await ask("save_device", id="m", programs=own))["changed"]
        assert changed["default_program"] == "mine" and changed["type"] == "dryer"
        # naming the type once more takes nothing away
        changed = await ask("save_device", id="m", type="dryer", name="Cellar")
        assert [p["id"] for p in changed["changed"]["programs"]] == ["mine"]


async def test_a_mistyped_argument_is_refused(tmp_path):
    async with household(tmp_path) as (house, ask):
        said = await ask.refused("announce", device="washer", not_befor="13:00")
        assert "not_befor" in said
        assert house.actions.list_needs() == []


async def test_a_small_shift_waits_for_the_others_too(tmp_path):
    """Ten minutes later is the same step; the other machine is planned anew all the
    same before anybody is told its time."""
    names = ("washer", "dryer")
    house = House(tmp_path, [device(n, ECO) for n in names])
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        for name in names:
            await ask("announce", device=name, ready_by="17:00")
        solved = len(house.driver.live)
        later = (house.start("dryer") + timedelta(minutes=10)).isoformat()
        taken = await ask("take_time", device="dryer", start=later)
        assert len(house.driver.live) == solved + 1
        assert taken["other_starts"]["washer"].endswith("(unchanged)")


async def test_the_answer_is_about_the_run_that_was_announced(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])

    def somebody_else():
        house.solver.meanwhile = None
        house.report("cancel", "washer")
        house.announce("washer", ready_by="12:00")

    house.solver.meanwhile = somebody_else
    async with Client(create_mcp(house.actions)) as client:
        need = await Agent(client)("announce", device="washer", ready_by="17:00")
    assert need["state"] == "cancelled" and "T17:00" in need["ready_by"]


async def test_explain_starts_no_solve(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    house.announce("washer", ready_by="17:00")
    async with Client(create_mcp(house.actions, wait_s=0.1)) as client:
        found = await Agent(client)("explain", device="washer")
    assert found["reason"] == "planning" and house.driver.live == []


def test_explain_reckons_with_the_run_where_the_plan_has_it(tmp_path):
    """Taken at another time, or late in its step: the house without the run stays the
    same, and no sun appears that is not there."""
    house = House(tmp_path, [device("washer", ECO)])
    house.extra = {"pv_power_forecast": [0.0] * 96}
    house.announce("washer", ready_by="17:00")
    house.cycle()
    start = house.start("washer")
    whole = house.actions.explain("washer")["costs"]["planned"]
    house.now = start + timedelta(minutes=2)
    house.cycle()
    house.now = start + timedelta(minutes=6, microseconds=100)  # "now" is this moment
    late = house.actions.explain("washer")["costs"]
    assert "sun_share" not in late["planned"]
    assert late["planned"]["cost"] == pytest.approx(whole["cost"], abs=0.01)
    house.report("set", "washer", start=(start + timedelta(hours=1)).isoformat())
    moved = house.actions.explain("washer")["costs"]["planned"]
    assert "sun_share" not in moved and moved["cost"] >= whole["cost"] - 0.001
    house.report("running", "washer", source="home")
    assert house.actions.explain("washer")["costs"] == {}  # nothing left to choose


async def test_a_reason_carries_no_token(tmp_path):
    from flexd.config import RuntimeParamsProviderConfig
    from flexd.runtime_params import RuntimeParamsProvider

    url = "http://127.0.0.1:9/data?token=hidden-1"
    house = House(tmp_path, [device("washer", ECO)])
    house.scheduler._provider = RuntimeParamsProvider(
        RuntimeParamsProviderConfig(url=url), horizon_steps=96
    )
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        need = await ask("announce", device="washer", ready_by="17:00")
        seen = json.dumps([need, await ask("overview")])
    assert "127.0.0.1:9/data" in seen and "hidden" not in seen


async def test_a_plan_that_takes_too_long_is_not_waited_for(tmp_path):
    house = House(tmp_path, [device("washer", ECO)])
    solve = house.driver.dry_run

    async def slow(payload, *, timeout_s):
        await asyncio.sleep(0.3)
        return await solve(payload, timeout_s=timeout_s)

    house.driver.dry_run = slow
    async with Client(create_mcp(house.actions, wait_s=0.05)) as client:
        ask = Agent(client)
        need = await ask("announce", device="washer", ready_by="17:00")
        assert need["reason"] == "planning" and "in a minute" in need["next"]
        await asyncio.sleep(1.2)  # it went on
        (washer,) = (await ask("overview"))["devices"]
        assert washer["need"]["start"]


async def test_too_late_to_be_ready(tmp_path):
    async with household(tmp_path) as (_, ask):
        need = await ask("announce", device="washer", ready_by="08:00")
        assert need["state"] == "missed" and "start" not in need
        assert "started now it would be ready at" in need["reason"]
        assert "later ready_by" in need["next"]


async def test_explain_names_cost_sun_and_limits(tmp_path):
    names = ["washer", "dryer"]
    house = House(
        tmp_path,
        [device(n, ECO) for n in names],
        power_groups=[{"id": "cellar", "max_power_w": 3000, "members": names}],
    )
    async with Client(create_mcp(house.actions)) as client:
        ask = Agent(client)
        assert "announce it first" in await ask.refused("explain", device="washer")
        await ask("announce", device="washer", ready_by="17:00")
        found = await ask("explain", device="washer")
    # the audit's numbers, found by trying every start
    assert found["costs"]["planned"]["cost"] == pytest.approx(0.105, abs=0.001)
    assert found["costs"]["now"]["cost"] == pytest.approx(0.443, abs=0.001)
    hours = found["costs"]["by_start"]
    assert list(hours)[0] == "2026-07-06T08:00:00+02:00" and len(hours) == 8
    assert min(hours.values()) >= found["costs"]["planned"]["cost"] - 0.001
    said = " / ".join(found["because"])
    assert "costs about 0.10" in said or "costs about 0.11" in said
    assert (
        "100% of its energy is sun" in said
        and "limit cellar (3000 W) with dryer" in said
    )


# -- errors that name the way out ------------------------------------------------------------


async def test_refusals_name_what_would_work(tmp_path):
    async with household(tmp_path) as (_, ask):
        assert "known: washer" in await ask.refused("announce", device="dishwasher")
        assert "it has: default" in await ask.refused(
            "announce", device="washer", program="x"
        )
        assert "HH:MM" in await ask.refused(
            "announce", device="washer", ready_by="soon"
        )
        assert "flexd.yaml" in await ask.refused("save_device", id="washer", name="x")
        assert "flexd.yaml" in await ask.refused("remove_device", device="washer")
        refused = await ask.refused("save_device", id="dryer", quiet=["night"])
        assert "window must look like" in refused
        refused = await ask.refused("save_device", id="dryer")
        assert "give at least one" in refused


async def test_devices_are_changed_in_part_and_removed(tmp_path):
    async with household(tmp_path) as (house, ask):
        await ask("save_device", id="dryer", type="dryer", name="Dryer")
        changed = await ask("save_device", id="dryer", quiet=["22:00-06:00"])
        assert changed["changed"]["name"] == "Dryer"
        assert changed["changed"]["quiet"] == ["22:00-06:00"]
        await ask("announce", device="dryer", ready_by="17:00")
        assert "cancel it first" in await ask.refused("remove_device", device="dryer")
        await ask("cancel", device="dryer")
        assert await ask("remove_device", device="dryer") == "dryer is removed."
        assert [d["id"] for d in house.actions.list_devices()] == ["washer"]


# -- over the network -------------------------------------------------------------------------


@pytest.fixture
def served(tmp_path, monkeypatch):
    """flexd as it runs, on a port of its own, with its token on."""
    monkeypatch.setenv("FLEXD_API_TOKEN", TOKEN)
    house = House(tmp_path, [device("washer", ECO)])
    flexd = Flexd(house.cfg, house.driver)
    flexd.actions.clock = lambda: house.now
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = uvicorn.Config(flexd.web_app(), port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join()


def over_http(url, **headers):
    http = httpx2.AsyncClient(headers=headers)
    return Client(streamable_http_client(f"{url}/mcp", http_client=http))


async def test_over_http_with_the_token(served):
    async with over_http(served, Authorization=f"Bearer {TOKEN}") as client:
        (washer,) = (await Agent(client)("overview"))["devices"]
        assert washer["id"] == "washer" and washer["read_only"]


@pytest.mark.parametrize(
    "headers, status",
    [
        ({}, 401),
        ({"Authorization": "Bearer wrong"}, 401),
        ({"Authorization": f"Bearer {TOKEN}", "Origin": "http://evil.example"}, 403),
        ({"Authorization": f"Bearer {TOKEN}", "Host": "evil.example"}, 403),
        ({"Authorization": f"Bearer {TOKEN}"}, 200),
    ],
)
async def test_the_same_guard_as_for_rest(served, headers, status):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    kinds = {"Accept": "application/json, text/event-stream"}
    async with httpx2.AsyncClient() as http:
        answer = await http.post(f"{served}/mcp", json=body, headers=headers | kinds)
    assert answer.status_code == status, answer.text


async def test_a_client_without_a_token_gets_nothing(served):
    async with httpx2.AsyncClient() as http:
        await http.get(f"{served}/healthz")  # it is there
    with pytest.raises(ExceptionGroup) as refused:
        async with over_http(served) as client:
            await client.list_tools()
    assert refused.group_contains(Exception, match="error response")


async def test_over_stdio(served):
    program = StdioServerParameters(
        command=sys.executable,
        args=["-m", "flexd.transports.mcp_stdio"],
        env={"FLEXD_URL": served, "FLEXD_API_TOKEN": TOKEN},
    )
    async with Client(program) as client:
        assert client.instructions == GUIDE
        assert {t.name for t in (await client.list_tools()).tools} >= READS
        (washer,) = (await Agent(client)("overview"))["devices"]
        assert washer["id"] == "washer"
        refused = await Agent(client).refused("announce", device="oven")
        assert "known: washer" in refused
