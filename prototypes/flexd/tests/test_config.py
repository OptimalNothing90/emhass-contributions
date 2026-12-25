from pathlib import Path

import pytest
from pydantic import ValidationError

from flexd.config import load_config

YAML = """
emhass_url: http://emhass:5000
timestep_min: 30
horizon_steps: 48
timezone: Europe/Berlin
data_dir: /data
stale_after_cycles: 2
mqtt:
  enabled: true
  host: mosquitto
  port: 1883
  base_topic: flexd
extra_runtime_params:
  soc_init: 0.5
standing_demands:
  - id: waterheater
    type: generic
    nominal_power_w: 3000
    daily_hours: 5
    window: "06:00-22:00"
"""


def test_load_yaml(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML, encoding="utf-8")
    cfg = load_config(p)
    assert cfg.emhass_url == "http://emhass:5000"
    assert cfg.mqtt.enabled is True
    assert cfg.standing_demands[0].daily_hours == 5
    assert cfg.standing_demands[0].window == ("06:00", "22:00")
    assert cfg.extra_runtime_params == {"soc_init": 0.5}


def test_env_override(tmp_path, monkeypatch):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML, encoding="utf-8")
    monkeypatch.setenv("FLEXD_EMHASS_URL", "http://other:5000")
    monkeypatch.setenv("FLEXD_MQTT_HOST", "broker2")
    cfg = load_config(p)
    assert cfg.emhass_url == "http://other:5000"
    assert cfg.mqtt.host == "broker2"


def test_env_override_mqtt_base_topic_and_ttl(tmp_path, monkeypatch):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML, encoding="utf-8")
    monkeypatch.setenv("FLEXD_MQTT_BASE_TOPIC", "custom-base")
    monkeypatch.setenv("FLEXD_DEFAULT_TTL_S", "7200")
    monkeypatch.setenv("FLEXD_STALE_AFTER_CYCLES", "5")
    cfg = load_config(p)
    assert cfg.mqtt.base_topic == "custom-base"
    assert cfg.default_ttl_s == 7200
    assert cfg.stale_after_cycles == 5


def test_standing_daily_energy_precedence(tmp_path):
    yaml_text = YAML.replace(
        "daily_hours: 5", "daily_hours: 5\n    daily_energy_wh: 9000"
    )
    p = tmp_path / "flexd.yaml"
    p.write_text(yaml_text, encoding="utf-8")
    cfg = load_config(p)
    # energy wins (spec precedence rule); hours derived: 9000/3000 = 3
    assert cfg.standing_demands[0].effective_daily_hours == 3.0


def test_bad_window_rejected(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML.replace("06:00-22:00", "06:00-06:00"), encoding="utf-8")
    with pytest.raises(ValueError, match="window"):
        load_config(p)


def test_bad_timezone_rejected(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML.replace("Europe/Berlin", "Not/A_Real_Zone"), encoding="utf-8")
    with pytest.raises(ValueError, match="timezone"):
        load_config(p)


def test_missing_file_boot_error(tmp_path):
    with pytest.raises(SystemExit, match="not found"):
        load_config(tmp_path / "nope.yaml")


