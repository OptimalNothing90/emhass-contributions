"""Entry point: read the settings, wire the parts, run HTTP, MQTT and the cycle."""

import asyncio
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from flexd.access import AccessGuard
from flexd.actions import Actions
from flexd.aggregator import PowerGroup
from flexd.cars import EVCC
from flexd.config import (
    FALLBACK,
    FlexdConfig,
    agree_with_emhass,
    emhass_values,
    load_config,
    secret,
    settings,
)
from flexd.caller import Caller
from flexd.devices import DeviceManager
from flexd.emhass_driver import EmhassDriver
from flexd.household import Exceptions
from flexd.learned import Learned
from flexd.links import Links
from flexd.models import FORCED, utcnow
from flexd.joint import JointPlanner, Schedule
from flexd.plan_view import PlanView
from flexd.registry import Registry
from flexd.runtime_params import RuntimeParamsProvider
from flexd.scheduler import Scheduler
from flexd.standing import StandingManager
from flexd.storage import read_json, write_json
from flexd.transports import mcp_server
from flexd.transports.evcc_optimizer import EvccState, create_evcc_router
from flexd.transports.emhass_door import create_door, leads_by
from flexd.transports.mqtt_bridge import MqttLink
from flexd.transports.page import add_page
from flexd.transports.rest_api import create_app

log = logging.getLogger("flexd")

EMHASS_TRIES, EMHASS_RETRY_S = 15, 2.0
SETTINGS_PAUSE_S = 600.0  # EMHASS is there: how often its settings are looked at
CLOCK_IS_SET = datetime(2026, 1, 1, tzinfo=UTC)
DEFAULT_CONFIG = Path("/config/flexd.yaml")


async def ask_emhass(cfg: FlexdConfig, driver: EmhassDriver) -> None:
    """Settle what both sides must agree on. Both containers may be starting, so flexd
    waits a little when it depends on the answer; later starts know the last one."""
    memory = cfg.data_dir / "emhass.json"
    known = read_json(memory, dict)
    waits = None in (cfg.timestep_min, cfg.ts_round) and known is None
    answer = await driver.config()
    for _ in range(EMHASS_TRIES if waits else 0):
        if answer is not None or driver.token_problem:
            break
        await asyncio.sleep(EMHASS_RETRY_S)
        answer = await driver.config()
    agree_with_emhass(cfg, answer or known)
    if answer:
        _remember(memory, answer)


def _remember(memory: Path, answer: dict) -> None:
    """For a start without EMHASS."""
    shared = {k: answer.get(k) for k in ("optimization_time_step", "method_ts_round")}
    write_json(memory, shared, needed=False)


async def emhass_differs(
    cfg: FlexdConfig,
    driver: EmhassDriver,
    read_again: Callable[[], FlexdConfig],
    pause_s: float = 60.0,
) -> None:
    """Ends when flexd has to start again with what EMHASS says now: it was away when flexd
    started, or its settings have changed since. What the user gave stays."""
    open_ones = [n for n in FALLBACK if cfg._origins.get(n) in ("default", "EMHASS")]
    while True:
        await asyncio.sleep(pause_s)
        answer = await driver.config()
        if not answer:
            continue
        pause_s = SETTINGS_PAUSE_S
        try:
            said = emhass_values(answer)
            if all(said[n] in (None, getattr(cfg, n)) for n in open_ones):
                continue
            agree_with_emhass(read_again(), answer)  # or the new start would fail
        except ValueError as exc:
            log.error("flexd cannot work with EMHASS's settings: %s", exc)
            continue
        _remember(cfg.data_dir / "emhass.json", answer)
        return


async def wait_for_the_clock() -> None:
    """A small computer without a clock of its own starts in 1970, until it has asked the
    network. By that time every stored day would be thrown away."""
    while utcnow() < CLOCK_IS_SET:
        log.warning("the clock says %s; waiting until it is set", utcnow())
        await asyncio.sleep(5)


