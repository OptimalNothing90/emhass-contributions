"""F5: who may talk to flexd over HTTP."""

import base64
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from flexd.transports.mqtt_bridge import MqttBridge
from flexd.access import AccessGuard, is_local, split_host
from tests.parts import load_config

TOKEN = "a-token-for-the-tests-only"
FLEXD = Path(__file__).parents[1]


def client(base_url="http://flexd.lan:8321", **guard) -> TestClient:
    app = FastAPI()
    for path in ("/simple/demands/x/done", "/api/v1/demands", "/healthz"):
        app.add_api_route(path, lambda: "ok", methods=["GET", "POST", "PUT", "DELETE"])
    app.add_middleware(AccessGuard, **guard)
    return TestClient(app, base_url=base_url)


def basic(password: str, user: str = "loxone") -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


# -- as before ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.10:8321",
        "http://[fd00::10]:8321",
        "http://localhost:8321",
        "http://flexd:8321",
        "http://nas.local",
        "http://flexd.home.arpa:8321",
    ],
)
@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE"])
def test_default_lets_every_client_at_home_through(url, method):
    assert client(url).request(method, "/api/v1/demands").status_code == 200


# -- token -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "header, status",
    [
        (None, 401),
        (f"Bearer {TOKEN}", 200),
        (f"bearer {TOKEN}", 200),
        (basic(TOKEN), 200),  # http://loxone:<token>@flexd:8321
        (basic(TOKEN, user=""), 200),
        ("Bearer another-token-altogether", 401),
        (basic("another-token-altogether"), 401),
        (f"Bearer {TOKEN}x", 401),
        ("Bearer ", 401),
        ("Basic not-base64!", 401),
        (TOKEN, 401),
        ("Bearer t\u00f6ken", 401),
    ],
)
@pytest.mark.parametrize("path", ["/api/v1/demands", "/simple/demands/x/done"])
def test_token_on_requests_that_change_something(header, status, path):
    c = client(token=TOKEN)
    headers = {} if header is None else {"Authorization": header.encode("latin-1")}
    answer = c.post(path, headers=headers)
    assert answer.status_code == status
    assert TOKEN not in answer.text
    if status == 401:
        assert answer.headers["WWW-Authenticate"].startswith("Basic")
    assert c.get(path).status_code == 200  # reading is free unless switched on


def test_token_for_reads_too_but_never_for_the_health_check():
    c = client(token=TOKEN, token_for_reads=True)
    assert c.get("/api/v1/demands").status_code == 401
    good = {"Authorization": f"Bearer {TOKEN}"}
    assert c.get("/api/v1/demands", headers=good).status_code == 200
    assert c.get("/healthz").status_code == 200


# -- browsers -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "origin, status",
    [
        (None, 200),
        ("http://flexd.lan:8321", 200),
        ("https://flexd.lan:8321", 200),  # TLS in front that passes Host on
        ("http://evil.example", 403),
        ("http://flexd.lan", 403),  # another port is another page
        ("http://flexd.lan:8321.evil.example", 403),
        ("http://flexd.lan:8321@evil.example", 403),
        ("null", 403),
        ("", 403),
        ("file://", 403),
        ("http://flexd.lan:8321/path?x=1", 403),  # no browser sends that
        ("http://flexd.lan:0", 403),
    ],
)
def test_a_page_of_another_origin_changes_nothing(origin, status):
    headers = {} if origin is None else {"Origin": origin}
    c = client()
    assert c.post("/simple/demands/x/done", headers=headers).status_code == status
    assert c.get("/simple/demands/x/done", headers=headers).status_code == 200


def test_default_port_of_the_origin_counts():
    c = client("http://flexd.lan")
    for origin in ("http://flexd.lan", "http://flexd.lan:80", "https://flexd.lan"):
        assert c.post("/api/v1/demands", headers={"Origin": origin}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "flexd.fritz.box", "a b", "x@flexd"])
def test_names_nobody_at_home_uses_are_refused(host):
    """DNS rebinding: the page's own name points at flexd, Origin and Host agree."""
    c = client()
    headers = {"Host": host, "Origin": f"http://{host}"}
    assert c.post("/api/v1/demands", headers=headers).status_code == 403
    assert c.get("/api/v1/demands", headers=headers).status_code == 403
    assert c.get("/healthz", headers=headers).status_code == 200


def test_listed_names_are_known():
    headers = {"Host": "flexd.example.org", "Origin": "https://flexd.example.org"}
    c = client(allowed_hosts=("flexd.example.org",))
    assert c.post("/api/v1/demands", headers=headers).status_code == 200
    # a proxy that puts its own target into Host, and another service on the same name
    behind = {**headers, "Host": "127.0.0.1:8321"}
    assert c.post("/api/v1/demands", headers=behind).status_code == 200
    behind["Origin"] = "http://flexd.example.org:9000"
    assert c.post("/api/v1/demands", headers=behind).status_code == 403
    headers["Origin"] = "https://evil.example"
    assert c.post("/api/v1/demands", headers=headers).status_code == 403
    assert (
        client(allowed_hosts=("*",))
        .post("/api/v1/demands", headers=headers)
        .status_code
        == 200
    )


def test_token_does_not_replace_the_origin_check():
    """A browser that remembers the password sends it along with foreign pages."""
    headers = {"Authorization": basic(TOKEN), "Origin": "http://evil.example"}
    answer = client(token=TOKEN).post("/api/v1/demands", headers=headers)
    assert answer.status_code == 403


