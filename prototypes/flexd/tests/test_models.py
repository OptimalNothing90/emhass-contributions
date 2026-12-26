import math
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from flexd.models import Demand
from tests.conftest import demand_fields


def test_minimal_demand_defaults():
    d = Demand(**demand_fields())
    assert d.type == "generic"
    assert d.flexibility == "shiftable"
    assert d.interruptible is True
    assert d.priority == 1
    assert d.p_min_w == 0
    assert d.current_power_w == 0
    assert d.ttl_s > 0  # derived from expires_at - created_at
    assert d.revision == 0  # unassigned until the registry takes it


def _refused(field, value, named="", case=None):
    return pytest.param({field: value}, named, id=case or f"{field}={value}")


@pytest.mark.parametrize(
    "fields, named",
    [
        _refused("id", "../evil"),
        _refused("id", "UPPER"),
        _refused("deadline", datetime(2026, 7, 6, 5, 0), case="naive deadline"),
        _refused("ttl_s", -1),
        _refused("ttl_s", 400 * 24 * 3600, case="ttl above the ceiling"),
        _refused(
            "window_start",
            datetime.now(timezone.utc) + timedelta(hours=10),
            case="window after deadline",
        ),
        _refused("p_min_w", 3000, case="p_min above nominal"),
        # #1 HIGH 3: json.loads accepts the Infinity token; Field(gt=0) let inf through
        _refused("nominal_power_w", math.inf),
        _refused("nominal_power_w", -math.inf),
        _refused("nominal_power_w", math.nan),
        _refused("energy_target_wh", math.inf),
        _refused("energy_target_wh", math.nan),
        _refused("ttl_s", math.inf),
        # 1e308 is finite but would still poison the MILP; sanity bounds catch it
        _refused("nominal_power_w", 1e308),
        _refused("energy_target_wh", 1e308),
        # #1 Lows: unknown fields were silently ignored (a typo'd p_min_w just vanished)
        _refused("p_min_watt", 500, named="p_min_watt"),
    ],
)
def test_bad_field_rejected(fields, named):
    with pytest.raises(ValidationError, match=named):
        Demand(**demand_fields(**fields))


def test_expires_at_mandatory():
    bad = demand_fields()
    del bad["expires_at"]
    with pytest.raises(ValidationError):
        Demand(**bad)


def test_datetimes_normalized_to_utc():
    cet = timezone(timedelta(hours=2))
    d = Demand(**demand_fields(deadline=datetime(2026, 7, 6, 5, 0, tzinfo=cet)))
    assert d.deadline.tzinfo == timezone.utc
    assert d.deadline.hour == 3


def test_explicit_ttl_passthrough():
    d = Demand(**demand_fields(ttl_s=3600))
    assert d.ttl_s == 3600


def test_realistic_maxima_accepted():
    d = Demand(
        **demand_fields(nominal_power_w=22_000, energy_target_wh=100_000)
    )  # 22 kW EV, 100 kWh
    assert d.nominal_power_w == 22_000


# -- Codex review 2026-10-16 finding 2: derived ttl must round-trip through reload --
def test_far_expiry_round_trips_through_dump_and_load():
    # derived ttl_s may exceed MAX_TTL_S; the persisted form must validate again
    now = datetime.now(timezone.utc)
    d = Demand.model_validate(  # client input is capped at one year; a file is not
        demand_fields(
            deadline=now + timedelta(days=800), expires_at=now + timedelta(days=801)
        ),
        context={"persisted": True},
    )
    again = Demand.model_validate(
        d.model_dump(mode="json"), context={"persisted": True}
    )
    assert again.ttl_s == d.ttl_s
    assert again.expires_at == d.expires_at


# -- Codex review 2026-10-16 finding 1: modulating flag --
def test_modulating_defaults_false_and_round_trips():
    d = Demand(**demand_fields())
    assert d.modulating is False
    assert Demand(**demand_fields(modulating=True)).modulating is True
    dumped = Demand(**demand_fields(modulating=True)).model_dump(mode="json")
    assert Demand(**dumped).modulating is True


# -- #1 Medium 12: no upper bound on expires_at --
def test_expires_at_more_than_a_year_out_rejected_for_client_input():
    now = datetime.now(timezone.utc)
    with pytest.raises(ValidationError, match="expires_at"):
        Demand(
            **demand_fields(
                deadline=now + timedelta(days=400), expires_at=now + timedelta(days=401)
            )
        )
    ok = Demand(
        **demand_fields(
            deadline=now + timedelta(days=300), expires_at=now + timedelta(days=301)
        )
    )
    assert ok.ttl_s == pytest.approx(301 * 24 * 3600, rel=1e-3)


def test_expires_at_more_than_a_year_out_accepted_when_persisted():
    now = datetime.now(timezone.utc)
    raw = {
        **demand_fields(
            deadline=now + timedelta(days=400), expires_at=now + timedelta(days=401)
        ),
        "created_at": now,
    }
    d = Demand.model_validate(raw, context={"persisted": True})
    assert d.expires_at > now + timedelta(days=400)


def test_dumped_demand_reloads_with_persisted_context():
    d = Demand(**demand_fields())
    again = Demand.model_validate(
        d.model_dump(mode="json"), context={"persisted": True}
    )
    assert again == d
