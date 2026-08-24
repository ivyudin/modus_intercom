from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api import ModusAPI
from .const import API, DOMAIN, PARAM_DEVICE_ID, PARAM_SESSION_ID, PLATFORMS


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    api = ModusAPI(
        session_id=entry.data.get(PARAM_SESSION_ID),
        device_id=entry.data.get(PARAM_DEVICE_ID),
    )

    if entry.data.get(PARAM_DEVICE_ID) != api.device_id:
        data = dict(entry.data)
        data[PARAM_DEVICE_ID] = api.device_id
        hass.config_entries.async_update_entry(entry, data=data)

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {API: api}
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await api.close()
        hass.data[DOMAIN].pop(entry.entry_id, None)
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unloaded:
        return False

    entry_data = hass.data.get(DOMAIN, {}).pop(entry.entry_id, {})
    api = entry_data.get(API)
    if api is not None:
        await api.close()
    return True
