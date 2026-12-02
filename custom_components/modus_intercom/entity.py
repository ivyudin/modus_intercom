from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

from homeassistant.core import Event, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, EVENT_CALL_ENDED, EVENT_INCOMING_CALL
from .sip import normalize_device_ip

_LOGGER = logging.getLogger(__name__)


def call_entity_doors(
    doors: list[dict[str, Any]],
) -> Iterator[tuple[str, str, str]]:
    """(open_id, name, device_ip) of doors whose calls can be matched."""
    for door in doors:
        open_id = door.get("open_id")
        name = door.get("name")
        device_ip = normalize_device_ip(door.get("device_ip"))
        if not isinstance(open_id, str) or not open_id:
            _LOGGER.warning("Modus door has no open_id for call entities")
            continue
        if not isinstance(name, str) or not name:
            _LOGGER.warning("Modus door has no name for call entities")
            continue
        if not device_ip:
            _LOGGER.warning("Modus door %s has no device IP", name)
            continue
        yield open_id, name, device_ip


class ModusCallEntity(Entity):
    """Door entity driven by call events of its own config entry and door."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, entry_id: str, open_id: str, name: str, device_ip: str, key: str
    ) -> None:
        self._entry_id = entry_id
        self._device_ip = device_ip
        self._attr_unique_id = f"{entry_id}_{open_id}_{key}"
        self._attr_extra_state_attributes = {"device_ip": device_ip}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, open_id)},
            name=name,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        for event_type in (EVENT_INCOMING_CALL, EVENT_CALL_ENDED):
            self.async_on_remove(
                self.hass.bus.async_listen(event_type, self._dispatch_call_event)
            )

    @callback
    def _dispatch_call_event(self, event: Event) -> None:
        if (
            event.data.get("config_entry_id") != self._entry_id
            or normalize_device_ip(event.data.get("device_ip")) != self._device_ip
        ):
            return
        if event.event_type == EVENT_INCOMING_CALL:
            self._handle_incoming_call(event)
        else:
            self._handle_call_ended(event)

    @callback
    def _handle_incoming_call(self, event: Event) -> None:
        """Handle an incoming call at this door."""

    @callback
    def _handle_call_ended(self, event: Event) -> None:
        """Handle the end of a call at this door."""
