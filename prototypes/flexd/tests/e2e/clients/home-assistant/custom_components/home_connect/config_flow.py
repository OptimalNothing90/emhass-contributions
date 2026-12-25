from homeassistant.config_entries import ConfigFlow

from . import DOMAIN


class StandInFlow(ConfigFlow, domain=DOMAIN):
    async def async_step_import(self, _data):
        return self.async_create_entry(title="Stand-in", data={})
