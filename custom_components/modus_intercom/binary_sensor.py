from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import CALL_STATE_TIMEOUT, DOMAIN, DOORS
from .entity import ModusCallEntity, call_entity_doors


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    doors = hass.data[DOMAIN][entry.entry_id].get(DOORS, [])
    async_add_entities(
        ModusIncomingCallBinarySensor(entry.entry_id, open_id, name, device_ip)
        for open_id, name, device_ip in call_entity_doors(doors)
    )


class ModusIncomingCallBinarySensor(ModusCallEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.SOUND
    _attr_icon = "mdi:phone-incoming"
    _attr_translation_key = "incoming_call"

    def __init__(
        self, entry_id: str, open_id: str, name: str, device_ip: str
    ) -> None:
        super().__init__(entry_id, open_id, name, device_ip, "incoming_call")
        self._reset_timer: Callable[[], None] | None = None
        self._attr_is_on = False

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_reset_timer()
        await super().async_will_remove_from_hass()

    @callback
    def _handle_incoming_call(self, event: Event) -> None:
        self._attr_is_on = True
        self.async_write_ha_state()
        self._cancel_reset_timer()
        self._reset_timer = async_call_later(
            self.hass, CALL_STATE_TIMEOUT, self._reset_state
        )

    @callback
    def _handle_call_ended(self, event: Event) -> None:
        self._reset_state(None)

    @callback
    def _reset_state(self, _now: datetime | None) -> None:
        self._cancel_reset_timer()
        if self._attr_is_on:
            self._attr_is_on = False
            self.async_write_ha_state()

    def _cancel_reset_timer(self) -> None:
        if self._reset_timer is not None:
            self._reset_timer()
            self._reset_timer = None
