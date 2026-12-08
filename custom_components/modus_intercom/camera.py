from __future__ import annotations

import asyncio
import logging
from time import monotonic

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, DOORS

_LOGGER = logging.getLogger(__name__)

# A dashboard polls snapshots every ~10 s per open view; each snapshot is a
# separate ffmpeg run against the HEVC stream. Requests are serialised and a
# result (including a failed attempt) is reused for this many seconds.
SNAPSHOT_CACHE_SECONDS = 5.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    entities: list[Camera] = []

    for door in hass.data[DOMAIN][entry.entry_id].get(DOORS, []):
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
        self._snapshot_lock = asyncio.Lock()
        self._snapshot: bytes | None = None
        self._snapshot_at: float | None = None
        self._attr_unique_id = f"{entry_id}_{open_id}_camera"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, open_id)},
            name=name,
        )

    async def stream_source(self) -> str:
        return self._rtsp

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        async with self._snapshot_lock:
            if (
                self._snapshot_at is not None
                and monotonic() - self._snapshot_at < SNAPSHOT_CACHE_SECONDS
            ):
                return self._snapshot
            self._snapshot = await self._capture_snapshot()
            self._snapshot_at = monotonic()
            return self._snapshot

    async def _capture_snapshot(self) -> bytes | None:
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-rtsp_transport",
                "tcp",
                "-i",
                self._rtsp,
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            image, _ = await asyncio.wait_for(
                process.communicate(),
                timeout=8,
            )
        except asyncio.TimeoutError:
            if process is not None:
                process.kill()
                await process.wait()
            _LOGGER.warning("Unable to capture image from Modus camera: timeout")
            return None
        except (OSError, RuntimeError):
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            _LOGGER.warning("Unable to capture image from Modus camera")
            return None

        if process.returncode != 0:
            _LOGGER.warning("Unable to capture image from Modus camera")
            return None
        return image
