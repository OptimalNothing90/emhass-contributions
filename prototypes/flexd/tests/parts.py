"""flexd's ways in, built from single parts: what flexd.main does with a whole flexd."""

from flexd import config
from flexd.actions import Actions
from flexd.devices import DeviceManager
from flexd.transports import evcc_optimizer, mqtt_bridge, rest_api


class TemplateManager(DeviceManager):
    def __init__(self, templates, **kw):
        super().__init__([], templates=templates, **kw)

    start = DeviceManager.start_template


def actions(*, registry, view, scheduler, templates=None, **kw):
    kw.setdefault("devices", templates)
    if not hasattr(kw.get("driver"), "healthy"):
        kw["driver"] = None
    return Actions(registry=registry, view=view, scheduler=scheduler, **kw)


def create_app(**parts):
    return rest_api.create_app(actions(**parts))


class ReadableEvcc(evcc_optimizer.EvccState):
    """An evcc with a battery it only reads."""

    def __init__(self, *devices):
        super().__init__(None)
        self.devices = devices or ({"name": "battery", "controllable": False},)

    async def _read(self, url):
        return {"battery": {"devices": list(self.devices)}}


def create_evcc_router(*, horizon, evcc=None, **parts):
    return evcc_optimizer.create_evcc_router(
        actions(**parts), horizon=horizon, evcc=evcc or ReadableEvcc()
    )


def MqttBridge(*, client, base_topic, message_expiry=False, **parts):  # noqa: N802
    return mqtt_bridge.MqttBridge(
        client=client,
        base_topic=base_topic,
        actions=actions(**parts),
        message_expiry=message_expiry,
    )


def live_demand_view(registry, view, demand_id, now):
    return actions(registry=registry, view=view, scheduler=None).setpoint(
        demand_id, now
    )


def load_config(path, emhass=None):
    """As flexd starts: read, then settled with EMHASS (here: one that is away)."""
    cfg = config.load_config(path)
    config.agree_with_emhass(cfg, emhass)
    return cfg
