"""What the documents name exists: addresses, settings, tools, topics, files. A reader
follows them word by word."""

import re
from pathlib import Path

import pytest
import yaml
from mcp.client import Client
from starlette.routing import Match

import flexd
from flexd.config import FlexdConfig, _leaves, load_config
from flexd.transports.mcp_server import create_mcp
from flexd.transports.mqtt_bridge import DEVICE_LEAVES, OTHER_LEAVES, MqttBridge
from tests.house import House

FLEXD = Path(__file__).parents[1]
DOCS = [
    FLEXD / "README.md",
    FLEXD / "CHANGELOG.md",
    *sorted((FLEXD / "docs").rglob("*.md")),
]
GUIDE = FLEXD / "src/flexd/guide.md"
ANY = "x-1"  # stands for a name a reader puts in


def texts():
    found = {p.relative_to(FLEXD).as_posix(): p.read_text("utf-8") for p in DOCS}
    return {d: re.sub(r"\{\{.*?\}\}", ANY, text) for d, text in found.items()}


def named(pattern: str) -> set[tuple[str, str]]:
    """(document, what it names)."""
    return {(d, m) for d, text in texts().items() for m in re.findall(pattern, text)}


# -- addresses -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    house = House(tmp_path_factory.mktemp("docs"), [], evcc_optimizer={"enabled": True})
    return house.flexd.web_app()


def paths() -> list[tuple[str, str, str]]:
    pattern = (
        r"(?:\b(GET|POST|PUT|DELETE)\s+)?(?:https?://[^\s/`\"']+)?"
        r"(/(?:api/v1|simple|optimize|healthz|mcp|openapi\.json)\b[A-Za-z0-9_./<>{}$-]*)"
    )
    found = named(pattern)
    out = []
    for doc, (method, path) in sorted(found):
        path = re.sub(r"<[^>]+>|\{[^}]+\}|\$\w+", ANY, path.split("?")[0].split("#")[0])
        out.append((doc, method, path.rstrip("/.:;*\\")))
    return out


# addresses of others that share a prefix with flexd's
FOREIGN = {
    "/api/v1/last-run",
    "/api/v1/plan",
    "/api/v1/dry-run",
    "/api/v1/dry-run/naive-mpc-optim",
}
# in the history of changes only
GONE = {"/api/v1/devices/x-1/choices", "/api/v1/what-if"}


@pytest.mark.parametrize(("doc", "method", "path"), paths())
def test_every_address_is_answered(app, doc, method, path):
    if path in FOREIGN | {
        "/api/v1",
        "/simple",
        "/api/v1/x-1",
        "/api/v1/needs/..",
        "/simple/devices",
    }:
        return
    if doc == "CHANGELOG.md" and path in GONE:
        return
    scope = {"type": "http", "path": path, "root_path": "", "headers": []}
    methods = [method] if method else ["GET", "POST", "PUT", "DELETE"]
    assert any(
        route.matches(scope | {"method": m})[0] is Match.FULL
        for route in app.routes
        for m in methods
    ), f"{doc} names {method} {path}"


# -- settings --------------------------------------------------------------------------------


def test_every_environment_name_is_read_by_somebody():
    from flexd.config import env_name

    known = {env_name(path) for path, _ in _leaves()} | {"FLEXD_CONFIG", "FLEXD_URL"}
    known |= {"FLEXD_TOKEN"}  # a name inside Node-RED, see its guide
    for name in ("docker-compose.yml", ".env.example", "mosquitto/entrypoint.sh"):
        file = FLEXD / name
        if file.exists():
            known |= set(re.findall(r"FLEXD_[A-Z_]+", file.read_text("utf-8")))
    unknown = {(d, n) for d, n in named(r"\bFLEXD_[A-Z_]+[A-Z]\b") if n not in known}
    assert not unknown


