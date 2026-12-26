"""An announcement that waits for its time (`wait_s`), after something went wrong."""

import time

import httpx
import pytest

from flexd.runtime_params import StaleInputs
from tests.house import House, served

WASHER = {"type": "washing-machine", "id": "washer"}


async def stale(now, first_step_start):
    raise StaleInputs("the forecast document is 40 min old")


def announced(house, address, name="washer"):
    path = f"{address}/api/v1/devices/{name}/announce"
    begun = time.monotonic()
    body = {"source": "test", "wait_s": 20}
    answer = httpx.post(path, json=body, timeout=30).json()
    return answer, time.monotonic() - begun


@pytest.mark.parametrize("before", [False, True])
def test_it_waits_for_the_next_plan_when_the_last_one_failed(tmp_path, before):
    """As seen in a house: the forecasts were too old for a while, and are not any more."""
    house = House(tmp_path, [WASHER, {"type": "dishwasher"}])
    if before:  # the need was there when it failed
        house.announce("washer")
    fetch = house.fetch

    house.fetch = stale
    house.announce("dishwasher")
    assert house.cycle() == "stale_inputs"
    house.fetch = fetch
    with served(house) as address:
        need, _ = announced(house, address)
    assert need["start_at"], need["reason"]
    assert need["phase"] in ("suggested", "now")


def test_a_reason_that_is_new_is_an_answer(tmp_path):
    """It is still broken: the answer comes with the reason after one try, not after 20 s."""
    house = House(tmp_path, [WASHER])

    house.fetch = stale
    house.announce("washer")
    house.cycle()
    with served(house) as address:
        need, took = announced(house, address)
    assert need["phase"] == "no-time" and "40 min old" in need["reason"]
    assert took < 10
