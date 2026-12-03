from __future__ import annotations

from types import MappingProxyType
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "modus_intercom"
BASE_URL: Final = "https://api.modus-omsk.ru"
API: Final = "api"
DOORS: Final = "doors"
SIP_CLIENT: Final = "sip_client"
SIP_TASK: Final = "sip_task"
SIP_STATUS: Final = "sip_status"

EVENT_INCOMING_CALL: Final = "modus_intercom_incoming_call"
EVENT_CALL_ENDED: Final = "modus_intercom_call_ended"

SIP_PORT: Final = 5060
SIP_REGISTER_EXPIRES: Final = 3600
SIP_CONNECT_TIMEOUT: Final = 10
SIP_RESPONSE_TIMEOUT: Final = 10
SIP_RECONNECT_DELAY: Final = 30
SIP_RECONNECT_MAX_DELAY: Final = 300
SIP_CREDENTIAL_RETRY_INTERVAL: Final = 300
SIP_KEEPALIVE_INTERVAL: Final = 30
SIP_MAX_AUTH_ATTEMPTS: Final = 2
SIP_UNREGISTER_TIMEOUT: Final = 3
SIP_MAX_CALL_DURATION: Final = 120
CALL_STATE_TIMEOUT: Final = 120

CONF_PHONE_NUMBER: Final = "phone_number"
CONF_CONFIRM_CODE: Final = "confirm_code"

PARAM_SESSION_ID: Final = "session_id"
PARAM_DEVICE_ID: Final = "device_id"
PARAM_CLIENT_ID: Final = "client_id"

SESSION_ID_COOKIE: Final = "session_id"

# Конверт Модуса: {"code":0,"message":"ok","data":...}. Ненулевой code с этими
# признаками означает протухшую сессию — эквивалент HTTP 401.
AUTH_ERROR_CODES: Final = frozenset({401, 403})
AUTH_ERROR_MARKERS: Final = (
    "session",
    "сесси",
    "unauthorized",
    "unauthenticated",
    "не авториз",
    "неавториз",
    "войдите",
    "token",
    "токен",
)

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

PLATFORMS: list[Platform] = [
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
]
