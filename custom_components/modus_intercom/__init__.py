from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.typing import ConfigType

from .api import ModusAPI, ModusAuthError, ModusConnectionError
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
    SIP_STATUS,
    SIP_TASK,
)
from .runtime_status import (
    SIP_STATE_CREDENTIALS_REJECTED,
    SIP_STATE_SESSION_EXPIRED,
    SIP_STATE_WAITING_PROFILE,
    SipStatus,
    signal_sip_status,
)
from .services import async_setup_services
from .sip import ModusSIPClient, SIPAuthenticationError, normalize_device_ip

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    # Services live at integration level so automations validate even while
    # an entry is not loaded (e.g. waiting for re-login).
    async_setup_services(hass)
    return True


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

    try:
        doors = await api.get_doors()
    except ModusAuthError as err:
        await api.close()
        raise ConfigEntryAuthFailed("Modus session expired") from err
    except ModusConnectionError as err:
        await api.close()
        raise ConfigEntryNotReady(f"Could not load Modus doors: {err}") from err

    runtime_data: dict[str, Any] = {API: api, DOORS: doors, SIP_STATUS: SipStatus()}
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = runtime_data
    try:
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


def _auth_failure_callback(
    hass: HomeAssistant, entry: ConfigEntry
) -> Callable[[], None]:
    """Невалидная сессия → HA сам поднимает reauth-флоу для этого entry."""

    @callback
    def _start_reauth() -> None:
        # Во время setup reauth поднимет сам HA из ConfigEntryAuthFailed.
        if entry.state is ConfigEntryState.LOADED:
            entry.async_start_reauth(hass)

    return _start_reauth


async def _async_get_sip_credentials(
    api: ModusAPI,
) -> tuple[str, str, str] | None:
    """SIP-креды из профиля; None — сессия протухла (reauth уже поднят)."""
    while True:
        try:
            credentials = _sip_credentials(await api.get_me())
        except ModusAuthError:
            return None
        except ModusConnectionError as err:
            _LOGGER.warning(
                "Could not load Modus profile (%s); retrying in %s seconds",
                err,
                SIP_CREDENTIAL_RETRY_INTERVAL,
            )
        else:
            if credentials is not None:
                return credentials
            _LOGGER.warning(
                "Modus SIP credentials are unavailable; retrying in %s seconds",
                SIP_CREDENTIAL_RETRY_INTERVAL,
            )
        await asyncio.sleep(SIP_CREDENTIAL_RETRY_INTERVAL)


async def _async_run_sip(
    hass: HomeAssistant,
    entry: ConfigEntry,
    api: ModusAPI,
    runtime_data: dict[str, Any],
) -> None:
    doors = runtime_data.get(DOORS, [])
    status: SipStatus = runtime_data[SIP_STATUS]

    @callback
    def set_state(state: str, error: str | None = None) -> None:
        status.update(state, error)
        async_dispatcher_send(hass, signal_sip_status(entry.entry_id))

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

    rejected: tuple[str, str, str] | None = None
    while True:
        set_state(SIP_STATE_WAITING_PROFILE)
        credentials = await _async_get_sip_credentials(api)
        if credentials is None:
            set_state(SIP_STATE_SESSION_EXPIRED, "Modus session expired")
            _LOGGER.warning(
                "Modus session expired; SIP client stopped until re-login"
            )
            return
        if credentials == rejected:
            _LOGGER.warning(
                "Modus profile still returns rejected SIP credentials; "
                "retrying in %s seconds",
                SIP_CREDENTIAL_RETRY_INTERVAL,
            )
            await asyncio.sleep(SIP_CREDENTIAL_RETRY_INTERVAL)
            rejected = None
            continue

        sip_ip, sip_login, sip_password = credentials
        client = ModusSIPClient(
            sip_ip,
            sip_login,
            sip_password,
            on_incoming_call=on_incoming_call,
            on_call_ended=on_call_ended,
            on_state_change=set_state,
        )
        runtime_data[SIP_CLIENT] = client
        try:
            await client.async_run()
            return
        except SIPAuthenticationError as err:
            set_state(SIP_STATE_CREDENTIALS_REJECTED, str(err))
            _LOGGER.warning("%s; reloading SIP credentials from Modus profile", err)
            rejected = credentials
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


def _sip_credentials(response: dict[str, Any]) -> tuple[str, str, str] | None:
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
    data = {"config_entry_id": entry.entry_id, "device_ip": normalized_device_ip}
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
