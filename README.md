# Modus Intercom — интеграция домофона «Модус» для Home Assistant

Неофициальная интеграция домофонной системы **«Модус»** (Омск) в Home Assistant:
открытие двери, живое видео с камеры, уведомления о входящем звонке.

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![CI](https://github.com/vanyayudin26/modus_intercom/actions/workflows/ci.yml/badge.svg)](https://github.com/vanyayudin26/modus_intercom/actions/workflows/ci.yml)

---

## ⚠️ Дисклеймер

Это **неофициальная** интеграция. Она построена на **реверс-инжиниринге приватного
API и SIP-протокола** мобильного приложения «Модус» и **никак не связана** с
компанией-разработчиком домофонной системы.

- Используете **на свой страх и риск**.
- Приватный API может измениться в любой момент и сломать интеграцию.
- Теоретически возможны блокировки аккаунта со стороны провайдера.
- Автор не несёт ответственности за любые последствия использования.

Если вы представитель «Модуса» и у вас есть возражения — откройте issue.

---

## Возможности

| Сущность | Платформа | Что делает |
|---|---|---|
| **Открыть дверь** | `button` | Открывает дверь домофона |
| **Камера** | `camera` | Живое видео (H.265/HEVC) через встроенный в HA go2rtc |
| **Входящий звонок** | `binary_sensor` (`sound`) | Включается на время входящего вызова с домофона |

Дополнительно интеграция генерирует **события** на шине Home Assistant при
входящем звонке — на их основе удобно строить свои автоматизации (например,
отправку фото двери в Telegram). См. раздел «События».

Поддерживается **несколько домофонов/дверей** на одном аккаунте — для каждой
двери создаётся свой набор сущностей, сгруппированный в отдельное устройство.

---

## Требования

- Home Assistant (проверено на **2026.2.3**; рекомендуется актуальная версия).
- `ffmpeg` — обычно уже присутствует в HA OS / Container / Supervised.
- Действующий аккаунт в приложении «Модус» (номер телефона).

---

## Установка

### Через HACS (рекомендуется)

1. HACS → ⋮ (меню в правом верхнем углу) → **Custom repositories**.
2. Добавьте репозиторий `https://github.com/vanyayudin26/modus_intercom`,
   категория **Integration**.
3. Найдите **Modus Intercom** в списке и установите.
4. Перезапустите Home Assistant.

### Вручную

1. Скопируйте папку `custom_components/modus_intercom/` в каталог
   `custom_components/` вашей конфигурации Home Assistant.
2. Перезапустите Home Assistant.

---

## Настройка

1. **Настройки → Устройства и службы → Добавить интеграцию → Modus Intercom.**
2. Введите **номер телефона**, зарегистрированный в «Модусе»
   (в любом формате: `+7 999…`, `8 999…`, `999…` — приводится к `+7` автоматически).
3. На номер поступит **flash-call** (сбрасываемый звонок) — **отвечать не нужно**.
   Код подтверждения — это **последние цифры номера**, с которого пришёл звонок.
4. Введите код. Готово — устройства и сущности появятся автоматически.

---

## События

Интеграция публикует на шине HA два события:

- `modus_intercom_incoming_call` — при поступлении входящего звонка;
- `modus_intercom_call_ended` — при завершении звонка.

Полезная нагрузка (`event.data`):

| Поле | Описание |
|---|---|
| `config_entry_id` | ID записи интеграции (аккаунта), на который пришёл звонок |
| `device_ip` | Адрес звонящего домофона (`ip:port`) |
| `entity_id` | Основная сущность двери (камера, если есть, иначе кнопка) |
| `camera_entity_id` | `entity_id` камеры двери (если есть) |
| `door_entity_id` | `entity_id` кнопки открытия двери |

### Пример: фото двери в Telegram при звонке

```yaml
automation:
  - alias: Домофон — фото двери в Telegram
    trigger:
      - platform: event
        event_type: modus_intercom_incoming_call
    action:
      - service: camera.snapshot
        target:
          entity_id: "{{ trigger.event.data.camera_entity_id }}"
        data:
          filename: /config/www/domofon_snapshot.jpg
      - service: notify.telegram
        data:
          message: "🔔 Звонок в домофон"
          data:
            photo:
              - file: /config/www/domofon_snapshot.jpg
```

---

## Повторная авторизация

Сессия «Модуса» не имеет refresh-токена и со временем может истечь. Когда это
происходит, Home Assistant сам покажет плашку **повторного входа**: нужно снова
принять flash-call и ввести код. Номер телефона вводить заново не требуется.

---

## Известные ограничения

- Один регион — **Омск** (`api.modus-omsk.ru`).
- Нет refresh-токена → периодически требуется повторная авторизация.
- Возможности ограничены тем, что отдаёт приватный API «Модуса».

---

## Разработка

Тесты не требуют Home Assistant (для `homeassistant.const` подставляется
заглушка) и не ходят в сеть: API проверяется против локального aiohttp-сервера,
SIP — против фейкового Asterisk по TCP.

```bash
uv run --no-project --with pytest --with aiohttp pytest -q tests
```

Проверка типов с настоящим Home Assistant (как в CI):

```bash
uv venv --python 3.14
uv pip install --only-binary lru-dict "homeassistant==2026.11.3" mypy pytest
(cd custom_components && ../.venv/bin/mypy --strict -p modus_intercom)
.venv/bin/mypy --check-untyped-defs tests
```

CI (`.github/workflows/ci.yml`) на каждый push и PR запускает тесты без HA,
mypy и тесты с HA, а также hassfest и HACS-валидацию.

---

## Благодарности

Архитектура интеграции создана по образцу
[domonap_intercom](https://github.com/svmironov/domonap_intercom) (автор
svmironov) — спасибо за референс.

---

## Лицензия

MIT. Используется «как есть», без каких-либо гарантий.
