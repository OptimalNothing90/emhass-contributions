"""The pictures in docs/page.md: `python -m tests.screenshots` in prototypes/flexd, with the
`browser` extra installed. An invented house on an invented day."""

import tempfile
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import sync_playwright

from tests.house import SEVEN, charge_point, evcc_house, evcc_says, fixed_load, served

OUT = Path(__file__).parents[1] / "docs" / "images"


def main() -> None:
    evcc_says(
        pytest.MonkeyPatch(),
        charge_point(vehicleTitle="Blue car", charging=True, chargePower=11040),
        charge_point(title="Carport", vehicleTitle="", connected=False),
    )
    house, request = evcc_house(
        Path(tempfile.mkdtemp()),
        [{"type": "dishwasher", "name": "Dishwasher"}],
        now=SEVEN + timedelta(minutes=2),
        fixed_load_names=["Heat pump"],
        **fixed_load(first=28),
    )
    house.solver.battery = True
    for kind, name, quiet in (
        ("washing-machine", "Washing machine", []),
        ("dryer", "Dryer", ["22:00-06:00"]),
    ):
        wanted = {"type": kind, "name": name, "quiet": quiet}
        house.actions.save_device(kind, wanted)
    by_hand = {"max_w": 3700, "min_w": 1400, "not_before": "12:00", "ready_by": "16:00"}
    house.actions.plan_car("red-car", name="Red car", energy_wh=18000, **by_hand)
    house.announce("dishwasher", "washing-machine")
    house.cycle()
    house.report("set", "washing-machine", start=house.start("dishwasher").isoformat())
    house.cycle()
    OUT.mkdir(exist_ok=True)
    with served(house) as address, sync_playwright() as p:
        httpx.post(f"{address}/optimize/charge-schedule", json=request, timeout=60)
        browser = p.chromium.launch(channel="chrome")
        wide = "today", "house", "machines"
        for view, width in (*((v, 1000) for v in wide), ("health", 390), ("wall", 800)):
            if view == "wall":
                house.report("running", "washing-machine", source="page")
                house.report("done", "washing-machine")
            page = browser.new_page(
                locale="en", viewport={"width": width, "height": 600}
            )
            place = view
            if view == "wall":
                place = f"key={house.actions.make_link('wall', 'kitchen')['key']}"
            page.goto(f"{address}/#{place}")
            page.locator("main > *").first.wait_for()
            page.screenshot(path=OUT / f"page-{view}.png", full_page=True)
        browser.close()


if __name__ == "__main__":
    main()
