from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er

from .api import ModusAPI
from .const import (
    API,
    DOMAIN,
    DOORS,
    EVENT_CALL_ENDED,
    EVENT_INCOMING_CALL,
    PARAM_CLIENT_ID,
    PARAM_DEVICE_ID,
    PARAM_SESSION_ID,
    PLATFORMS,
    SIP_CLIENT,
    SIP_CREDENTIAL_RETRY_INTERVAL,
    SIP_TASK,
)
from .sip import ModusSIPClient, normalize_device_ip

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    api = ModusAPI(
        session_id=entry.data.get(PARAM_SESSION_ID),
        device_id=entry.data.get(PARAM_DEVICE_ID),
        client_id=entry.data.get(PARAM_CLIENT_ID),
    )
    api.set_auth_failure_callback(_auth_failure_callback(hass, entry))

    if entry.data.get(PARAM_DEVICE_ID) != api.device_id:
        data = dict(entry.data)
        data[PARAM_DEVICE_ID] = api.device_id
        hass.config_entries.async_update_entry(entry, data=data)

    if not api.session_valid:
        await api.close()
        raise ConfigEntryAuthFailed("Modus session_id is missing")

    runtime_data: dict[str, Any] = {API: api}
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = runtime_data
    try:
        runtime_data[DOORS] = await api.get_doors()
        if not api.session_valid:
            raise ConfigEntryAuthFailed("Modus session expired")
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        task = entry.async_create_background_task(
            hass,
            _async_run_sip(hass, entry, api, runtime_data),
            f"{DOMAIN}_sip",
        )
        runtime_data[SIP_TASK] = task
    except Exception:
        await _async_stop_sip(runtime_data)
        await api.close()
        hass.data[DOMAIN].pop(entry.entry_id, None)
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    runtime_data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unloaded:
        return False

    await _async_stop_sip(runtime_data)
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    api = runtime_data.get(API)
    if api is not None:
        await api.close()
    return True


def _auth_failure_callback(hass: HomeAssistant, entry: ConfigEntry):
    """Невалидная сессия → HA сам поднимает reauth-флоу для этого entry."""

    @callback
    def _start_reauth() -> None:
        entry.async_start_reauth(hass)

    return _start_reauth


async def _async_run_sip(
    hass: HomeAssistant,
    entry: ConfigEntry,
    api: ModusAPI,
    runtime_data: dict[str, Any],
) -> None:
    while True:
        profile_response = await api.get_me()
        credentials = _sip_credentials(profile_response)
        if credentials is not None:
            break
        if not api.session_valid:
            # Сессия протухла: молча ретраить бессмысленно, нужен перелогин.
            _LOGGER.warning(
                "Modus session expired; SIP client stopped until re-login"
            )
            entry.async_start_reauth(hass)
            return
        _LOGGER.warning(
            "Modus SIP credentials are unavailable; retrying in %s seconds",
            SIP_CREDENTIAL_RETRY_INTERVAL,
        )
        await asyncio.sleep(SIP_CREDENTIAL_RETRY_INTERVAL)

    sip_ip, sip_login, sip_password = credentials
    doors = runtime_data.get(DOORS, [])

    @callback
    def on_incoming_call(device_ip: str) -> None:
        hass.bus.async_fire(
            EVENT_INCOMING_CALL,
            _call_event_data(hass, entry, doors, device_ip),
        )

    @callback
    def on_call_ended(device_ip: str) -> None:
        hass.bus.async_fire(
            EVENT_CALL_ENDED,
            _call_event_data(hass, entry, doors, device_ip),
        )

    client = ModusSIPClient(
        sip_ip,
        sip_login,
        sip_password,
        on_incoming_call=on_incoming_call,
        on_call_ended=on_call_ended,
    )
    runtime_data[SIP_CLIENT] = client
    try:
        await client.async_run()
    finally:
        await client.async_stop()
        if runtime_data.get(SIP_CLIENT) is client:
            runtime_data.pop(SIP_CLIENT, None)


async def _async_stop_sip(runtime_data: dict[str, Any]) -> None:
    client = runtime_data.get(SIP_CLIENT)
    if isinstance(client, ModusSIPClient):
        try:
            await client.async_stop()
        except Exception:
            _LOGGER.debug("Exception while stopping Modus SIP client", exc_info=True)

    task = runtime_data.get(SIP_TASK)
    if isinstance(task, asyncio.Task) and task is not asyncio.current_task():
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            _LOGGER.debug("Exception in Modus SIP task", exc_info=True)
    runtime_data.pop(SIP_CLIENT, None)
    runtime_data.pop(SIP_TASK, None)


def _sip_credentials(
    response: dict[str, Any] | None,
) -> tuple[str, str, str] | None:
    if not isinstance(response, dict):
        return None
    nested_data = response.get("data")
    profile = nested_data if isinstance(nested_data, dict) else response
    values = (
        profile.get("sip_ip"),
        profile.get("sip_login"),
        profile.get("sip_password"),
    )
    if not all(isinstance(value, (str, int)) and str(value).strip() for value in values):
        return None
    sip_ip, sip_login, sip_password = values
    return (
        str(sip_ip).strip(),
        str(sip_login).strip(),
        str(sip_password).strip(),
    )


def _call_event_data(
    hass: HomeAssistant,
    entry: ConfigEntry,
    doors: list[dict[str, Any]],
    device_ip: str,
) -> dict[str, str]:
    normalized_device_ip = normalize_device_ip(device_ip)
    data = {"device_ip": normalized_device_ip}
    door = next(
        (
            item
            for item in doors
            if normalize_device_ip(item.get("device_ip")) == normalized_device_ip
        ),
        None,
    )
    if door is None:
        return data

    open_id = door.get("open_id")
    if not isinstance(open_id, str) or not open_id:
        return data

    registry = er.async_get(hass)
    camera_entity_id = registry.async_get_entity_id(
        Platform.CAMERA,
        DOMAIN,
        f"{entry.entry_id}_{open_id}_camera",
    )
    door_entity_id = registry.async_get_entity_id(
        Platform.BUTTON,
        DOMAIN,
        f"{entry.entry_id}_{open_id}_open_door",
    )
    if camera_entity_id:
        data["camera_entity_id"] = camera_entity_id
    if door_entity_id:
        data["door_entity_id"] = door_entity_id
    if entity_id := camera_entity_id or door_entity_id:
        data["entity_id"] = entity_id
    return data