def test_non_dict_root_boot_error(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text("- just\n- a\n- list\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="mapping"):
        load_config(p)


def test_duplicate_standing_ids_rejected(tmp_path):
    dup = (
        YAML
        + '  - id: waterheater\n    nominal_power_w: 1000\n    daily_hours: 2\n    window: "08:00-20:00"\n'
    )
    p = tmp_path / "flexd.yaml"
    p.write_text(dup, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_config(p)


def test_duplicate_template_ids_rejected(tmp_path):
    dup = YAML + (
        "templates:\n"
        "  - id: dishwasher\n    nominal_power_w: 2000\n    energy_wh: 1400\n"
        "  - id: dishwasher\n    nominal_power_w: 1000\n    energy_wh: 700\n"
    )
    p = tmp_path / "flexd.yaml"
    p.write_text(dup, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate template"):
        load_config(p)


def test_template_id_collides_with_standing_rejected(tmp_path):
    collide = YAML + (
        "templates:\n"
        "  - id: waterheater\n    nominal_power_w: 2000\n    energy_wh: 1400\n"
    )
    p = tmp_path / "flexd.yaml"
    p.write_text(collide, encoding="utf-8")
    with pytest.raises(ValueError, match="collide"):
        load_config(p)


def test_ts_round_default_and_validation(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML, encoding="utf-8")
    assert load_config(p).ts_round == "nearest"
    p.write_text(YAML + "ts_round: last\n", encoding="utf-8")
    assert load_config(p).ts_round == "last"
    p.write_text(YAML + "ts_round: round\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(p)


# -- #1 Medium 10: base_topic is a prefix; leading/trailing slashes would corrupt it --
def test_mqtt_base_topic_rejects_leading_or_trailing_slash():
    from flexd.config import MqttConfig

    assert MqttConfig(base_topic="home/flexd").base_topic == "home/flexd"
    for bad in ("/flexd", "flexd/", "", "home//flexd", "home/+/flexd", "flexd/#"):
        with pytest.raises(ValidationError):
            MqttConfig(base_topic=bad)


def test_max_demands_and_save_debounce_defaults_and_validation(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML, encoding="utf-8")
    cfg = load_config(p)
    assert cfg.max_demands == 32
    assert cfg.save_debounce_s == 5.0
    p.write_text(YAML + "max_demands: 4\nsave_debounce_s: 0\n", encoding="utf-8")
    cfg = load_config(p)
    assert (cfg.max_demands, cfg.save_debounce_s) == (4, 0.0)
    p.write_text(YAML + "max_demands: 0\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(p)


def test_cycle_offset_default_and_env(tmp_path, monkeypatch):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML, encoding="utf-8")
    assert load_config(p).cycle_offset_s == 5.0
    monkeypatch.setenv("FLEXD_CYCLE_OFFSET_S", "12.5")
    assert load_config(p).cycle_offset_s == 12.5
    p.write_text(YAML + "cycle_offset_s: -1\n", encoding="utf-8")
    monkeypatch.delenv("FLEXD_CYCLE_OFFSET_S")
    with pytest.raises(ValidationError):
        load_config(p)


def test_timestep_min_must_be_a_positive_divisor_of_60(tmp_path):
    # grid_anchor, the aggregator and the standing ledger all divide by it, and the
    # UTC-offset alignment argument in aggregator.grid_anchor needs it to divide 60
    p = tmp_path / "flexd.yaml"
    for bad in ("0", "-15", "7", "45"):
        p.write_text(
            YAML.replace("timestep_min: 30", f"timestep_min: {bad}"), encoding="utf-8"
        )
        with pytest.raises(ValidationError):
            load_config(p)
    p.write_text(YAML.replace("timestep_min: 30", "timestep_min: 15"), encoding="utf-8")
    assert load_config(p).timestep_min == 15


# -- runtime_params_provider: exactly one of path / url, env overrides like FLEXD_EMHASS_URL --
PROVIDER_PATH_YAML = (
    "runtime_params_provider:\n  path: /data/runtime-params.json\n  max_age_s: 900\n"
)
PROVIDER_URL_YAML = (
    "runtime_params_provider:\n  url: http://relay:8080/params.json\n  max_age_s: 300\n"
)


def test_runtime_params_provider_absent_by_default(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML, encoding="utf-8")
    assert load_config(p).runtime_params_provider is None


def test_runtime_params_provider_from_path(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML + PROVIDER_PATH_YAML, encoding="utf-8")
    cfg = load_config(p)
    assert cfg.runtime_params_provider.path == Path("/data/runtime-params.json")
    assert cfg.runtime_params_provider.url is None
    assert cfg.runtime_params_provider.max_age_s == 900


def test_runtime_params_provider_from_url(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML + PROVIDER_URL_YAML, encoding="utf-8")
    cfg = load_config(p)
    assert cfg.runtime_params_provider.url == "http://relay:8080/params.json"
    assert cfg.runtime_params_provider.path is None


def test_runtime_params_provider_rejects_both_and_neither(tmp_path):
    p = tmp_path / "flexd.yaml"
    both = (
        "runtime_params_provider:\n  path: /x.json\n"
        "  url: http://y/z.json\n  max_age_s: 60\n"
    )
    p.write_text(YAML + both, encoding="utf-8")
    with pytest.raises(ValidationError, match="exactly one"):
        load_config(p)
    p.write_text(YAML + "runtime_params_provider:\n  max_age_s: 60\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="exactly one"):
        load_config(p)


def test_runtime_params_provider_max_age_must_be_positive(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(
        YAML + "runtime_params_provider:\n  path: /x.json\n  max_age_s: 0\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_config(p)


def test_runtime_params_provider_env_override(tmp_path, monkeypatch):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML, encoding="utf-8")
    monkeypatch.setenv("FLEXD_RUNTIME_PARAMS_URL", "http://relay:8080/params.json")
    monkeypatch.setenv("FLEXD_RUNTIME_PARAMS_MAX_AGE_S", "120")
    cfg = load_config(p)
    assert cfg.runtime_params_provider.url == "http://relay:8080/params.json"
    assert cfg.runtime_params_provider.max_age_s == 120
    monkeypatch.delenv("FLEXD_RUNTIME_PARAMS_URL")
    monkeypatch.setenv("FLEXD_RUNTIME_PARAMS_PATH", "/data/params.json")
    cfg = load_config(p)
    assert cfg.runtime_params_provider.path == Path("/data/params.json")
    assert cfg.runtime_params_provider.url is None


def test_runtime_params_provider_env_path_overrides_yaml_url(tmp_path, monkeypatch):
    # env swaps the source: the yaml url must not linger next to the env path
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML + PROVIDER_URL_YAML, encoding="utf-8")
    monkeypatch.setenv("FLEXD_RUNTIME_PARAMS_PATH", "/data/params.json")
    cfg = load_config(p)
    assert cfg.runtime_params_provider.path == Path("/data/params.json")
    assert cfg.runtime_params_provider.url is None


def test_runtime_params_provider_both_env_sources_is_a_boot_error(
    tmp_path, monkeypatch
):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML, encoding="utf-8")
    monkeypatch.setenv("FLEXD_RUNTIME_PARAMS_PATH", "/data/params.json")
    monkeypatch.setenv("FLEXD_RUNTIME_PARAMS_URL", "http://relay:8080/params.json")
    with pytest.raises(SystemExit, match="FLEXD_RUNTIME_PARAMS_PATH"):
        load_config(p)


def test_runtime_params_provider_relative_path_is_under_data_dir(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(
        YAML + "runtime_params_provider:\n  path: runtime-params.json\n",
        encoding="utf-8",
    )
    cfg = load_config(p)
    assert cfg.runtime_params_provider.path == Path("/data") / "runtime-params.json"


def test_runtime_params_provider_max_age_must_be_finite(tmp_path):
    p = tmp_path / "flexd.yaml"
    p.write_text(
        YAML + "runtime_params_provider:\n  path: /x.json\n  max_age_s: .inf\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_config(p)


# -- EMHASS API token --
TOKEN = "unit-test-token-0123456789"


def _write(tmp_path, extra=""):
    p = tmp_path / "flexd.yaml"
    p.write_text(YAML + extra, encoding="utf-8")
    return p


def test_emhass_token_defaults_to_none(tmp_path):
    assert load_config(_write(tmp_path)).emhass_token is None


def test_emhass_token_from_yaml(tmp_path):
    cfg = load_config(_write(tmp_path, f"emhass_token: {TOKEN}\n"))
    assert cfg.emhass_token.get_secret_value() == TOKEN


def test_emhass_token_env_wins_over_yaml(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXD_EMHASS_TOKEN", TOKEN)
    cfg = load_config(_write(tmp_path, "emhass_token: from-the-yaml-file\n"))
    assert cfg.emhass_token.get_secret_value() == TOKEN


def test_empty_emhass_token_env_is_unset(tmp_path, monkeypatch):
    # compose hands over an empty string when .env does not define the token
    monkeypatch.setenv("FLEXD_EMHASS_TOKEN", "")
    assert load_config(_write(tmp_path)).emhass_token is None
    cfg = load_config(_write(tmp_path, f"emhass_token: {TOKEN}\n"))
    assert cfg.emhass_token.get_secret_value() == TOKEN


def test_emhass_token_surrounding_whitespace_stripped(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEXD_EMHASS_TOKEN", f" {TOKEN}\r\n")
    cfg = load_config(_write(tmp_path))
    assert cfg.emhass_token.get_secret_value() == TOKEN


def test_emhass_token_not_shown_in_the_config_repr(tmp_path):
    cfg = load_config(_write(tmp_path, f"emhass_token: {TOKEN}\n"))
    assert TOKEN not in repr(cfg)


@pytest.mark.parametrize("bad", ["secret-part\nsecond-line", "secret-part-ü"])
def test_emhass_token_unusable_in_a_header_fails_at_boot_without_showing_it(
    tmp_path, monkeypatch, bad
):
    monkeypatch.setenv("FLEXD_EMHASS_TOKEN", bad)
    with pytest.raises(ValueError, match="emhass_token") as exc:
        load_config(_write(tmp_path))
    assert "secret-part" not in str(exc.value)


def test_emhass_token_of_the_wrong_yaml_type_fails_without_showing_it(tmp_path):
    with pytest.raises(ValueError, match="emhass_token") as exc:
        load_config(_write(tmp_path, "emhass_token: 1234567890123456\n"))
    assert "1234567890123456" not in str(exc.value)
