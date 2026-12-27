"""Q1: one place for every setting, and a flexd that needs almost none."""

import asyncio
import re
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from flexd import config, main
from flexd.config import FlexdConfig, agree_with_emhass, env_name, settings
from flexd.device_types import DEVICE_TYPES
from tests.house import TZ, House
from tests.parts import load_config

FLEXD = Path(__file__).parents[1]
EMHASS = {"optimization_time_step": 15, "method_ts_round": "first"}


class Emhass:
    """An EMHASS that is starting: `answers` are what it says about its settings."""

    token_problem = None

    def __init__(self, *answers):
        self.answers = list(answers)

    async def config(self):
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def bare(tmp_path, text=""):
    file = tmp_path / "flexd.yaml"
    file.write_text(f"data_dir: {tmp_path.as_posix()}\n{text}", "utf-8")
    return config.load_config(file)


@pytest.fixture
def no_waiting(monkeypatch):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(main.asyncio, "sleep", sleep)
    return waits


# -- the least there is --------------------------------------------------------------------


def test_one_address_and_one_type_are_enough_for_a_time(tmp_path):
    house = House(tmp_path, [])
    house.cfg = bare(
        tmp_path, "emhass_url: http://emhass:5000\ndevices: [{type: dishwasher}]\n"
    )
    agree_with_emhass(house.cfg, {"optimization_time_step": 15})
    house.restart()
    house.announce("dishwasher")
    assert house.cycle() == "ok"
    view = house.view_of("dishwasher")
    assert view["start_at"] and view["estimate"]
    # 05:00 UTC is "in the morning": ready by 18:00
    assert view["ready_by"] == "2026-07-06T18:00:00+00:00"


