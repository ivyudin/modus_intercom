# modus_intercom — техническая спецификация (реверс протокола Модус)

Полная карта протокола домофона «Модус» (Омск), полученная реверсом
из перехватов трафика приложения. Справочник для реализации и для
Claude Code. **Секретов здесь нет** — только структура; реальные
значения (session_id, sip_password, push_token, номер, адрес)
приходят из API в рантайме и НЕ хардкодятся.

Base API: https://api.modus-omsk.ru  •  Домен интеграции: modus_intercom
Референс-архитектура: svmironov/domonap_intercom.

## 1. Аутентификация (2 шага, flash-call, без refresh)
POST /api/members/request_login  {"phone":"+7XXXXXXXXXX","new_push_token":"","type":"flash_call"}
  → data.request_code_token, data.timeout. Код = последние цифры номера flash-call.
POST /api/members/login  {"code":"<код>","request_code_token":"<uuid>"}
  → data.session_id (В ТЕЛЕ JSON, не Set-Cookie!), data.id = client_id.
Refresh нет. Сессия протухла → повторяем flash-call.
Сессия: Cookie: session_id=<uuid> на каждом запросе.

## 2. Обязательные заголовки (каждый запрос)
X-Api-Version: 2
X-DeviceId: <стабильный UUID, 1 раз на установку, в config_entry>
X-DeviceInfo: CPH2487 (CPH2487_14.0.0.805(EX01))
X-OSInfo: 14 (34)
X-AppVersion: 1.4.51 (1405100)
X-AppBuildDateTime: 2026-08-06T10:35:55.192
User-Agent: Dalvik/2.1.0 (Linux; U; Android 14; CPH2487 Build/UKQ1.231108.001)
Content-Type: application/json  (POST с телом);  Cookie: session_id=<uuid>  (после логина)
Примечание: X-AppVersion/X-DeviceInfo захардкожены — обновлять под актуальную версию.

## 3. Эндпоинты
Открыть дверь:  POST /api/members/controls/devices/domofon/open  {"device_id":"<open_id>"}
Устройства:     GET  /api/members/controls/devices
Профиль+SIP:    GET  /api/members/me
История звонков:GET  /api/members/callhistory
Домофоны с кодами: GET /api/intercoms/client/intercoms-with-codes?client_id=<id>&is_member=1
Общий конверт: {"code":0,"message":"ok","data":...}

## 4. Устройства (/api/members/controls/devices)
Ответ: {"code":0,"data":[ {устройство}, ... ]} — массив ВНУТРИ data.
Поля: type ("домофон"|"регистратор"), name, number, description, ip,
      device_id, login, password, cams[], link, intercom_type.
Фильтр для сущностей: type == "домофон" (регистратор = DVR, пропускаем).
intercom_type: домофон=2, регистратор=0.

### ЛОВУШКА открытия двери
device_id для POST /domofon/open — это НЕ поле device_id (там "ip:port"),
а UUID из поля description. Подтверждено перехватом. → open_id = description.

### Видео (RTSP)
RTSP-URL в поле link:  rtsp://<host>:<port>/stream0&user=<u>&password=<p>
Формат нестандартный (креды в хвосте, двоеточие в пароле). Передавать ДОСЛОВНО.
Поток: H.265/HEVC 1280x720 25fps + аудио pcm_alaw.
В HA HEVC играет через встроенный go2rtc (браузер сам HEVC не тянет).

## 5. Профиль + SIP-конфиг (/api/members/me)
Возвращает профиль И все SIP-креды:
  sip_number, sip_login, sip_ip, sip_password (реальный пароль для digest, не хеш),
  push_token (FCM), voip_token, device_id, device_type, name, phone, address,
  address_short, address_entrance, flat, balance[], account_number_*, ...
→ get_me() уже отдаёт всё нужное для регистрации SIP.

## 6. Звонки (SIP) — полностью отреверсено (открытый текст)
Сервер: FreePBX/Asterisk 83.147.244.235:5060, транспорт TCP.
Клиент приложения: belle-sip 4.4.0 (Linphone SDK).

