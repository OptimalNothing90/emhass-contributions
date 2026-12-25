from homeassistant.components.sensor import SensorEntity

from . import DOMAIN, Shown


class Value(Shown, SensorEntity):
    @property
    def native_value(self):
        return getattr(self.machine, self.key)


async def async_setup_entry(hass, _entry, add):
    for machine in hass.data[DOMAIN].values():
        add(
            [
                Value(machine, "door", "Door"),
                Value(machine, "operation", "Operation state"),
            ]
        )
