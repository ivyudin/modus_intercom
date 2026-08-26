# Отчёт: reauth-флоу `modus_intercom`

Дата: 2026-08-26

## Статус

Изменения reauth в `custom_components/modus_intercom/` **подготовлены, но не применены** в рабочее дерево. Совместимость аннотаций config flow уже проверена и исправлена: в текущей версии Home Assistant используется `ConfigFlowResult` из `homeassistant.config_entries`. Этот файл содержит полный отчёт и полный diff подготовленных reauth-изменений.

В интеграции отсутствует отдельный coordinator. Данные загружаются один раз в `async_setup_entry`, а единственный периодический API-вызов находится в SIP-петле в `__init__.py`. Поэтому reauth подключён к:

- общему HTTP/envelope-обработчику `ModusAPI._request`;
- `async_setup_entry`;
- SIP-потоку получения учётных данных;
- стандартному `ConfigFlow` reauth-паттерну.

## Что подготовлено

### Config flow

Добавлены:

- `async_step_reauth(self, entry_data)`;
- `async_step_reauth_confirm(self, user_input=None)`;
- сохранение `_reauth_entry` через `self.context["entry_id"]`;
- автоматическая подстановка телефона из entry;
- повторный `request_login` с `type: "flash_call"`;
- повторное использование существующего `ModusAPI.login`;
- обновление существующего entry через `async_update_reload_and_abort`;
- сохранение прежнего `X-DeviceId`;
- обновление `session_id` и `client_id`;
- сохранение дополнительных ключей entry.

Новый entry при reauth не создаётся.

### Обнаружение невалидной сессии

Reauth инициируется при:

1. HTTP 401 на запросе, требующем сессию;
2. envelope с ненулевым auth-кодом (`401`/`403`);
3. envelope с ненулевым `code` и сообщением, содержащим признак истёкшей авторизации;
4. отсутствии `session_id` перед запросом, требующим сессию.

Для HA добавлен callback, вызывающий `entry.async_start_reauth(hass)`. В `async_setup_entry` отсутствие или истечение сессии поднимает `ConfigEntryAuthFailed`.

В SIP background task исключение `ConfigEntryAuthFailed` не используется напрямую: при истечении сессии поток останавливается и запускает стандартный reauth через `entry.async_start_reauth(hass)`, вместо бесконечного повтора сообщения `credentials unavailable`.

### Данные entry

Добавлен ключ `PARAM_CLIENT_ID`. Обычный user-flow теперь также сохраняет `client_id`, а reauth обновляет его вместе с `session_id`.

Старые entry без `client_id` остаются совместимыми: значение передаётся как `None`.

### Переводы

Добавлен `config.step.reauth_confirm` в:

- `translations/ru.json`;
- `translations/en.json`.

Добавлены сообщения `reauth_successful` и `reauth_failed`.

## Проверки

HA, `aiohttp` и `voluptuous` не установлены в локальном окружении, поэтому были использованы минимальные заглушки для проверки логики.

Результаты:

- `py_compile`: OK;
- JSON `ru.json`/`en.json`: OK;
- config-flow тесты: **45/45**;
- setup/auth-path тесты: **12/12**.

Проверены в том числе:

- HTTP 401 вызывает callback reauth;
- auth envelope вызывает callback reauth;
- обычный `code: 0` не вызывает reauth;
- бизнес-ошибка не вызывает reauth;
- отсутствие `session_id` не выполняет HTTP-запрос;
- reauth показывает `step_id="reauth_confirm"`;
- телефон берётся из существующего entry;
- сохраняется прежний `X-DeviceId`;
- flash-call запрашивается для сохранённого телефона;
- успешный reauth обновляет существующий entry;
- новый entry не создаётся;
- дополнительные ключи entry сохраняются;
- неверный код показывает ошибку и повторно запрашивает flash-call;
- ошибки flash-call не приводят к падению flow;
- обычный user-flow продолжает работать;
- `async_setup_entry` поднимает `ConfigEntryAuthFailed` без `session_id`;
- `async_setup_entry` поднимает `ConfigEntryAuthFailed` после HTTP 401;
- runtime data очищается после ошибки setup;
- валидная сессия продолжает setup;
- SIP-поток запускает reauth и завершается при истёкшей сессии.

## Важное наблюдение вне текущего scope