def yaml_blocks():
    fields = set(FlexdConfig.model_fields)
    for doc, text in texts().items():
        for block in re.findall(r"```yaml\n(.*?)```", text, re.S):
            data = next(yaml.safe_load_all(re.sub(r"<[^>]+>", ANY, block)), None)
            if isinstance(data, dict) and set(data) <= fields:
                yield pytest.param(data, id=f"{doc}: {', '.join(data)}")


@pytest.mark.parametrize("data", yaml_blocks())
def test_every_piece_of_flexd_yaml_is_accepted(tmp_path, data):
    file = tmp_path / "flexd.yaml"
    file.write_text(yaml.safe_dump({"timezone": "Europe/Berlin"} | data), "utf-8")
    load_config(file)


def test_the_example_file_is_accepted_with_every_comment_removed(tmp_path):
    """Each commented setting of flexd.yaml.example, one at a time."""
    text = (FLEXD / "flexd.yaml.example").read_text("utf-8")
    lines = [re.sub(r"^#(?=[a-z_]+:|  )", "", line) for line in text.splitlines()]
    data = yaml.safe_load("\n".join(lines))
    assert set(data) <= set(FlexdConfig.model_fields)
    for key, value in data.items():
        file, given = tmp_path / "flexd.yaml", {"timezone": "Europe/Berlin", key: value}
        if key == "fixed_loads":  # what describes them stands beside it
            given["extra_runtime_params"] = data["extra_runtime_params"]
        if key == "fixed_load_names":
            continue  # only beside fixed_loads, tests/test_cars.py
        file.write_text(yaml.safe_dump(given), "utf-8")
        load_config(file)


# -- agents and MQTT --------------------------------------------------------------------------


async def test_every_tool_is_there_and_every_one_is_described(tmp_path):
    agents = (FLEXD / "docs/clients/agents.md").read_text("utf-8")
    rows = re.findall(
        r"^\| ((?:`[a-z_]+`(?:, )?)+) \|", agents.split("## REST")[0], re.M
    )
    described = {name for row in rows for name in re.findall(r"`([a-z_]+)`", row)}
    async with Client(create_mcp(House(tmp_path, []).actions)) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
    assert described == tools
    for name in re.findall(r"\(`([a-z_]+)`\)", GUIDE.read_text("utf-8")):
        assert name in tools


def test_every_topic_is_sent_or_heard():
    heard = [f"flexd/{kind}/[^/]+/[^/]+/{do}" for kind, do in MqttBridge._INTAKE]
    sent = [
        "flexd/availability",
        "flexd/plan/(state|full|messages)",
        "flexd/plan/demands/[^/]+/(on|setpoint|valid_until)",
        f"flexd/plan/devices/[^/]+/(phase|event|{'|'.join(DEVICE_LEAVES + OTHER_LEAVES)})",
        "flexd/plan/news/[^/]+",
        "flexd/(demands|devices|messages)/[^/]+/[^/]+/error",
    ]
    pattern = r"(?<![\w/.-])flexd/(?:plan|demands|templates|devices|messages|availability)[^\s`\"'|)]*"
    for doc, topic in named(pattern):
        topic = topic.rstrip("/.,:")
        if "#" in topic or topic == "flexd/plan":
            continue
        assert any(re.fullmatch(t, topic) for t in heard + sent), f"{doc} names {topic}"


def test_the_newest_change_is_this_version(app):
    newest = re.search(r"^## (\S+)", (FLEXD / "CHANGELOG.md").read_text("utf-8"), re.M)
    assert newest.group(1) == flexd.__version__ == app.version


# -- files -----------------------------------------------------------------------------------


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_every_link_leads_somewhere(doc):
    def anchors(text):
        heads = re.findall(r"^#+ (.+)$", text, re.M)
        return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in heads}

    for target in re.findall(r"\]\(([^)\s]+)\)", doc.read_text("utf-8")):
        if re.match(r"[a-z]+:", target):
            continue
        name, _, anchor = target.partition("#")
        file = (doc.parent / name).resolve() if name else doc
        assert file.exists(), target
        if anchor and file.suffix == ".md":
            assert anchor in anchors(file.read_text("utf-8")), target
