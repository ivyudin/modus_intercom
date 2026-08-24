from __future__ import annotations

import logging

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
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
    entities: list[Camera] = []

    for door in await api.get_doors():
        open_id = door.get("open_id")
        name = door.get("name")
        rtsp = door.get("rtsp")
        if not isinstance(open_id, str) or not open_id:
            _LOGGER.warning("Modus door has no open_id")
            continue
        if not isinstance(name, str) or not name:
            _LOGGER.warning("Modus door has no name")
            continue
        if not isinstance(rtsp, str) or not rtsp:
            continue
        entities.append(ModusCamera(entry.entry_id, open_id, name, rtsp))

    async_add_entities(entities)


class ModusCamera(Camera):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_supported_features = CameraEntityFeature.STREAM
    _attr_translation_key = "camera"

    def __init__(self, entry_id: str, open_id: str, name: str, rtsp: str) -> None:
        super().__init__()
        self._rtsp = rtsp
        self._attr_unique_id = f"{entry_id}_{open_id}_camera"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, open_id)},
            name=name,
        )

    async def stream_source(self) -> str:
        return self._rtsp
