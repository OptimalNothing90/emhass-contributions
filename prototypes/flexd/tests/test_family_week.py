"""Two days of tests/e2e/check_family.py, with the small solver in place of EMHASS. The whole
week against EMHASS is run by hand."""

import pytest

from tests.e2e.check_family import play


@pytest.mark.parametrize("seed", [1, 2])
def test_who_follows_flexd_gets_the_washing_done(seed):
    found = play("told", seed, days=2)
    assert found["ran"] == found["loads"] >= 12
    assert found["ready in time"] == found["to be in time"]
    assert found["dryers at night"] == found["washing wet for over an hour"] == 0
    assert found["cost"] < found["the same at once"]
    assert found["wrong"] == {}


def test_people_do_not_fare_worse_than_without_flexd():
    found, alone = (play(manner, 1, days=2) for manner in ("people", "alone"))
    assert found["ran"] >= alone["ran"] == found["loads"]
    late, late_alone = (f["to be in time"] - f["ready in time"] for f in (found, alone))
    assert late <= late_alone