Текущий `_normalize_phone` только удаляет нецифровые символы. Ввод номера в формате `8 (999) ...` преобразуется в `+8999...`, а не в `+7999...`. Reauth это не ломает, поскольку телефон берётся из уже сохранённого entry. Исправление нормализации в этот отчёт не включено.

## Полный diff

Ниже приведён полный unified diff подготовленных reauth-изменений относительно текущего рабочего дерева. Совместимость `ConfigFlowResult` уже применена отдельно.

```diff
--- a/custom_components/modus_intercom/const.py
+++ b/custom_components/modus_intercom/const.py
@@ -28,9 +28,25 @@
 
 PARAM_SESSION_ID: Final = "session_id"
 PARAM_DEVICE_ID: Final = "device_id"
+PARAM_CLIENT_ID: Final = "client_id"
 
 SESSION_ID_COOKIE: Final = "session_id"
 
+# Конверт Модуса: {"code":0,"message":"ok","data":...}. Ненулевой code с этими
+# признаками означает протухшую сессию — эквивалент HTTP 401.
+AUTH_ERROR_CODES: Final = frozenset({401, 403})
+AUTH_ERROR_MARKERS: Final = (
+    "session",
+    "сесси",
+    "unauthorized",
+    "unauthenticated",
+    "не авториз",
+    "неавториз",
+    "войдите",
+    "token",
+    "токен",
+)
+
 MODUS_HEADERS: Final = MappingProxyType(
     {
         "X-Api-Version": "2",
--- a/custom_components/modus_intercom/api.py
+++ b/custom_components/modus_intercom/api.py
@@ -2,13 +2,20 @@
 
 import asyncio
 import logging
+from collections.abc import Callable
 from typing import Any
 from urllib.parse import urlsplit
 from uuid import uuid4
 
 import aiohttp
 
-from .const import BASE_URL, MODUS_HEADERS, SESSION_ID_COOKIE
+from .const import (
+    AUTH_ERROR_CODES,
+    AUTH_ERROR_MARKERS,
+    BASE_URL,
+    MODUS_HEADERS,
+    SESSION_ID_COOKIE,
+)
 
 _LOGGER = logging.getLogger(__name__)
 
@@ -36,13 +43,16 @@
         *,
         session_id: str | None = None,
         device_id: str | None = None,
+        client_id: int | None = None,
         base_url: str = BASE_URL,
     ) -> None:
         self.base_url = base_url.rstrip("/")
         self.device_id = device_id or str(uuid4())
         self.session_id = session_id
-        self.client_id: int | None = None
+        self.client_id = client_id
         self._session_invalid = False
+        self._auth_failure_logged = False
+        self._on_auth_failure: Callable[[], None] | None = None
         self._session: aiohttp.ClientSession | None = None
         self._closed = False
 
@@ -50,6 +60,10 @@
     def session_valid(self) -> bool:
         return bool(self.session_id and not self._session_invalid)
 
+    def set_auth_failure_callback(self, callback: Callable[[], None] | None) -> None:
+        """Колбэк на невалидную сессию: HA поднимает reauth-флоу."""
+        self._on_auth_failure = callback
+
     async def close(self) -> None:
         self._closed = True
         if self._session is not None and not self._session.closed:
@@ -73,9 +87,38 @@
             headers["Cookie"] = f"{SESSION_ID_COOKIE}={self.session_id}"
         return headers
 
-    def _mark_session_invalid(self) -> None:
+    def _mark_session_invalid(self, reason: str, *, notify: bool = True) -> None:
         self._session_invalid = True
         self.session_id = None
+        if notify:
+            self._notify_auth_failure(reason)
+
+    def _notify_auth_failure(self, reason: str) -> None:
+        if not self._auth_failure_logged:
+            self._auth_failure_logged = True
+            _LOGGER.warning("Modus session is not valid (%s); re-login required", reason)
+        if self._on_auth_failure is None:
+            return
+        try:
+            self._on_auth_failure()
+        except Exception:  # noqa: BLE001 - колбэк не должен ломать запрос
+            _LOGGER.debug("Modus auth failure callback raised", exc_info=True)
+
+    @staticmethod
+    def _is_auth_error(body: Any) -> bool:
+        """Ненулевой code конверта с признаком протухшей сессии."""
+        if not isinstance(body, dict):
+            return False
+        code = body.get("code")
+        if not isinstance(code, int) or isinstance(code, bool) or code == 0:
+            return False
+        if code in AUTH_ERROR_CODES:
+            return True
+        message = body.get("message")
+        if not isinstance(message, str):
+            return False
+        lowered = message.lower()
+        return any(marker in lowered for marker in AUTH_ERROR_MARKERS)
 
     async def _request(
         self,
@@ -86,6 +129,7 @@
         requires_session: bool = False,
     ) -> Any | None:
         if requires_session and not self.session_valid:
+            self._notify_auth_failure("no session_id")
             return None
 
         try:
@@ -97,8 +141,7 @@
                 json=payload,
             ) as response:
                 if response.status == 401:
-                    self._mark_session_invalid()
-                    _LOGGER.warning("Modus session expired while requesting %s", path)
+                    self._mark_session_invalid(f"HTTP 401 on {path}")
                     return None
                 if not 200 <= response.status < 300:
                     _LOGGER.error(
@@ -108,11 +151,16 @@
                         response.status,
                     )
                     return None
-                return await response.json(content_type=None)
+                body = await response.json(content_type=None)
         except (aiohttp.ClientError, asyncio.TimeoutError) as err:
             _LOGGER.error("Modus request failed: %s %s: %s", method, path, err)
             return None
 
+        if requires_session and self._is_auth_error(body):
+            self._mark_session_invalid(f"envelope auth error on {path}")
+            return None
+        return body
+
     async def request_login(self, phone: str) -> str | None:
         response = await self._request(
             "POST",
@@ -140,7 +188,8 @@
                 json={"code": code, "request_code_token": request_code_token},
             ) as response:
                 if response.status == 401:
-                    self._mark_session_invalid()
+                    # Мы уже в процессе логина — reauth-колбэк дёргать не нужно.
+                    self._mark_session_invalid("HTTP 401 on login", notify=False)
                     return False
                 if not 200 <= response.status < 300:
                     _LOGGER.error(
@@ -157,6 +206,7 @@
                 self.session_id = session_id
                 self.client_id = data.get("id")
                 self._session_invalid = False
+                self._auth_failure_logged = False
                 return True
         except (aiohttp.ClientError, asyncio.TimeoutError) as err:
             _LOGGER.error("Modus login request failed: %s", err)
@@ -166,6 +216,9 @@
         response = await self._request(
             "GET", "/api/members/controls/devices", requires_session=True
         )
+        if response is None:
+            # Причина уже залогирована в _request (в т.ч. невалидная сессия).
+            return []
         if not isinstance(response, dict):
             _LOGGER.error("Unexpected Modus devices response format")
             return []
--- a/custom_components/modus_intercom/__init__.py
+++ b/custom_components/modus_intercom/__init__.py
@@ -7,6 +7,7 @@
 from homeassistant.config_entries import ConfigEntry
 from homeassistant.const import Platform
 from homeassistant.core import HomeAssistant, callback
+from homeassistant.exceptions import ConfigEntryAuthFailed
 from homeassistant.helpers import entity_registry as er
 
 from .api import ModusAPI
@@ -16,6 +17,7 @@
     DOORS,
     EVENT_CALL_ENDED,
     EVENT_INCOMING_CALL,
+    PARAM_CLIENT_ID,
     PARAM_DEVICE_ID,
     PARAM_SESSION_ID,
     PLATFORMS,
@@ -32,17 +34,25 @@
     api = ModusAPI(
         session_id=entry.data.get(PARAM_SESSION_ID),
         device_id=entry.data.get(PARAM_DEVICE_ID),
+        client_id=entry.data.get(PARAM_CLIENT_ID),
     )
+    api.set_auth_failure_callback(_auth_failure_callback(hass, entry))
 
     if entry.data.get(PARAM_DEVICE_ID) != api.device_id:
         data = dict(entry.data)
         data[PARAM_DEVICE_ID] = api.device_id
         hass.config_entries.async_update_entry(entry, data=data)
 
+    if not api.session_valid:
+        await api.close()
+        raise ConfigEntryAuthFailed("Modus session_id is missing")
+
     runtime_data: dict[str, Any] = {API: api}
     hass.data.setdefault(DOMAIN, {})[entry.entry_id] = runtime_data
     try:
         runtime_data[DOORS] = await api.get_doors()
+        if not api.session_valid:
+            raise ConfigEntryAuthFailed("Modus session expired")
         await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
         task = entry.async_create_background_task(
             hass,
@@ -72,6 +82,16 @@
     return True
 
 
+def _auth_failure_callback(hass: HomeAssistant, entry: ConfigEntry):
+    """Невалидная сессия → HA сам поднимает reauth-флоу для этого entry."""
+
+    @callback
+    def _start_reauth() -> None:
+        entry.async_start_reauth(hass)
+
+    return _start_reauth
+
+
 async def _async_run_sip(
     hass: HomeAssistant,
     entry: ConfigEntry,
@@ -83,6 +103,13 @@
         credentials = _sip_credentials(profile_response)
         if credentials is not None:
             break
+        if not api.session_valid:
+            # Сессия протухла: молча ретраить бессмысленно, нужен перелогин.
+            _LOGGER.warning(
+                "Modus session expired; SIP client stopped until re-login"
+            )
+            entry.async_start_reauth(hass)
+            return
         _LOGGER.warning(
             "Modus SIP credentials are unavailable; retrying in %s seconds",
             SIP_CREDENTIAL_RETRY_INTERVAL,
--- a/custom_components/modus_intercom/config_flow.py
+++ b/custom_components/modus_intercom/config_flow.py
@@ -1,6 +1,7 @@
 from __future__ import annotations
 
 import re
+from collections.abc import Mapping
 from typing import Any
 
 import voluptuous as vol
@@ -12,6 +13,7 @@
     CONF_CONFIRM_CODE,
     CONF_PHONE_NUMBER,
     DOMAIN,
+    PARAM_CLIENT_ID,
     PARAM_DEVICE_ID,
     PARAM_SESSION_ID,
 )
@@ -24,6 +26,7 @@
         self._api = ModusAPI()
         self._phone_number: str | None = None
         self._request_code_token: str | None = None
+        self._reauth_entry: config_entries.ConfigEntry | None = None
 
     async def async_step_user(
         self, user_input: dict[str, Any] | None = None
@@ -66,6 +69,7 @@
                     CONF_PHONE_NUMBER: self._phone_number,
                     PARAM_SESSION_ID: self._api.session_id,
                     PARAM_DEVICE_ID: self._api.device_id,
+                    PARAM_CLIENT_ID: self._api.client_id,
                 }
                 await self._api.close()
                 return self.async_create_entry(title=self._phone_number, data=data)
@@ -77,6 +81,74 @@
             errors=errors,
         )
 
+    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
+        self._reauth_entry = self.hass.config_entries.async_get_entry(
+            self.context["entry_id"]
+        )
+        if self._reauth_entry is None:
+            return self.async_abort(reason="reauth_failed")
+
+        # Телефон берём из entry — вводить заново не нужно.
+        phone = entry_data.get(CONF_PHONE_NUMBER) or self._reauth_entry.unique_id
+        self._phone_number = (
+            self._normalize_phone(phone) if isinstance(phone, str) and phone else None
+        )
+        # X-DeviceId сохраняем прежний, чтобы Модус видел то же устройство.
+        stored_device_id = entry_data.get(PARAM_DEVICE_ID)
+        if isinstance(stored_device_id, str) and stored_device_id:
+            self._api.device_id = stored_device_id
+        self._request_code_token = None
+        return await self.async_step_reauth_confirm()
+
+    async def async_step_reauth_confirm(
+        self, user_input: dict[str, Any] | None = None
+    ) -> ConfigFlowResult:
+        if self._reauth_entry is None:
+            return self.async_abort(reason="reauth_failed")
+        if not self._phone_number:
+            return self.async_abort(reason="reauth_failed")
+
+        errors: dict[str, str] = {}
+
+        # Тот же flash-call, что и в обычном флоу.
+        if user_input is not None and self._request_code_token is not None:
+            if await self._api.login(
+                user_input[CONF_CONFIRM_CODE], self._request_code_token
+            ):
+                data = {
+                    **self._reauth_entry.data,
+                    CONF_PHONE_NUMBER: self._phone_number,
+                    PARAM_SESSION_ID: self._api.session_id,
+                    PARAM_DEVICE_ID: self._api.device_id,
+                    PARAM_CLIENT_ID: self._api.client_id,
+                }
+                await self._api.close()
+                return self.async_update_reload_and_abort(
+                    self._reauth_entry,
+                    data=data,
+                    reason="reauth_successful",
+                )
+            errors["base"] = "confirmation_failed"
+            self._request_code_token = None
+
+        if self._request_code_token is None:
+            self._request_code_token = await self._api.request_login(
+                self._phone_number
+            )
+            if self._request_code_token is None:
+                errors["base"] = "authorization_failed"
+
+        return self.async_show_form(
+            step_id="reauth_confirm",
+            data_schema=vol.Schema({vol.Required(CONF_CONFIRM_CODE): str}),
+            description_placeholders={"phone_number": self._phone_number},
+            errors=errors,
+        )
+
+    async def async_remove(self) -> None:
+        """Флоу прерван/завершён — не оставляем висеть aiohttp-сессию."""
+        await self._api.close()
+
     @staticmethod
     def _normalize_phone(phone: str) -> str:
         return f"+{re.sub(r'\D', '', phone)}"
--- a/custom_components/modus_intercom/translations/en.json
+++ b/custom_components/modus_intercom/translations/en.json
@@ -14,6 +14,13 @@
         "data": {
           "confirm_code": "Confirmation code"
         }
+      },
+      "reauth_confirm": {
+        "title": "Sign in to Modus again",
+        "description": "The Modus session has expired. A flash-call has been placed to {phone_number}: you do not need to answer it, the code is the last digits of the calling number.",
+        "data": {
+          "confirm_code": "Confirmation code"
+        }
       }
     },
     "error": {
@@ -21,7 +28,9 @@
       "confirmation_failed": "Unable to confirm the code."
     },
     "abort": {
-      "already_configured": "This phone number is already configured."
+      "already_configured": "This phone number is already configured.",
+      "reauth_successful": "Signed in again, the Modus session has been updated.",
+      "reauth_failed": "Unable to sign in again. Remove the integration and set it up from scratch."
     }
   },
   "entity": {
--- a/custom_components/modus_intercom/translations/ru.json
+++ b/custom_components/modus_intercom/translations/ru.json
@@ -14,6 +14,13 @@
         "data": {
           "confirm_code": "Код подтверждения"
         }
+      },
+      "reauth_confirm": {
+        "title": "Повторный вход в Модус",
+        "description": "Сессия Модуса истекла. На номер {phone_number} отправлен flash-call: на него не нужно отвечать, код — последние цифры номера, с которого поступил звонок.",
+        "data": {
+          "confirm_code": "Код подтверждения"
+        }
       }
     },
     "error": {
@@ -21,7 +28,9 @@
       "confirmation_failed": "Не удалось подтвердить код."
     },
     "abort": {
-      "already_configured": "Этот номер телефона уже настроен."
+      "already_configured": "Этот номер телефона уже настроен.",
+      "reauth_successful": "Повторный вход выполнен, сессия Модуса обновлена.",
+      "reauth_failed": "Не удалось выполнить повторный вход. Удалите интеграцию и настройте её заново."
     }
   },
   "entity": {
```

