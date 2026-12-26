"""Two machines that behave like Home Connect ones as far as the guide relies on it: same
entities, same action, a timer of their own. Takes the place of Home Assistant's own
integration in the test. `home_connect.hand` is what a person does at the machine; the
`notify` action writes down what a phone would show.
"""

import logging

import voluptuous as vol
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt

DOMAIN = "home_connect"
START = "b_s_h_common_option_start_in_relative"
FINISH = "b_s_h_common_option_finish_in_relative"
RUN_S = 60  # how long every program takes
LATE_S = 8
CONFIG_SCHEMA = vol.Schema(
    {DOMAIN: cv.empty_config_schema(DOMAIN)}, extra=vol.ALLOW_EXTRA
)
log = logging.getLogger("standin")


class Machine:
    def __init__(self, hass: HomeAssistant, name: str, counts_to: str):
        self.hass, self.name, self.counts_to = hass, name, counts_to
        self.door, self.operation, self.armed = "closed", "ready", False
        self._timer = None

    def show(self, **values) -> None:
        for key, value in values.items():
            setattr(self, key, value)
        log.warning("%s: %s", self.name, values)
        async_dispatcher_send(self.hass, f"{DOMAIN}_{self.name}")

    def _after(self, seconds: float, then) -> None:
        self._stop()
        self._timer = async_call_later(
            self.hass, seconds, callback(lambda _now: then())
        )

    def _stop(self) -> None:
        if self._timer:
            self._timer()
            self._timer = None

    def start(self, options: dict) -> None:
        if not self.armed:
            raise HomeAssistantError("SDK.Error.RemoteStartNotActive")
        if set(options) - {self.counts_to}:
            raise HomeAssistantError(f"{options} is not writable for this program")
        wait = options.get(self.counts_to, 0)
        if self.counts_to == FINISH and wait:
            if wait < RUN_S:
                raise HomeAssistantError("the end is nearer than the program is long")
            wait -= RUN_S
        if wait and self.counts_to == FINISH:
            # what a real one may do: the permission goes at once, the state comes later
            self.show(armed=False)

            def takes_it():
                self.show(operation="delayedstart")
                self._after(wait - LATE_S, self._run)

            self._after(LATE_S, takes_it)
        elif wait:
            self.show(operation="delayedstart")
            self._after(wait, self._run)
        else:
            self._run()

    def _run(self) -> None:
        self._timer = None
        self.show(operation="run", door="locked", armed=False)
        self._after(RUN_S, self._finish)

    def _finish(self) -> None:
        self._timer = None
        self.show(operation="finished", door="closed")

    def hand(self, does: str) -> None:
        if does == "arm":
            self.show(operation="ready", armed=True)
        elif does == "open":
            waits = self.operation == "delayedstart"
            self._stop()  # ends the timer, as on Bosch dishwashers
            self.show(
                door="open", armed=False, **({"operation": "ready"} if waits else {})
            )
        elif does == "close":
            self.show(door="closed")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    hass.data[DOMAIN] = {
        "dishwasher": Machine(hass, "dishwasher", START),
        "washer": Machine(hass, "washer", FINISH),
    }

    def named(call: ServiceCall) -> str:
        device = dr.async_get(hass).async_get(call.data["device_id"])
        ((_, name),) = device.identifiers
        return name

    async def start(call: ServiceCall) -> None:
        name = named(call)
        if name == "dishwasher":
            raise HomeAssistantError("flexd chooses its program")
        options = {k: v for k, v in call.data.items() if k != "device_id"}
        log.warning("%s: start_selected_program %s", name, options)
        hass.data[DOMAIN][name].start(options)

    # the schema of the real action: whole seconds and nothing it does not know
    seconds = vol.All(int, vol.Range(min=0))
    schema = {vol.Required("device_id"): str, vol.Optional(START): seconds}
    schema[vol.Optional(FINISH)] = seconds
    hass.services.async_register(
        DOMAIN, "start_selected_program", start, vol.Schema(dict(schema))
    )

    async def start_this(call: ServiceCall) -> None:
        name = named(call)
        options = {k: v for k, v in call.data.items() if k in (START, FINISH)}
        log.warning("%s: %s %s", name, call.data["program"], options)
        hass.data[DOMAIN][name].start(options)

    schema[vol.Required("affects_to")] = "active_program"
    schema[vol.Required("program")] = "dishcare_dishwasher_program_eco_50"
    hass.services.async_register(
        DOMAIN, "set_program_and_options", start_this, vol.Schema(schema)
    )

    async def hand(call: ServiceCall) -> None:
        hass.data[DOMAIN][call.data["machine"]].hand(call.data["does"])

    hass.services.async_register(DOMAIN, "hand", hand)

    async def notify(call: ServiceCall) -> None:
        if call.data["message"] == "clear_notification":
            hass.states.async_set("standin.cleared", call.data["data"]["tag"])
            return
        hass.states.async_set(
            "standin.phone",
            dt.utcnow().isoformat(),
            {
                "message": call.data["message"].strip(),
                "title": call.data["title"],
                "actions": call.data.get("data", {}).get("actions", []),
            },
        )
        log.warning("phone: %s: %s", call.data["title"], call.data["message"].strip())

    hass.services.async_register("notify", "mobile_app_phone", notify)
    hass.async_create_task(
        hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_IMPORT})
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await hass.config_entries.async_forward_entry_setups(
        entry, ["binary_sensor", "sensor"]
    )
    return True


class Shown:
    """One value of a machine, as an entity."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    key = ""

    def __init__(self, machine: Machine, key: str, name: str):
        self.machine, self.key = machine, key
        self._attr_name, self._attr_unique_id = name, f"{machine.name}-{key}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, machine.name)},
            "name": machine.name,
        }

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, f"{DOMAIN}_{self.machine.name}", self.async_write_ha_state
            )
        )
