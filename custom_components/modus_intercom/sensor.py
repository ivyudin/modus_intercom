from __future__ import annotations

from homeassistant.components.sensor import RestoreSensor, SensorDeviceClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, DOORS
from .entity import ModusCallEntity, call_entity_doors


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    doors = hass.data[DOMAIN][entry.entry_id].get(DOORS, [])
    async_add_entities(
        ModusLastCallSensor(entry.entry_id, open_id, name, device_ip)
        for open_id, name, device_ip in call_entity_doors(doors)
    )


class ModusLastCallSensor(ModusCallEntity, RestoreSensor):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:phone-clock"
    _attr_translation_key = "last_call"

    def __init__(
        self, entry_id: str, open_id: str, name: str, device_ip: str
    ) -> None:
        super().__init__(entry_id, open_id, name, device_ip, "last_call")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_sensor_data()) is not None:
            self._attr_native_value = last.native_value

    @callback
    def _handle_incoming_call(self, event: Event) -> None:
        self._attr_native_value = event.time_fired
        self.async_write_ha_state()
