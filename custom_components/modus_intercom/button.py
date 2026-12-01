from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import ModusAPI, ModusAuthError, ModusError
from .const import API, DOMAIN, DOORS

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime_data = hass.data[DOMAIN][entry.entry_id]
    api: ModusAPI = runtime_data[API]
    entities: list[ButtonEntity] = []

    for door in runtime_data.get(DOORS, []):
        open_id = door.get("open_id")
        name = door.get("name")
        if not isinstance(open_id, str) or not open_id:
            _LOGGER.warning("Modus door has no open_id")
            continue
        if not isinstance(name, str) or not name:
            _LOGGER.warning("Modus door has no name")
            continue
        entities.append(ModusOpenDoorButton(api, entry.entry_id, open_id, name))

    async_add_entities(entities)


class ModusOpenDoorButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_icon = "mdi:lock-open"
    _attr_translation_key = "open_door"

    def __init__(
        self, api: ModusAPI, entry_id: str, open_id: str, name: str
    ) -> None:
        self._api = api
        self._open_id = open_id
        self._attr_unique_id = f"{entry_id}_{open_id}_open_door"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, open_id)},
            name=name,
        )

    async def async_press(self) -> None:
        try:
            opened = await self._api.open_door(self._open_id)
        except ModusAuthError as err:
            raise HomeAssistantError(
                "Modus session expired; re-login is required"
            ) from err
        except ModusError as err:
            raise HomeAssistantError(f"Could not open Modus door: {err}") from err
        if not opened:
            raise HomeAssistantError("Modus refused to open the door")
