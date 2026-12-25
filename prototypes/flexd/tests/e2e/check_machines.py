"""Three machines against the EMHASS of the compose bundle (release gate, not pytest).

First over flexd's API, now: announced together, each gets its own time within the power
limit; one is set, one runs, one is cancelled. Then flexd's own planner in this process
takes three machines through a July day in quarter hours. EMHASS solves on its own clock,
so only the timestamps of its answers are moved to that day.

Usage (from prototypes/flexd, with flexd and its dev extras installed):
  python tests/e2e/check_machines.py FLEXD_URL EMHASS_URL EMHASS_TOKEN
"""

import json
import random
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2]))

from flexd.emhass_driver import EmhassDriver  # noqa: E402
from tests.house import ECO, SEVEN, STEP, House, Solver, device  # noqa: E402

MACHINES = ("dishwasher", "dryer", "washer")


def call(url: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    with urllib.request.urlopen(
        urllib.request.Request(url, data, headers), timeout=120
    ) as resp:
        return json.loads(resp.read())


def times(flexd: str) -> dict[str, tuple[datetime, datetime]]:
    needs = [n for n in call(f"{flexd}/api/v1/needs") if n.get("device")]
    for need in needs:
        assert need["start_at"], f"{need['device']} has no time: {need['reason']}"
    return {
        n["device"]: tuple(map(datetime.fromisoformat, (n["start_at"], n["ready_at"])))
        for n in needs
    }


def cycle(flexd: str) -> None:
    result = call(f"{flexd}/api/v1/cycle", {})
    assert result["result"] == "ok", result


def now(flexd: str) -> None:
    ready = (datetime.now().astimezone() + timedelta(hours=8)).isoformat()
    for name in MACHINES:
        body = {"source": "e2e", "ready_by": ready}
        call(f"{flexd}/api/v1/devices/{name}/announce", body)
    cycle(flexd)
    runs = times(flexd)
    print("three machines:", {n: f"{a:%H:%M}-{b:%H:%M}" for n, (a, b) in runs.items()})
    assert set(runs) == set(MACHINES)
    assert all(end <= datetime.fromisoformat(ready) for _, end in runs.values())
    # the group takes the washer or the dryer, not both
    (a, b), (c, d) = runs["washer"], runs["dryer"]
    assert b <= c or d <= a, "washer and dryer together pass the limit of the group"
    records = call(f"{flexd}/api/v1/plan")["plan"]
    energy = [
        sum(r[f"P_deferrable{k}"] for r in records) / 2 for k in range(len(MACHINES))
    ]
    print("their energy in the adopted plan (Wh):", [round(e) for e in energy])

    needs = f"{flexd}/api/v1/needs"
    call(f"{needs}/washer/set", {"start": runs["washer"][0].isoformat()})
    call(f"{needs}/dryer/running", {"source": "e2e"})
    call(f"{needs}/dishwasher/cancel", {})
    cycle(flexd)
    after = times(flexd)
    print("then:", {n: f"{a:%H:%M}-{b:%H:%M}" for n, (a, b) in after.items()})
    assert set(after) == {"washer", "dryer"} and after["washer"] == runs["washer"]
    for name in after:
        call(f"{needs}/{name}/done", {})

    devices = f"{flexd}/api/v1/devices"
    call(f"{devices}/washer/announce", {"source": "e2e", "ready_by": ready})
    chain = {"source": "e2e", "ready_by": ready, "after": "washer"}
    call(f"{devices}/dryer/announce", chain)
    cycle(flexd)
    runs = times(flexd)
    print("chain:", {n: f"{a:%H:%M}-{b:%H:%M}" for n, (a, b) in runs.items()})
    assert runs["dryer"][0] >= runs["washer"][1] + timedelta(minutes=15)
    for name in runs:
        call(f"{needs}/{name}/cancel", {})


class OnAnotherDay(EmhassDriver):
    """The real driver; the records it returns begin at the house's step."""

    house: House

    def _moved(self, records: list[dict]) -> list[dict]:
        for i, rec in enumerate(records):
            rec["timestamp"] = (self.house.anchor() + i * STEP).isoformat()
        return records

    async def dry_run(self, runtimeparams, *, timeout_s):
        return self._moved(await super().dry_run(runtimeparams, timeout_s=timeout_s))

    async def run_cycle(self, runtimeparams, last_generated_at=None):
        plan = await super().run_cycle(runtimeparams, last_generated_at)
        return plan | {"plan": self._moved(plan["plan"])}


def day(emhass: str, token: str) -> None:
    machines = [
        device("washer", [2000, 400, 200, 500], quiet=["12:00-13:00"]),
        device("dryer", [900] * 6),
        device("dishwasher", ECO),
    ]
    group = {"id": "cellar", "max_power_w": 2200, "members": ["washer", "dryer"]}
    with tempfile.TemporaryDirectory() as tmp:
        extra = {"optimization_time_step": 15, "set_use_pv": True}
        house = House(Path(tmp), machines, power_groups=[group])
        house.driver = OnAnotherDay(emhass, token=token)
        house.driver.house, house.noise = house, random.Random(4)
        house.extra = extra
        house.restart()
        house.announce(*MACHINES, ready_by="17:00")
        shown, started, changes, began = {}, {}, 0, time.monotonic()
        steps = 0
        while len(started) < 3 and steps < 40:
            house.now = SEVEN + steps * STEP + timedelta(seconds=5)
            steps += 1
            result = house.cycle()
            assert result == "ok", (house.now, result, house.scheduler.last_reason)
            waiting = sorted(set(MACHINES) - set(started))
            before = dict(shown)
            for name in waiting:
                at = house.start(name)
                assert at, (house.now, house.view_of(name)["reason"])
                shown[name] = at
                if at <= house.now:
                    started[name] = at
                    house.report("running", name, source="e2e")
            changes += any(
                n in before and abs(shown[n] - before[n]) >= STEP for n in waiting
            )
        print(
            f"a day in {steps} cycles, {time.monotonic() - began:.0f} s:",
            {n: f"{at:%H:%M}" for n, at in sorted(started.items())},
            f"another schedule {changes} times",
        )
        assert set(started) == set(MACHINES) and changes <= 3
        for need in house.actions.list_needs(ended=True):
            assert not need["misses_ready_by"], need
        assert isinstance(house.solver, Solver) and not house.solver.payloads


if __name__ == "__main__":
    flexd_url, emhass_url, emhass_token = sys.argv[1:]
    if flexd_url != "-":
        now(flexd_url)
    day(emhass_url, emhass_token)
