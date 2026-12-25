"""The pictures in docs/page.md: `python -m tests.screenshots` in prototypes/flexd, with the
`browser` extra installed. An invented house on an invented day."""

import tempfile
from datetime import timedelta
from pathlib import Path

from playwright.sync_api import sync_playwright

from tests.conftest import make_demand
from tests.house import House, fixed_load, served

OUT = Path(__file__).parents[1] / "docs" / "images"


def main() -> None:
    house = House(
        Path(tempfile.mkdtemp()),
        [{"type": "dishwasher", "name": "Dishwasher"}],
        **fixed_load(first=28),
    )
    for kind, name, quiet in (
        ("washing-machine", "Washing machine", []),
        ("dryer", "Dryer", ["22:00-06:00"]),
    ):
        wanted = {"type": kind, "name": name, "quiet": quiet}
        house.actions.save_device(kind, wanted)
    until = house.now + timedelta(hours=9)
    car = dict(energy_target_wh=9000, nominal_power_w=4000, expires_at=until)
    car = make_demand(id="car", source="evcc", deadline=until, **car)
    house.registry.upsert(car, now=house.now)
    house.announce("dishwasher", "washing-machine")
    house.cycle()
    house.report("set", "washing-machine", start=house.start("dishwasher").isoformat())
    house.cycle()
    OUT.mkdir(exist_ok=True)
    with served(house) as address, sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        for view, width in (("today", 1000), ("machines", 1000), ("health", 390)):
            page = browser.new_page(
                locale="en", viewport={"width": width, "height": 600}
            )
            page.goto(f"{address}/#{view}")
            page.locator("main > *").first.wait_for()
            page.screenshot(path=OUT / f"page-{view}.png", full_page=True)
        browser.close()


if __name__ == "__main__":
    main()