## Файлы, затронутые подготовленным diff

- `custom_components/modus_intercom/const.py`
- `custom_components/modus_intercom/api.py`
- `custom_components/modus_intercom/__init__.py`
- `custom_components/modus_intercom/config_flow.py`
- `custom_components/modus_intercom/translations/en.json`
- `custom_components/modus_intercom/translations/ru.json`

Отчёт создан отдельно; reauth-изменения в интеграцию пока не применены. Аннотации `ConfigFlowResult` в `config_flow.py` уже обновлены.

## Дополнительная проверка типа результата config flow

В актуальном Home Assistant:

- `FlowResult` находится в `homeassistant.data_entry_flow`;
- специализированный тип config flow — `ConfigFlowResult` в `homeassistant.config_entries`.

В `custom_components/modus_intercom/config_flow.py` используется:

```python
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
```

Аннотации методов:

```python
async def async_step_user(...) -> ConfigFlowResult:
async def async_step_confirm(...) -> ConfigFlowResult:
```

`py_compile` проходит успешно. Локальный пакет Home Assistant в окружении не установлен, поэтому реальный импорт HA локально выполнить невозможно; проверка выполнена по актуальному исходному коду Home Assistant.

Источник: [Home Assistant `config_entries.py`](https://github.com/home-assistant/core/blob/dev/homeassistant/config_entries.py)
