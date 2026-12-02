from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .api import ModusAPI, ModusAuthError, ModusError
from .const import API, DOMAIN

if TYPE_CHECKING:
    # HA 2026.11+ aliases voluptuous to probatio at runtime; older HA has
    # only voluptuous, so the runtime import must stay voluptuous.
    import probatio as vol
else:
    import voluptuous as vol

SERVICE_OPEN_DOOR = "open_door"
ATTR_DEVICE_ID = "device_id"

OPEN_DOOR_SCHEMA = vol.Schema({vol.Required(ATTR_DEVICE_ID): cv.string})


async def async_open_door(api: ModusAPI, open_id: str) -> None:
    """Open a door; failures surface in the UI and automation traces."""
    try:
        opened = await api.open_door(open_id)
    except ModusAuthError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="session_expired"
        ) from err
    except ModusError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="open_failed",
            translation_placeholders={"error": str(err)},
        ) from err
    if not opened:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="open_refused"
        )


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    async def _async_open_door(call: ServiceCall) -> None:
        device = dr.async_get(hass).async_get(call.data[ATTR_DEVICE_ID])
        open_id = (
            next(
                (value for domain, value in device.identifiers if domain == DOMAIN),
                None,
            )
            if device is not None
            else None
        )
        if device is None or open_id is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="device_not_found"
            )
        loaded = hass.data.get(DOMAIN, {})
        entry_id = next(
            (entry_id for entry_id in device.config_entries if entry_id in loaded),
            None,
        )
        if entry_id is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="entry_not_loaded"
            )
        await async_open_door(loaded[entry_id][API], open_id)

    hass.services.async_register(
        DOMAIN, SERVICE_OPEN_DOOR, _async_open_door, schema=OPEN_DOOR_SCHEMA
    )
