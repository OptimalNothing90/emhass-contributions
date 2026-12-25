"""main.py wiring that is testable without a broker or a server."""

import pytest

from flexd import main as flexd_main
from flexd.config import MqttConfig
from flexd.transports.mqtt_bridge import MqttLink


class Stop(BaseException):
    """Raised by the fake factory to end the otherwise endless loop; a BaseException
    so the loop's catch-all (the behaviour under test) does not swallow it."""


async def test_mqtt_loop_survives_any_exception_and_reconnects():
    # #1 Lows: only MqttError was caught; anything else cancelled the gathered REST
    # server and scheduler with it
    attempts, sleeps = [], []

    def factory(*a, **kw):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("tls handshake exploded")
        raise Stop()

    async def fake_sleep(s):
        sleeps.append(s)

    link = MqttLink(MqttConfig(), None, client_factory=factory, sleep=fake_sleep)
    link.bridge = object()
    with pytest.raises(Stop):
        await link.run()
    assert len(attempts) == 2
    assert sleeps == [10.0]
    assert link.bridge is None  # publishers see "no broker" while reconnecting


async def test_run_hands_the_configured_token_to_the_driver(tmp_path, monkeypatch):
    seen = {}

    def driver(url, *, token=None):
        seen.update(url=url, token=token)
        raise Stop()  # nothing after the driver matters here

    cfg = tmp_path / "flexd.yaml"
    cfg.write_text(f"data_dir: {(tmp_path / 'data').as_posix()}\n", encoding="utf-8")
    monkeypatch.setenv("FLEXD_CONFIG", str(cfg))
    monkeypatch.setenv("FLEXD_EMHASS_URL", "http://emhass:5000")
    monkeypatch.setenv("FLEXD_EMHASS_TOKEN", "unit-test-token-0123456789")
    monkeypatch.setattr(flexd_main, "EmhassDriver", driver)
    with pytest.raises(Stop):
        await flexd_main.run()
    assert seen == {"url": "http://emhass:5000", "token": "unit-test-token-0123456789"}
