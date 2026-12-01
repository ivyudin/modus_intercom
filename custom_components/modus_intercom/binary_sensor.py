from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import (
    CALL_STATE_TIMEOUT,
    DOMAIN,
    DOORS,
    EVENT_CALL_ENDED,
    EVENT_INCOMING_CALL,
)
from .sip import normalize_device_ip

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    doors = hass.data[DOMAIN][entry.entry_id].get(DOORS, [])
    entities: list[BinarySensorEntity] = []

    for door in doors:
        open_id = door.get("open_id")
        name = door.get("name")
        device_ip = normalize_device_ip(door.get("device_ip"))
        if not isinstance(open_id, str) or not open_id:
            _LOGGER.warning("Modus door has no open_id for call sensor")
            continue
        if not isinstance(name, str) or not name:
            _LOGGER.warning("Modus door has no name for call sensor")
            continue
        if not device_ip:
            _LOGGER.warning("Modus door %s has no device IP", name)
            continue
        entities.append(
            ModusIncomingCallBinarySensor(
                hass,
                entry.entry_id,
                open_id,
                name,
                device_ip,
            )
        )

    async_add_entities(entities)


class ModusIncomingCallBinarySensor(BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = BinarySensorDeviceClass.SOUND
    _attr_icon = "mdi:phone-incoming"
    _attr_translation_key = "incoming_call"

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        open_id: str,
        name: str,
        device_ip: str,
    ) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._device_ip = device_ip
        self._reset_timer: Callable[[], None] | None = None
        self._listeners: list[Callable[[], None]] = []
        self._attr_is_on = False
        self._attr_unique_id = f"{entry_id}_{open_id}_incoming_call"
        self._attr_extra_state_attributes = {"device_ip": device_ip}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, open_id)},
            name=name,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._listeners = [
            self._hass.bus.async_listen(
                EVENT_INCOMING_CALL, self._handle_incoming_call
            ),
            self._hass.bus.async_listen(EVENT_CALL_ENDED, self._handle_call_ended),
        ]

    async def async_will_remove_from_hass(self) -> None:
        for listener in self._listeners:
            listener()
        self._listeners.clear()
        self._cancel_reset_timer()
        await super().async_will_remove_from_hass()

    def _is_own_event(self, event: Event) -> bool:
        return (
            event.data.get("config_entry_id") == self._entry_id
            and normalize_device_ip(event.data.get("device_ip")) == self._device_ip
        )

    @callback
    def _handle_incoming_call(self, event: Event) -> None:
        if not self._is_own_event(event):
            return
        self._attr_is_on = True
        self.async_write_ha_state()
        self._cancel_reset_timer()
        self._reset_timer = async_call_later(
            self._hass, CALL_STATE_TIMEOUT, self._reset_state
        )

    @callback
    def _handle_call_ended(self, event: Event) -> None:
        if not self._is_own_event(event):
            return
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
