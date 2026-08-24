from __future__ import annotations

from types import MappingProxyType
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "modus_intercom"
BASE_URL: Final = "https://api.modus-omsk.ru"
API: Final = "api"

CONF_PHONE_NUMBER: Final = "phone_number"
CONF_CONFIRM_CODE: Final = "confirm_code"

PARAM_SESSION_ID: Final = "session_id"
PARAM_DEVICE_ID: Final = "device_id"

SESSION_ID_COOKIE: Final = "session_id"

MODUS_HEADERS: Final = MappingProxyType(
    {
        "X-Api-Version": "2",
        "X-DeviceInfo": "CPH2487 (CPH2487_14.0.0.805(EX01))",
        "X-OSInfo": "14 (34)",
        "X-AppVersion": "1.4.51 (1405100)",
        "X-AppBuildDateTime": "2026-08-06T10:35:55.192",
        "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 14; CPH2487 Build/UKQ1.231108.001)",
    }
)

PLATFORMS: list[Platform] = [Platform.BUTTON, Platform.CAMERA]
