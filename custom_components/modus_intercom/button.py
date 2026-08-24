from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import ModusAPI
from .const import API, DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    api: ModusAPI = hass.data[DOMAIN][entry.entry_id][API]
    entities: list[ButtonEntity] = []

    for device in await api.get_devices():
        device_id = device.get("device_id")
        if not isinstance(device_id, str) or not device_id:
            _LOGGER.warning("Modus device has no device_id")
            continue
        # TODO: Use the provider's device-name field when its response schema is known.
        entities.append(ModusOpenDoorButton(api, entry.entry_id, device_id))

    async_add_entities(entities)


class ModusOpenDoorButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_icon = "mdi:lock-open"
    _attr_translation_key = "open_door"

    def __init__(self, api: ModusAPI, entry_id: str, device_id: str) -> None:
        self._api = api
        self._device_id = device_id
        self._attr_unique_id = f"{entry_id}_{device_id}_open_door"

    async def async_press(self) -> None:
        if not await self._api.open_door(self._device_id):
            _LOGGER.error("Failed to open Modus door %s", self._device_id)