def test_one_host_has_one_spelling():
    c = client(allowed_hosts=("Flexd.Example.org.",))
    assert c.get("/api/v1/demands", headers={"Host": "flexd.example.org."}).is_success
    headers = {"Host": "[2001:0db8::1]:8321", "Origin": "http://[2001:db8::1]:8321"}
    assert c.post("/api/v1/demands", headers=headers).status_code == 200


def test_health_check_under_a_path_of_a_proxy():
    app = FastAPI(root_path="/flexd")
    app.add_api_route("/healthz", lambda: "ok")
    app.add_middleware(AccessGuard, token=TOKEN, token_for_reads=True)
    assert TestClient(app, root_path="/flexd").get("/healthz").status_code == 200


def test_host_parts():
    assert split_host("[::1]:8321") == ("::1", 8321)
    assert split_host("Flexd.LAN.") == ("flexd.lan", None)
    assert is_local("10.0.0.1") and not is_local("10.0.0.1.example")
    assert not is_local("evillocal.example") and not is_local("local.example")


# -- config -----------------------------------------------------------------------------------------


def config(tmp_path, text="{}"):
    path = tmp_path / "flexd.yaml"
    path.write_text(text, encoding="utf-8")
    return load_config(path)


def test_everything_is_off_by_default(tmp_path):
    cfg = config(tmp_path)
    assert cfg.api_token is None and cfg.allowed_hosts == []
    assert cfg.api_token_for_reads is False


def test_values_from_the_environment_and_empty_ones_from_compose(tmp_path, monkeypatch):
    names = ("API_TOKEN", "API_TOKEN_FOR_READS", "ALLOWED_HOSTS")
    for name in (*names, "MQTT_USERNAME", "MQTT_PASSWORD"):
        monkeypatch.setenv(f"FLEXD_{name}", "")
    text = "mqtt: {username: own, password: secret}\n"
    cfg = config(tmp_path, text)
    assert cfg.api_token is None and cfg.mqtt.username == "own"
    monkeypatch.setenv("FLEXD_API_TOKEN", TOKEN)
    monkeypatch.setenv("FLEXD_API_TOKEN_FOR_READS", "true")
    monkeypatch.setenv("FLEXD_ALLOWED_HOSTS", "a.example, b.example")
    cfg = config(tmp_path, text)
    assert cfg.api_token.get_secret_value() == TOKEN and TOKEN not in repr(cfg)
    assert cfg.api_token_for_reads is True
    assert cfg.allowed_hosts == ["a.example", "b.example"]


@pytest.mark.parametrize(
    "text, words",
    [
        ("api_token: short", "at least 16"),
        ("api_token: 1234567890123456789", "quote it"),
        ("api_token_for_reads: true", "needs an api_token"),
        ("allowed_hosts: ['flexd.example.org:8321']", "without a port"),
        ("allowed_hosts: ['https://flexd.example.org']", "allowed_hosts|not a host"),
    ],
)
def test_mistakes_stop_flexd_at_start(tmp_path, text, words):
    with pytest.raises((ValueError, ValidationError), match=words) as exc:
        config(tmp_path, text)
    assert "1234567890123456789" not in str(exc.value)


# -- compose bundle ------------------------------------------------------------------------------------


def test_the_broker_only_lets_flexd_write_a_plan():
    rules = (FLEXD / "mosquitto" / "acl").read_text(encoding="utf-8").splitlines()
    rules = [r for r in rules if r and not r.startswith("#")]
    assert rules[:5] == [
        "user flexd",
        "topic readwrite flexd/#",
        "topic write homeassistant/device/+/config",
        "user client",
        "topic read flexd/#",
    ]
    assert rules[-2:] == [
        "topic read homeassistant/#",
        "topic write homeassistant/status",
    ]
    listens = [f"topic write flexd/{kind}/+/+/{do}" for kind, do in MqttBridge._INTAKE]
    assert sorted(rules[5:-2]) == sorted(listens)
    conf = (FLEXD / "mosquitto" / "mosquitto.conf").read_text(encoding="utf-8")
    assert "allow_anonymous false" in conf


def test_bundle_survives_recreation():
    bundle = yaml.safe_load((FLEXD / "docker-compose.yml").read_text("utf-8"))
    services = bundle["services"]
    # it has to be there already: else an old EMHASS would lose its settings
    assert bundle["volumes"]["emhass-config"]["external"] is True
    assert "emhass-config:/share" in services["emhass"]["volumes"]
    assert "flexd-data:/data" in services["flexd"]["volumes"]
    assert all(service["restart"] == "unless-stopped" for service in services.values())


def test_one_switch_per_port():
    compose = yaml.safe_load((FLEXD / "docker-compose.yml").read_text("utf-8"))
    binds = {
        name: service["ports"][0].split(":-127.0.0.1}")[0].removeprefix("${")
        for name, service in compose["services"].items()
    }
    assert binds == {
        "flexd": "FLEXD_BIND_ADDR",
        "emhass": "FLEXD_EMHASS_BIND_ADDR",
        "mosquitto": "FLEXD_MQTT_BIND_ADDR",
    }


def test_errors_and_reprs_show_no_secret(tmp_path):
    secret = "a-secret-nobody-may-see"
    text = f"emhass_token: {secret}\nmqtt: {{password: {secret}}}\n"
    assert secret not in repr(config(tmp_path, text))
    for mistake in ("api_token_for_reads: true", "timestep_min: 7", "horizon_steps: x"):
        with pytest.raises(ValueError) as exc:
            config(tmp_path, text + mistake)
        assert secret not in str(exc.value)
