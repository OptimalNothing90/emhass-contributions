import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from flexd import storage
from flexd.config import RuntimeParamsProviderConfig
from flexd.models import Demand
from flexd.registry import Registry
from flexd.runtime_params import RuntimeParamsProvider
from tests.parts import create_app, fake_parts


@pytest.fixture(autouse=True)
def _a_disk_of_its_own(monkeypatch):
    monkeypatch.setattr(storage, "problem", None)
    monkeypatch.setattr(storage, "_too_long", 0)


# runtime-params provider document (what an external relay would write)
PROVIDER_FIXTURE = Path(__file__).parent / "fixtures" / "runtime_params_provider.json"
PROVIDER_DOC = json.loads(PROVIDER_FIXTURE.read_text(encoding="utf-8"))
PROVIDER_GENERATED_AT = datetime(2026, 7, 5, 11, 58, 30, tzinfo=timezone.utc)
# the fixture's first_step_start: the 30-min grid boundary the document was built for
PROVIDER_FIRST_STEP = datetime(2026, 7, 5, 12, 0, tzinfo=timezone.utc)
PROVIDER_HORIZON_STEPS = len(PROVIDER_DOC["pv_power_forecast"])


def write_provider_doc(tmp_path: Path, **overrides) -> Path:
    """Fixture document with overrides applied (None removes a key) in tmp_path."""
    doc = {k: v for k, v in {**PROVIDER_DOC, **overrides}.items() if v is not None}
    p = tmp_path / "runtime-params.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def read_crumb(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "last_cycle.json").read_text(encoding="utf-8"))


def file_provider(
    path: Path, max_age_s: float = 600, horizon_steps: int = PROVIDER_HORIZON_STEPS
) -> RuntimeParamsProvider:
    return RuntimeParamsProvider(
        RuntimeParamsProviderConfig(path=path, max_age_s=max_age_s),
        horizon_steps=horizon_steps,
    )


def url_provider(
    url: str, max_age_s: float = 600, horizon_steps: int = PROVIDER_HORIZON_STEPS
) -> RuntimeParamsProvider:
    return RuntimeParamsProvider(
        RuntimeParamsProviderConfig(url=url, max_age_s=max_age_s),
        horizon_steps=horizon_steps,
    )


def demand_fields(**kw) -> dict:
    now = datetime.now(timezone.utc)
    d = dict(
        id="dishwasher",
        source="loxone",
        energy_target_wh=1200,
        nominal_power_w=2000,
        deadline=now + timedelta(hours=8),
        expires_at=now + timedelta(hours=9),
    )
    d.update(kw)
    return d


def make_demand(**kw) -> Demand:
    return Demand(**demand_fields(**kw))


def record_disk_writes(monkeypatch) -> list:
    """Every fsync and os.replace of flexd.storage from here on, in order, as
    (operation, target file name)."""
    events = []
    real_fsync, real_replace = storage.os.fsync, storage.os.replace

    def fsync(fd):
        events.append(("fsync", None))
        real_fsync(fd)

    def replace(src, dst):
        events.append(("replace", Path(dst).name))
        real_replace(src, dst)

    monkeypatch.setattr(storage.os, "fsync", fsync)
    monkeypatch.setattr(storage.os, "replace", replace)
    return events


@pytest.fixture
def registry(tmp_path: Path) -> Registry:
    return Registry(tmp_path / "demands.json")


class FakeStandingRegistry:
    def __init__(self):
        self.done = []
        self.corrections = []

    def is_standing(self, demand_id):
        return demand_id == "waterheater"

    def mark_done(self, demand_id, now):
        self.done.append(demand_id)

    def correct(
        self,
        demand_id,
        *,
        now,
        remaining_wh,
        nominal_power_w=None,
        elapsed_lookup=None,
    ):
        # records what the transport handed over: energy and the client's power
        self.corrections.append((demand_id, remaining_wh, nominal_power_w))
        return remaining_wh / nominal_power_w

    def accrue(self, now, elapsed_lookup):
        pass


@pytest.fixture
def standing_fake():
    # shared with `client` so tests can assert what the transport routed to it
    return FakeStandingRegistry()


@pytest.fixture
def client(registry, standing_fake):
    parts = fake_parts(registry, standing=standing_fake)
    return TestClient(create_app(**parts))


def _payload(**kw):
    d = demand_fields()
    d["deadline"] = d["deadline"].isoformat()
    d["expires_at"] = d["expires_at"].isoformat()
    d.update(kw)
    return d
