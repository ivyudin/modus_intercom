from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp

from .const import (
    AUTH_ERROR_CODES,
    AUTH_ERROR_MARKERS,
    BASE_URL,
    MODUS_HEADERS,
    SESSION_ID_COOKIE,
)

_LOGGER = logging.getLogger(__name__)


def _device_ip(raw_device_id: Any, rtsp: Any) -> str | None:
    if isinstance(raw_device_id, str) and raw_device_id.strip():
        return raw_device_id.strip()
    if not isinstance(rtsp, str) or not rtsp:
        return None
    try:
        parsed = urlsplit(rtsp)
        host = parsed.hostname
        if not host:
            return None
        if ":" in host:
            host = f"[{host}]"
        return f"{host}:{parsed.port}" if parsed.port is not None else host
    except ValueError:
        return None


class ModusAPI:
    def __init__(
        self,
        *,
        session_id: str | None = None,
        device_id: str | None = None,
        client_id: int | None = None,
        base_url: str = BASE_URL,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.device_id = device_id or str(uuid4())
        self.session_id = session_id
        self.client_id = client_id
        self._session_invalid = False
        self._auth_failure_logged = False
        self._on_auth_failure: Callable[[], None] | None = None
        self._session: aiohttp.ClientSession | None = None
        self._closed = False

    @property
    def session_valid(self) -> bool:
        return bool(self.session_id and not self._session_invalid)

    def set_auth_failure_callback(self, callback: Callable[[], None] | None) -> None:
        """Колбэк на невалидную сессию: HA поднимает reauth-флоу."""
        self._on_auth_failure = callback

    async def close(self) -> None:
        self._closed = True
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._closed:
            raise RuntimeError("Client is closed")
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30)
            )
        return self._session

    def _headers(self, *, json_payload: bool = False) -> dict[str, str]:
        headers = dict(MODUS_HEADERS)
        headers["X-DeviceId"] = self.device_id
        if json_payload:
            headers["Content-Type"] = "application/json"
        if self.session_valid:
            headers["Cookie"] = f"{SESSION_ID_COOKIE}={self.session_id}"
        return headers

    def _mark_session_invalid(self, reason: str, *, notify: bool = True) -> None:
        self._session_invalid = True
        self.session_id = None
        if notify:
            self._notify_auth_failure(reason)

    def _notify_auth_failure(self, reason: str) -> None:
        if not self._auth_failure_logged:
            self._auth_failure_logged = True
            _LOGGER.warning("Modus session is not valid (%s); re-login required", reason)
        if self._on_auth_failure is None:
            return
        try:
            self._on_auth_failure()
        except Exception:  # noqa: BLE001 - колбэк не должен ломать запрос
            _LOGGER.debug("Modus auth failure callback raised", exc_info=True)

    @staticmethod
    def _is_auth_error(body: Any) -> bool:
        """Ненулевой code конверта с признаком протухшей сессии."""
        if not isinstance(body, dict):
            return False
        code = body.get("code")
        if not isinstance(code, int) or isinstance(code, bool) or code == 0:
            return False
        if code in AUTH_ERROR_CODES:
            return True
        message = body.get("message")
        if not isinstance(message, str):
            return False
        lowered = message.lower()
        return any(marker in lowered for marker in AUTH_ERROR_MARKERS)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        requires_session: bool = False,
    ) -> Any | None:
        if requires_session and not self.session_valid:
            self._notify_auth_failure("no session_id")
            return None

        try:
            session = await self._ensure_session()
            async with session.request(
                method,
                f"{self.base_url}{path}",
                headers=self._headers(json_payload=payload is not None),
                json=payload,
            ) as response:
                if response.status == 401:
                    self._mark_session_invalid(f"HTTP 401 on {path}")
                    return None
                if not 200 <= response.status < 300:
                    _LOGGER.error(
                        "Modus request failed: %s %s returned HTTP %s",
                        method,
                        path,
                        response.status,
                    )
                    return None
                body = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            _LOGGER.error("Modus request failed: %s %s: %s", method, path, err)
            return None

        if requires_session and self._is_auth_error(body):
            self._mark_session_invalid(f"envelope auth error on {path}")
            return None
        return body

    async def request_login(self, phone: str) -> str | None:
        response = await self._request(
            "POST",
            "/api/members/request_login",
            payload={
                "phone": phone,
                "new_push_token": "",
                "type": "flash_call",
            },
        )
        if not isinstance(response, dict):
            return None
        data = response.get("data")
        if not isinstance(data, dict):
            return None
        request_code_token = data.get("request_code_token")
        return request_code_token if isinstance(request_code_token, str) else None

    async def login(self, code: str, request_code_token: str) -> bool:
        try:
            session = await self._ensure_session()
            async with session.post(
                f"{self.base_url}/api/members/login",
                headers=self._headers(json_payload=True),
                json={"code": code, "request_code_token": request_code_token},
            ) as response:
                if response.status == 401:
                    # Мы уже в процессе логина — reauth-колбэк дёргать не нужно.
                    self._mark_session_invalid("HTTP 401 on login", notify=False)
                    return False
                if not 200 <= response.status < 300:
                    _LOGGER.error(
                        "Modus request failed: POST /api/members/login returned HTTP %s",
                        response.status,
                    )
                    return False
                body = await response.json(content_type=None)
                data = body.get("data") if isinstance(body, dict) else None
                session_id = data.get("session_id") if isinstance(data, dict) else None
                if not session_id:
                    _LOGGER.error("Modus login response did not contain a session_id")
                    return False
                self.session_id = session_id
                self.client_id = data.get("id")
                self._session_invalid = False
                self._auth_failure_logged = False
                return True
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            _LOGGER.error("Modus login request failed: %s", err)
            return False

    async def get_devices(self) -> list[dict[str, Any]]:
        response = await self._request(
            "GET", "/api/members/controls/devices", requires_session=True
        )
        if response is None:
            # Причина уже залогирована в _request (в т.ч. невалидная сессия).
            return []
        if not isinstance(response, dict):
            _LOGGER.error("Unexpected Modus devices response format")
            return []
        data = response.get("data")
        if not isinstance(data, list):
            _LOGGER.error("Modus devices response has no data list")
            return []
        return [d for d in data if isinstance(d, dict)]

    async def get_doors(self) -> list[dict[str, Any]]:
        """Только домофоны (двери), с готовыми полями для сущностей HA."""
        doors = []
        for device in await self.get_devices():
            if device.get("type") != "домофон":
                continue
            raw_device_id = device.get("device_id")
            rtsp = device.get("link") or ""
            doors.append(
                {
                    "open_id": device.get("description") or raw_device_id,
                    "name": device.get("name") or "Дверь",
                    "rtsp": rtsp,
                    "raw_device_id": raw_device_id,
                    "device_ip": _device_ip(raw_device_id, rtsp),
                }
            )
        return doors

    async def open_door(self, device_id: str) -> bool:
        response = await self._request(
            "POST",
            "/api/members/controls/devices/domofon/open",
            payload={"device_id": device_id},
            requires_session=True,
        )
        return response is not None

    async def get_me(self) -> dict[str, Any] | None:
        response = await self._request(
            "GET", "/api/members/me", requires_session=True
        )
        return response if isinstance(response, dict) else None
