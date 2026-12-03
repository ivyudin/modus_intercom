from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, DOORS, SIP_STATUS
from .entity import ModusCallEntity, call_entity_doors
from .runtime_status import SIP_STATES, SipStatus, signal_sip_status


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime_data = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [
        ModusSipStatusSensor(entry.entry_id, runtime_data[SIP_STATUS])
    ]
    entities.extend(
        ModusLastCallSensor(entry.entry_id, open_id, name, device_ip)
        for open_id, name, device_ip in call_entity_doors(runtime_data.get(DOORS, []))
    )
    async_add_entities(entities)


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


class ModusSipStatusSensor(SensorEntity):
    """Account-level SIP health: is HA able to receive calls right now."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = SIP_STATES
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:phone-check"
    _attr_translation_key = "sip_status"

    def __init__(self, entry_id: str, status: SipStatus) -> None:
        self._entry_id = entry_id
        self._status = status
        self._attr_unique_id = f"{entry_id}_sip_status"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="Modus Intercom",
            manufacturer="Модус",
            model="SIP-аккаунт",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> str:
        return self._status.state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self._status.as_dict()
        return {
            "last_registered_at": data["last_registered_at"],
            "last_error": data["last_error"],
            "reconnects": data["reconnects"],
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_sip_status(self._entry_id),
                self.async_write_ha_state,
            )
        )