def test_no_file_at_all(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXD_EMHASS_URL", "http://emhass:5000")
    cfg = config.load_config(None)
    assert cfg.emhass_url == "http://emhass:5000"
    agree_with_emhass(cfg, None)
    assert (cfg.timestep_min, cfg.ts_round, cfg.horizon_steps) == (30, "nearest", 48)


@pytest.mark.parametrize("kind", DEVICE_TYPES)
def test_a_type_brings_programs_and_a_name(tmp_path, kind):
    cfg = bare(tmp_path, f"devices: [{{type: {kind}}}, {{type: {kind}, id: second}}]\n")
    first, second = cfg.devices
    assert (first.id, second.id) == (kind, "second")
    assert first.default_program == DEVICE_TYPES[kind][0].id
    for program in first.programs:
        assert program.is_estimate and program.origin == "typical"
        assert timedelta(minutes=30) < program.duration <= timedelta(hours=4)
        assert 200 < program.mean_w * program.duration / timedelta(hours=1) < 2000


def test_the_demo_leaves_room_for_both_programs_all_day(tmp_path):
    demo = yaml.safe_load((FLEXD / "flexd.demo.yaml").read_text("utf-8"))
    house = House(tmp_path, demo["devices"], deadline_rules=demo["deadline_rules"])
    for hour in range(24):
        house.at(hour, 59)
        house.announce("dishwasher", program="any")
        assert house.cycle() == "ok"
        need = house.view_of("dishwasher")
        assert need["start_at"], hour
        assert {p["program"] for p in need["programs"]} == {"auto", "eco"}
        house.report("cancel", "dishwasher")


def test_a_dryer_does_not_run_at_night(tmp_path):
    house = House(tmp_path, [{"type": "dryer"}, {"type": "washing-machine"}])
    for hour, day in ((9, 6), (16, 6), (18, 6), (23, 6), (2, 7)):
        house.at(hour, day=day)
        house.announce("dryer")
        house.cycle()
        start = house.start("dryer")
        assert start, hour  # there is always room
        end = house.view_of("dryer")["ready_at"]
        assert 6 <= start.astimezone(TZ).hour < 22 and end[11:16] <= "22:00", hour
        house.report("cancel", "dryer")


@pytest.mark.parametrize("own", ["quiet", "deadline_rules"])
def test_own_times_win_over_the_type(tmp_path, own):
    """Each for itself: other rules do not open the night."""
    (dryer,) = bare(tmp_path, f"devices: [{{type: dryer, {own}: []}}]\n").devices
    assert bool(dryer.quiet) == (own != "quiet")
    assert bool(dryer.deadline_rules) == (own != "deadline_rules")


def test_own_programs_win_over_the_type(tmp_path):
    own = "programs: [{id: mine, energy_wh: 800, duration_min: 90}]"
    (device,) = bare(tmp_path, f"devices: [{{type: dryer, {own}}}]\n").devices
    assert [p.id for p in device.programs] == ["mine"]


# -- what both sides must agree on -----------------------------------------------------------


def test_step_and_rounding_come_from_emhass(tmp_path):
    cfg = bare(tmp_path)
    asyncio.run(main.ask_emhass(cfg, Emhass(EMHASS)))
    assert (cfg.timestep_min, cfg.ts_round, cfg.horizon_steps) == (15, "first", 96)
    origins = {s["name"]: s["origin"] for s in settings(cfg)}
    assert origins["timestep_min"] == origins["ts_round"] == "EMHASS"
    assert origins["data_dir"] == "file" and origins["port"] == "default"


def test_a_refused_token_does_not_hold_up_the_page(tmp_path, no_waiting):
    driver = Emhass(None)
    driver.token_problem = "refused"
    asyncio.run(main.ask_emhass(bare(tmp_path), driver))
    assert not no_waiting


def test_flexd_waits_for_an_emhass_that_is_starting(tmp_path, no_waiting):
    cfg = bare(tmp_path)
    asyncio.run(main.ask_emhass(cfg, Emhass(None, None, EMHASS)))
    assert cfg.timestep_min == 15 and len(no_waiting) == 2
    # the next start knows it, also while EMHASS is away
    cfg = bare(tmp_path)
    asyncio.run(main.ask_emhass(cfg, Emhass(None)))
    assert cfg.timestep_min == 15 and len(no_waiting) == 2


def test_an_emhass_that_never_answers_does_not_stop_flexd(tmp_path, no_waiting, caplog):
    cfg = bare(tmp_path)
    asyncio.run(main.ask_emhass(cfg, Emhass(None)))
    assert cfg.timestep_min == 30 and len(no_waiting) == main.EMHASS_TRIES
    assert "timestep_min; 30 is a guess" in caplog.text


def test_a_difference_is_named_and_the_own_value_kept(tmp_path, no_waiting, caplog):
    cfg = bare(tmp_path, "timestep_min: 30\nts_round: first\n")
    asyncio.run(main.ask_emhass(cfg, Emhass(EMHASS)))
    assert cfg.timestep_min == 30 and no_waiting == []
    assert "timestep_min is 30 here and 15 in EMHASS" in caplog.text
    assert "ts_round is" not in caplog.text


def test_a_step_flexd_cannot_work_with(tmp_path):
    with pytest.raises(ValueError, match="must divide 60"):
        agree_with_emhass(bare(tmp_path), {"optimization_time_step": 45})


def test_clock_times_without_a_timezone_are_pointed_out(tmp_path, caplog):
    agree_with_emhass(bare(tmp_path), EMHASS)
    assert "timezone" not in caplog.text
    agree_with_emhass(bare(tmp_path, "devices: [{type: dryer}]\n"), EMHASS)
    assert "timezone is not set" in caplog.text


# -- one place -----------------------------------------------------------------------------


def test_the_reference_is_the_code():
    written = (FLEXD / "docs/settings.md").read_text("utf-8")
    assert (
        written.rstrip() == config.reference().rstrip()
    ), "run `python -m flexd.config > docs/settings.md`"


def test_every_setting_says_what_it_is_for():
    listed = settings(FlexdConfig())
    assert all(s["what"] for s in listed)
    assert len({s["name"] for s in listed}) == len(listed)


def test_names_in_the_environment_stay():
    """The ones people have in their .env and compose files."""
    known = """EMHASS_URL EMHASS_TOKEN API_TOKEN API_TOKEN_FOR_READS ALLOWED_HOSTS
    TIMESTEP_MIN HORIZON_STEPS TIMEZONE DATA_DIR MQTT_ENABLED MQTT_HOST MQTT_PORT
    MQTT_USERNAME MQTT_PASSWORD MQTT_BASE_TOPIC DEFAULT_TTL_S STALE_AFTER_CYCLES
    CYCLE_OFFSET_S EVCC_OPTIMIZER_ENABLED RUNTIME_PARAMS_PATH RUNTIME_PARAMS_URL
    RUNTIME_PARAMS_MAX_AGE_S PORT LOG_LEVEL"""
    assert {f"FLEXD_{n}" for n in known.split()} <= set(config._ENV_MAP)
    assert env_name(("mqtt", "host")) == "FLEXD_MQTT_HOST"


def test_no_default_is_written_a_second_time():
    """The compose file and the example set what differs, and never repeat a default."""
    defaults = {s["name"]: s["default"] for s in settings(FlexdConfig())}
    for text in (switched_on(), (FLEXD / "flexd.yaml.example").read_text("utf-8")):
        given = yaml.safe_load(text)
        flat = {k: v for k, v in given.items() if not isinstance(v, dict)}
        flat |= {f"mqtt.{k}": v for k, v in given.get("mqtt", {}).items()}
        for name, value in flat.items():
            assert name in defaults and value != defaults[name], name


def switched_on() -> str:
    """The example with every switched-off setting in use."""
    text = (FLEXD / "flexd.yaml.example").read_text("utf-8")
    return re.sub(r"^#(?! )(?=[a-z])|^#(?=  +[-a-z])", "", text, flags=re.M)


def test_the_example_works_with_and_without_its_switched_off_parts(tmp_path):
    file = tmp_path / "flexd.yaml"
    file.write_text((FLEXD / "flexd.yaml.example").read_text("utf-8"), "utf-8")
    cfg = load_config(file)
    assert not cfg.devices  # the first machine belongs to the page
    assert not cfg.mqtt.enabled  # the first start has no broker
    everything = yaml.safe_load(switched_on())
    file.write_text(yaml.safe_dump(everything), "utf-8")
    cfg = load_config(file)
    assert [d.id for d in cfg.devices] == ["dishwasher", "washer"]
    assert cfg.power_groups and cfg.standing_demands and cfg.fixed_loads == 1


def test_settings_over_rest_hide_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXD_API_TOKEN", "a-secret-of-this-house")
    monkeypatch.setenv("FLEXD_MQTT_PASSWORD", "another-secret")
    house = House(tmp_path, [])
    answer = TestClient(main.Flexd(house.cfg, house.driver).web_app()).get(
        "/api/v1/settings"
    )
    assert "secret" not in answer.text.replace("Secrets", "")
    found = {s["name"]: s for s in answer.json()}
    assert found["api_token"]["value"] == found["mqtt.password"]["value"] == "set"
    assert found["api_token"]["origin"] == "environment"
    assert found["emhass_token"]["value"] is None
    assert found["timestep_min"] | {"what": ""} == {
        "name": "timestep_min",
        "value": 15,
        "default": None,
        "unit": "min",
        "what": "",
        "env": "FLEXD_TIMESTEP_MIN",
        "origin": "file",
    }


# -- the version before ----------------------------------------------------------------------


def test_files_of_the_version_before_are_read(tmp_path):
    """tests/fixtures/before-q1 was written by flexd as of commit 573627c."""
    for file in (FLEXD / "tests/fixtures/before-q1").iterdir():
        (tmp_path / file.name).write_bytes(file.read_bytes())
    washer = "{id: washer, programs: [{energy_wh: 800, duration_min: 90}]}"
    pool = "{id: pool, nominal_power_w: 850, daily_hours: 10, window: '07:00-19:00'}"
    house = House(tmp_path, [])
    house.cfg = bare(
        tmp_path,
        f"timezone: Europe/Berlin\ndevices: [{washer}]\nstanding_demands: [{pool}]\n",
    )
    agree_with_emhass(house.cfg, None)
    house.restart()
    assert [d.id for d in house.registry.list_active(house.now)] == ["car"]
    assert house.registry.pending_clear_ids() == ["gone"]
    view = house.view_of("washer")
    assert (view["state"], view["start_at"]) == ("set", "2026-07-06T10:00:00+02:00")
    dv, status = house.actions.setpoint("car")
    assert (dv.setpoint_w, status) == (4000, "ok")
    standing = house.scheduler._standing
    assert standing._ledger["pool:2026-07-06"]["elapsed_h"] == 1.5
