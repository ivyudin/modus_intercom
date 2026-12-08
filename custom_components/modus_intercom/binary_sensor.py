from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import CALL_STATE_TIMEOUT, DOMAIN, DOORS, SIP_STATUS
from .entity import ModusCallEntity, call_entity_doors
from .runtime_status import SIP_STATE_REGISTERED, SipStatus, signal_sip_status


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime_data = hass.data[DOMAIN][entry.entry_id]
    status: SipStatus = runtime_data[SIP_STATUS]
    async_add_entities(
        ModusIncomingCallBinarySensor(
            entry.entry_id, open_id, name, device_ip, status
        )
        for open_id, name, device_ip in call_entity_doors(
            runtime_data.get(DOORS, [])
        )
    )


class ModusIncomingCallBinarySensor(ModusCallEntity, BinarySensorEntity):
    """On while a call rings; unavailable while SIP is not registered,
    because then calls cannot reach Home Assistant at all."""

    _attr_device_class = BinarySensorDeviceClass.SOUND
    _attr_icon = "mdi:phone-incoming"
    _attr_translation_key = "incoming_call"

    def __init__(
        self,
        entry_id: str,
        open_id: str,
        name: str,
        device_ip: str,
        status: SipStatus,
    ) -> None:
        super().__init__(entry_id, open_id, name, device_ip, "incoming_call")
        self._status = status
        self._reset_timer: Callable[[], None] | None = None
        self._attr_is_on = False

    @property
    def available(self) -> bool:
        return self._status.state == SIP_STATE_REGISTERED

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_sip_status(self._entry_id),
                self.async_write_ha_state,
            )
        )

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