Регистрация — стандартный SIP digest:
  REGISTER sip:<sip_ip> → 401 WWW-Authenticate: Digest realm="asterisk", algorithm=MD5, qop="auth"
  REGISTER (повтор) с Authorization: Digest username="<sip_login>", response=<MD5>
  → 200 OK, Expires: 3600
Креды из /api/members/me: sip_login + sip_password + sip_ip.

Входящий звонок:
  Asterisk → INVITE sip:<sip_login>@<наш_ip:порт>;transport=TCP
    From: "<domofon_ip:port>" <sip:160261@<sip_ip>>
    X-DEVICE-IP: <domofon_ip:port>   ← = тот же host:port, что в RTSP link
    Content-Type: application/sdp (m=audio, a=rtpmap)
  → 100 Trying → 180 Ringing → 200 OK → ACK → RTP-аудио → BYE
X-DEVICE-IP позволяет по звонку понять, какой домофон звонит, и показать его RTSP-видео.

## 7. Архитектура компонента
manifest.json — домен, http, config_flow:true, iot_class (→ cloud_polling)
const.py      — DOMAIN, BASE_URL, заголовки, PLATFORMS
api.py        — ModusAPI: cookie-сессия, request_login/login/get_me/get_devices/
                get_doors/open_door. Без refresh, re-auth при 401.
                get_doors() → [{open_id(=description), name, rtsp(=link), raw_device_id}]
config_flow.py— user(телефон) → confirm(код) → entry. + reauth (доделать).
__init__.py   — async_setup_entry: api, форвард платформ, (позже) SIP-задача
button.py     — кнопка «Открыть» → open_door(open_id).  РАБОТАЕТ.
camera.py     — RTSP-камера, stream_source()=link дословно.
                ВАЖНО: super().__init__() первой строкой __init__ (иначе краш). РАБОТАЕТ.
binary_sensor.py — сенсор звонка (TODO, через SIP).
sip.py        — SIP-клиент (TODO): register на sip_ip:5060/TCP по кредам get_me,
                приём INVITE → HA-событие + binary_sensor + видео по X-DEVICE-IP.
                Модель — sip.py Домонапа.
translations/ru.json, en.json

## 8. Статус
Готово и проверено на живом домофоне (02.12.2026): config_flow, открытие
двери, RTSP-камера, SIP-звонки → binary_sensor + события, reauth.

Подтверждено живым тестом:
- Протухшая сессия приходит как ошибка в конверте (HTTP 200, ненулевой code),
  а не HTTP 401 — её ловит _is_auth_error → ConfigEntryAuthFailed → reauth.
- open_door при успехе отдаёт code=0.
- SIP: перерегистрация раз в 1800 с стабильна; CRLF keepalive держит TCP —
  звонок дошёл после 20+ мин тишины. После «REGISTER response timed out»
  клиент штатно переподключается через 30 с.
- X-DEVICE-IP = адрес вызывной панели (тот же host:port, что в RTSP link),
  не адрес SIP-сервера.
- При автоответе HA (200 OK) приложение на телефоне продолжает звонить.
  НЕ проверено: можно ли ответить/говорить/открыть из приложения, пока HA
  держит вызов. От этого зависит, оставлять ли автоответ по умолчанию.

Осталось:
 1. Открытие во время звонка (REST или DTMF — нужен pcap живого звонка).
 2. Опция автоответа. Неотвеченный вызов уже завершается 480, не 603
    (6xx — глобальный отказ, Asterisk может сбросить звонок и на телефоне).
 3. Сенсоры статуса, диагностика без секретов.
 4. Проверка нескольких дверей.
 5. HACS: иконки в custom_components/modus_intercom/brand/, тег релиза.

## 9. Приватность
session_id, sip_password, push_token, номер, адрес, счета — личные секреты.
НЕ хардкодить, НЕ коммитить, приходят из API в рантайме.
Тестовые скрипты (test_*/diag_*) — в .gitignore.