class Flexd:
    """All parts of a running flexd, wired. `cfg` has been settled with EMHASS."""

    def __init__(self, cfg: FlexdConfig, driver: EmhassDriver):
        self.cfg, self.driver = cfg, driver
        mqtt = cfg.mqtt.enabled
        step = timedelta(minutes=cfg.timestep_min)
        registry = Registry(
            cfg.data_dir / "demands.json",
            max_demands=cfg.max_demands,
            save_debounce_s=cfg.save_debounce_s,
        )
        view = PlanView(
            cfg.data_dir / "adopted_plan.json",
            stale_after=step * cfg.stale_after_cycles,
            timestep=step,
        )
        standing = StandingManager(
            cfg.standing_demands,
            ledger_path=cfg.data_dir / "standing_ledger.json",
            tz=cfg.timezone,
            registry=registry,
            timestep_min=cfg.timestep_min,
        )
        planner = JointPlanner(
            driver=driver,
            step=step,
            horizon_steps=cfg.horizon_steps,
            groups=tuple(
                PowerGroup(
                    g.id,
                    g.max_power_w,
                    # what a car gets at once is a demand of its own, on the same line
                    frozenset(g.members)
                    | {m + FORCED for m in g.members if not m.startswith(f"{EVCC}-")},
                    g.one_at_a_time,
                )
                for g in cfg.power_groups
            ),
            min_saving=cfg.min_saving,
            worth_waiting=cfg.worth_waiting,
            schedule=Schedule.from_json(view.schedule),
        )
        provider = cfg.runtime_params_provider and RuntimeParamsProvider(
            cfg.runtime_params_provider,
            horizon_steps=cfg.horizon_steps,
            fixed_loads=cfg.fixed_loads,
            batteries=cfg.extra_runtime_params.get("number_of_batteries"),
        )
        self.scheduler = Scheduler(
            registry=registry,
            driver=driver,
            view=view,
            standing=standing,
            timestep_min=cfg.timestep_min,
            horizon_steps=cfg.horizon_steps,
            extra_runtime_params=cfg.extra_runtime_params,
            runtime_params_provider=provider,
            crumb_path=cfg.data_dir / "last_cycle.json",
            ts_round=cfg.ts_round,
            cycle_offset_s=cfg.cycle_offset_s,
            fixed_loads=cfg.fixed_loads,
            solve_without_demands=cfg.solve_without_demands,
            joint=planner,
            planning_budget_s=cfg.planning_budget_s,
            caller=Caller(cfg.data_dir / "caller.json", cfg.timestep_min),
            # without MQTT there is nobody to deliver to, and nothing must queue up
            on_cycle_end=self._publish if mqtt else None,
            on_demand_off=self._publish_off if mqtt else None,
        )
        self.actions = Actions(
            registry=registry,
            view=view,
            scheduler=self.scheduler,
            driver=driver,
            standing=standing,
            devices=DeviceManager(
                cfg.devices,
                tz=cfg.timezone,
                registry=registry,
                path=cfg.data_dir / "devices.json",
                reserved={d.id for d in cfg.standing_demands},
                deadline_rules=cfg.deadline_rules,
                at_home=cfg.at_home,
                planner=planner,
                on_change=self.scheduler.notify_change,
                learned=Learned(cfg.data_dir / "learned.json"),
                exceptions=Exceptions(cfg.data_dir / "exceptions.json"),
                language=cfg.language,
                choices_path=cfg.data_dir / "next_programs.json",
                numbers_path=cfg.data_dir / "program_numbers.json",
            ),
            settings=settings(cfg),
            meters_path=cfg.data_dir / "meters.json",
            fixed_loads=cfg.fixed_load_names,
            default_ttl_s=cfg.default_ttl_s,
            links=Links(cfg.data_dir / "links.json"),
            currency=cfg.currency,
        )
        self.scheduler.on_adopted = self.actions.adopted
        self.actions.devices.loads = self.actions.loads
        self.actions.device_view.plan_holds = lambda now: (
            view.usable_until if view.usable(now) else None
        )
        self.mqtt = MqttLink(
            cfg.mqtt, self.actions, published_path=cfg.data_dir / "mqtt_devices.json"
        )
        self.actions.devices.on_shown = self.mqtt.soon

    def web_app(self) -> FastAPI:
        cfg = self.cfg
        app = create_app(self.actions, **mcp_server.http_parts(self.actions))
        add_page(app)
        app.include_router(create_door(self.scheduler, self.driver, leads_by(cfg)))
        if cfg.evcc_optimizer.enabled:
            log.info("evcc optimizer endpoint on: POST /optimize/charge-schedule")
            horizon = timedelta(minutes=cfg.timestep_min * cfg.horizon_steps)
            evcc = EvccState(cfg.evcc_optimizer.evcc_url)
            app.include_router(
                create_evcc_router(self.actions, horizon=horizon, evcc=evcc)
            )
        app.add_middleware(
            AccessGuard,
            token=secret(cfg.api_token),
            emhass_token=secret(cfg.emhass_token),
            token_for_reads=cfg.api_token_for_reads,
            allowed_hosts=tuple(cfg.allowed_hosts),
            links=self.actions.links,
        )
        return app

    async def watch_meters(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await asyncio.to_thread(self.actions.tick)
                await self.mqtt.send_messages()
            except Exception:
                log.exception("reading the meters failed; going on")

    # the bridge needs the actions, which need the scheduler, which publishes there
    async def _publish(self, *cycle) -> None:
        await self.mqtt.publish(*cycle)

    async def _publish_off(self, demand_id: str) -> None:
        await self.mqtt.publish_off(demand_id)


async def run() -> None:
    while await _run_once():
        log.warning("EMHASS names other settings now; flexd starts again with them")


async def _run_once() -> bool:
    """From the settings to the end. True: start again."""
    path = os.environ.get("FLEXD_CONFIG")
    if path is None and DEFAULT_CONFIG.is_file():
        path = DEFAULT_CONFIG
    try:
        cfg = load_config(path)
        logging.basicConfig(level=cfg.log_level)
        if cfg.log_level.upper() != "DEBUG":  # it logs whole addresses, keys included
            logging.getLogger("httpx").setLevel(logging.WARNING)
        await wait_for_the_clock()
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        driver = EmhassDriver(cfg.emhass_url, token=secret(cfg.emhass_token))
        await ask_emhass(cfg, driver)
        flexd = Flexd(cfg, driver)
    except ValueError as exc:  # pydantic's errors are some too
        raise SystemExit(f"flexd: invalid configuration: {exc}")
    log.info(
        "settings: %s",
        ", ".join(
            f"{s['name']}={s['value']} ({s['origin']})"
            for s in flexd.actions.settings
            if not isinstance(s["value"], list)
        ),
    )
    flexd.scheduler.bind_loop(asyncio.get_running_loop())  # before REST can notify it
    server = uvicorn.Server(
        uvicorn.Config(
            flexd.web_app(),
            host="0.0.0.0",
            port=cfg.port,
            # who calls is who is connected, not what a header says (evcc's address)
            proxy_headers=False,
            log_level=cfg.log_level.lower(),
            # somebody may be waiting for a plan; Docker gives flexd ten seconds to end
            timeout_graceful_shutdown=5,
            # clients poll every few seconds, and the log is on the disk
            access_log=cfg.log_level.upper() == "DEBUG",
        )
    )
    work = [server.serve(), flexd.scheduler.run_forever(), flexd.watch_meters()]
    if cfg.mqtt.enabled:
        work.append(flexd.mqtt.run())
    web, *_ = parts = [asyncio.create_task(part) for part in work]
    watch = asyncio.create_task(emhass_differs(cfg, driver, lambda: load_config(path)))
    try:
        await asyncio.wait({*parts, watch}, return_when=asyncio.FIRST_COMPLETED)
        if not web.done() and watch.done():
            watch.result()  # or what it failed with
            server.should_exit = True
            await web
            return True
        # The web server ends when flexd is told to stop. As the only process of a container
        # flexd gets no second signal, so the rest has to end with it.
        ended, _ = await asyncio.wait(parts, return_when=asyncio.FIRST_COMPLETED)
        for part in ended:
            part.result()  # or what it failed with
        return False
    finally:
        for task in (*parts, watch):
            task.cancel()
        # all of them, to the end: MQTT says goodbye
        await asyncio.gather(*parts, watch, return_exceptions=True)
        await flexd.scheduler.stop()  # or it goes on beside the next one
        # a refresh inside the debounce window must reach the disk
        flexd.actions.registry.close()


def cli() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    cli()
