from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback

if TYPE_CHECKING:
    # HA 2026.11+ aliases voluptuous to probatio at runtime; older HA has
    # only voluptuous, so the runtime import must stay voluptuous.
    import probatio as vol
else:
    import voluptuous as vol

from .api import ModusAPI
from .const import (
    CONF_CONFIRM_CODE,
    CONF_PHONE_NUMBER,
    DOMAIN,
    PARAM_CLIENT_ID,
    PARAM_DEVICE_ID,
    PARAM_SESSION_ID,
)


class ModusConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._api = ModusAPI()
        self._phone_number: str | None = None
        self._request_code_token: str | None = None
        self._reauth_entry: config_entries.ConfigEntry | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            self._phone_number = self._normalize_phone(
                user_input[CONF_PHONE_NUMBER]
            )
            await self.async_set_unique_id(self._phone_number)
            self._abort_if_unique_id_configured()

            self._request_code_token = await self._api.request_login(
                self._phone_number
            )
            if self._request_code_token is not None:
                return await self.async_step_confirm()
            errors["base"] = "authorization_failed"

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_PHONE_NUMBER): str}),
            errors=errors,
        )

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            if self._phone_number is None or self._request_code_token is None:
                return await self.async_step_user()

            if await self._api.login(
                user_input[CONF_CONFIRM_CODE], self._request_code_token
            ):
                data = {
                    CONF_PHONE_NUMBER: self._phone_number,
                    PARAM_SESSION_ID: self._api.session_id,
                    PARAM_DEVICE_ID: self._api.device_id,
                    PARAM_CLIENT_ID: self._api.client_id,
                }
                await self._api.close()
                return self.async_create_entry(title=self._phone_number, data=data)
            errors["base"] = "confirmation_failed"

        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({vol.Required(CONF_CONFIRM_CODE): str}),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        if self._reauth_entry is None:
            return self.async_abort(reason="reauth_failed")

        # Телефон берём из entry — вводить заново не нужно.
        phone = entry_data.get(CONF_PHONE_NUMBER) or self._reauth_entry.unique_id
        self._phone_number = (
            self._normalize_phone(phone) if isinstance(phone, str) and phone else None
        )
        # X-DeviceId сохраняем прежний, чтобы Модус видел то же устройство.
        stored_device_id = entry_data.get(PARAM_DEVICE_ID)
        if isinstance(stored_device_id, str) and stored_device_id:
            self._api.device_id = stored_device_id
        self._request_code_token = None
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._reauth_entry is None:
            return self.async_abort(reason="reauth_failed")
        if not self._phone_number:
            return self.async_abort(reason="reauth_failed")

        errors: dict[str, str] = {}
        # Flash-call только по нажатию: флоу создаётся в момент протухания
        # сессии, а код живёт 60 с — пользователь может быть не у телефона.
        if user_input is not None:
            self._request_code_token = await self._api.request_login(
                self._phone_number
            )
            if self._request_code_token is not None:
                return await self.async_step_reauth_code()
            errors["base"] = "authorization_failed"

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({}),
            description_placeholders={"phone_number": self._phone_number},
            errors=errors,
        )

    async def async_step_reauth_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._reauth_entry is None or self._phone_number is None:
            return self.async_abort(reason="reauth_failed")
        if self._request_code_token is None:
            return await self.async_step_reauth_confirm()

        if user_input is not None:
            if await self._api.login(
                user_input[CONF_CONFIRM_CODE], self._request_code_token
            ):
                data = {
                    **self._reauth_entry.data,
                    CONF_PHONE_NUMBER: self._phone_number,
                    PARAM_SESSION_ID: self._api.session_id,
                    PARAM_DEVICE_ID: self._api.device_id,
                    PARAM_CLIENT_ID: self._api.client_id,
                }
                await self._api.close()
                return self.async_update_reload_and_abort(
                    self._reauth_entry,
                    data=data,
                    reason="reauth_successful",
                )
            # Новый код — только через новый flash-call по кнопке.
            self._request_code_token = None
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=vol.Schema({}),
                description_placeholders={"phone_number": self._phone_number},
                errors={"base": "confirmation_failed"},
            )

        return self.async_show_form(
            step_id="reauth_code",
            data_schema=vol.Schema({vol.Required(CONF_CONFIRM_CODE): str}),
            description_placeholders={"phone_number": self._phone_number},
        )

    @callback
    def async_remove(self) -> None:
        """Флоу прерван/завершён — не оставляем висеть aiohttp-сессию."""
        self.hass.async_create_background_task(
            self._api.close(), f"{DOMAIN}_config_flow_close"
        )

    @staticmethod
    def _normalize_phone(phone: str) -> str:
        """Привести телефон к +7XXXXXXXXXX (Россия).

        Этот же вид уходит в request_login и становится unique_id, поэтому
        «8 (999)…» и «+7 999…» обязаны схлопываться в одну запись.
        """
        digits = re.sub(r"\D", "", phone)
        if len(digits) == 11 and digits[0] == "8":   # 8XXXXXXXXXX -> 7XXXXXXXXXX
            digits = "7" + digits[1:]
        elif len(digits) == 10:                       # XXXXXXXXXX (без кода) -> +7
            digits = "7" + digits
        return f"+{digits}"
