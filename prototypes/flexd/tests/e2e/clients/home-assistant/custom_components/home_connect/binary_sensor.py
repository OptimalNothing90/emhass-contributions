from homeassistant.components.binary_sensor import BinarySensorEntity

from . import DOMAIN, Shown


class RemoteStart(Shown, BinarySensorEntity):
    @property
    def is_on(self):
        return self.machine.armed


async def async_setup_entry(hass, _entry, add):
    add(RemoteStart(m, "armed", "Remote start") for m in hass.data[DOMAIN].values())
