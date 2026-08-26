from __future__ import annotations

import re
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult

from .api import ModusAPI
from .const import (
    CONF_CONFIRM_CODE,
    CONF_PHONE_NUMBER,
    DOMAIN,
    PARAM_DEVICE_ID,
    PARAM_SESSION_ID,
)


class ModusConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._api = ModusAPI()
        self._phone_number: str | None = None
        self._request_code_token: str | None = None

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
                }
                await self._api.close()
                return self.async_create_entry(title=self._phone_number, data=data)
            errors["base"] = "confirmation_failed"

        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({vol.Required(CONF_CONFIRM_CODE): str}),
            errors=errors,
        )

    @staticmethod
    def _normalize_phone(phone: str) -> str:
        return f"+{re.sub(r'\D', '', phone)}"
