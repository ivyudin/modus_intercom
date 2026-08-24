# modus_intercom — Home Assistant integration for the "Модус" (Omsk) intercom

## Что это
Custom-компонент Home Assistant (для публикации через HACS), дающий из HA:
открытие двери, видео с домофона, уведомления о входящем звонке.
Провайдер — «Модус», Омск. Base API: https://api.modus-omsk.ru
Домен интеграции: modus_intercom.

## Родословная
Это функциональная копия интеграции svmironov/domonap_intercom
(клон лежит рядом: ../reference-domonap/custom_components/domonap/).
Из Домонапа копируем СТРУКТУРУ и паттерны HA-слоя. Слой общения с
провайдером переписываем полностью под Модус — это ДРУГОЙ протокол.
При любой задаче сначала смотри, как аналогичное сделано в reference-domonap,
потом адаптируй под протокол Модуса (ниже).

## Ключевые отличия Модус vs Домонап
- Аутентификация: Домонап JWT+refresh; Модус — session_id в куке, refresh НЕТ.
- Сессия: Домонап Bearer-заголовок; Модус — Cookie: session_id=<uuid>.
- Открытие: Домонап /client-api/Device/OpenRelayByDoorId; Модус /api/members/controls/devices/domofon/open.
- Видео: Домонап WHEP/WebRTC; Модус RTSP (RAW-поток, отдаётся прямо в go2rtc, свой прокси НЕ нужен).
- Звонок: Домонап SignalR+SIP; Модус — FCM-push будит + SIP (SIP подтверждён пользователем; в текущем pcap SIP нет, т.к. снимали не звонок). sip.py из reference, вероятно, переиспользуем.
- Маскировка: Домонап device-info JSON; Модус X-Api-Version:2 + X-Device* заголовки.

ВАЖНО: refresh-token-машинерию из reference api.py НЕ копируем — у Модуса
re-auth через повторный flash_call. Весь WHEP-слой НЕ копируем — видео по RTSP.

## Протокол Модуса (подтверждено перехватом pcap)

### Аутентификация (2 шага)
1. POST /api/members/request_login
   Тело: {"phone":"+7XXXXXXXXXX","new_push_token":"","type":"flash_call"}
   Ответ: {"code":0,"message":"ok","data":{"request_code_token":"<uuid>","timeout":60}}
2. POST /api/members/login
   Тело: {"code":"<код>","request_code_token":"<uuid из шага 1>"}
   Ответ: устанавливает session_id (кука).
Refresh нет. Сессия протухла → повторяем шаги 1-2.

### Обязательные заголовки на КАЖДОМ запросе
X-Api-Version: 2
X-DeviceId: <стабильный UUID, генерим 1 раз на установку, храним в config_entry>
X-DeviceInfo: CPH2487 (CPH2487_14.0.0.805(EX01))
X-OSInfo: 14 (34)
X-AppVersion: 1.4.51 (1405100)
X-AppBuildDateTime: 2026-08-06T10:35:55.192
User-Agent: Dalvik/2.1.0 (Linux; U; Android 14; CPH2487 Build/UKQ1.231108.001)
Content-Type: application/json   (для POST с телом)
Cookie: session_id=<uuid>        (после логина)

### Основные эндпоинты
- Открыть дверь: POST /api/members/controls/devices/domofon/open  тело {"device_id":"<uuid>"}
- Список устройств: GET /api/members/controls/devices  ← отсюда device_id для кнопок
- Все устройства: GET /api/members/devices
- Домофоны с кодами: GET /api/intercoms/client/intercoms-with-codes?client_id=<id>&is_member=1
- Профиль: GET /api/members/me
- История звонков: GET /api/members/callhistory

### Видео (RTSP) — формат известен
URL камеры вида: rtsp://<host>:<port>/stream0&user=<u>&password=<p>
(креды в query-хвосте, НЕ в user:pass@host). go2rtc/ffmpeg берут как есть.
В каком JSON-поле ответа /controls/devices приходит URL — ещё не декодировано (gzip под TLS).

### Ещё НЕ выяснено (не блокирует базовый функционал)
- Точное JSON-поле с RTSP-URL в ответе устройств.
- Транспорт входящего звонка: WebSocket/SIP не видели; push_token намекает на FCM. Нужен перехват во время звонка.

## Архитектура компонента (паттерн из reference-domonap)
- manifest.json  — домен, http-зависимость, config_flow:true, iot_class
- const.py       — DOMAIN, base URL, заголовки, имена событий, PLATFORMS
- api.py         — КЛИЕНТ МОДУСА: cookie-сессия, authorize/confirm/list_devices/open_door/get_call_history/get_me. Без refresh. Re-auth при 401.
- config_flow.py — user (телефон) → confirm (код) → entry. + reauth.
- __init__.py    — async_setup_entry: создать api, форвард платформ, (позже) фоновая задача звонков
- button.py      — кнопка «открыть» на каждый device_id
- camera.py      — RTSP-камера (позже)
- binary_sensor.py — сенсор звонка (позже)
- translations/ru.json, en.json

## Приватность
Реальные номер, session_id, request_code_token, X-DeviceId — личные секреты,
НЕ хардкодить и НЕ коммитить. В коде это конфиг/генерируемые значения.

## Порядок работы (снизу вверх)
1. Скелет: manifest/const/__init__/config_flow + api.py (authorize+confirm+open_door+list_devices).
   Цель: интеграция грузится, config_flow проходит, кнопка открывает дверь.
2. Видео (RTSP) — после перехвата структуры устройств.
3. Звонки — после перехвата трафика во время звонка.
Тестируй api.py standalone перед вплетением в HA.
