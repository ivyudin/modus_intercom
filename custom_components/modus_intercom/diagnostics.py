"""Diagnostics: integration state only, no credentials, phone, addresses or URLs."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    API,
    CONF_PHONE_NUMBER,
    DOMAIN,
    DOORS,
    PARAM_CLIENT_ID,
    PARAM_DEVICE_ID,
    PARAM_SESSION_ID,
    SIP_CLIENT,
    SIP_STATUS,
)

TO_REDACT = {CONF_PHONE_NUMBER, PARAM_SESSION_ID, PARAM_DEVICE_ID, PARAM_CLIENT_ID}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    api = runtime.get(API)
    status = runtime.get(SIP_STATUS)
    client = runtime.get(SIP_CLIENT)
    return {
        "entry": {
            "version": entry.version,
            "state": str(entry.state),
            "data": async_redact_data(dict(entry.data), TO_REDACT),
        },
        "api": {"session_valid": api.session_valid if api is not None else None},
        "doors": [
            {
                "has_open_id": bool(door.get("open_id")),
                "has_rtsp": bool(door.get("rtsp")),
                "has_device_ip": bool(door.get("device_ip")),
            }
            for door in runtime.get(DOORS, [])
        ],
        "sip": {
            **(status.as_dict() if status is not None else {}),
            "client_running": client is not None,
            "registered": bool(client is not None and client.registered),
        },
    }
