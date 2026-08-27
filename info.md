# Modus Intercom — интеграция домофона «Модус»

Неофициальная интеграция домофонной системы **«Модус»** (Омск) в **Home Assistant**.

## Возможности

* Открытие двери домофона (`button`)
* Живое видео с камеры — H.265/HEVC через встроенный в HA go2rtc (`camera`)
* Уведомление о входящем звонке в виде бинарного сенсора (`binary_sensor`)
* События на шине HA для использования в автоматизациях
* Поддержка нескольких домофонов на одном аккаунте

## Автоматизации

Интеграция генерирует события, которые можно использовать в автоматизациях.

### Входящий звонок — `modus_intercom_incoming_call`

```yaml
event_type: modus_intercom_incoming_call
data:
  device_ip: "10.20.30.40:5060"
  entity_id: camera.modus_intercom_kamera
  camera_entity_id: camera.modus_intercom_kamera
  door_entity_id: button.modus_intercom_otkryt_dver
```

* `device_ip` — адрес звонящего домофона (`ip:port`)
* `entity_id` — основная сущность двери (камера, если есть, иначе кнопка)
* `camera_entity_id` — `entity_id` камеры двери
* `door_entity_id` — `entity_id` кнопки открытия двери

Завершение звонка приходит событием `modus_intercom_call_ended` с тем же payload.

### Пример: фото двери в Telegram при звонке

```yaml
automation:
  - alias: "Звонок из домофона в Telegram"
    triggers:
      - trigger: event
        event_type: modus_intercom_incoming_call
    actions:
      - action: camera.snapshot
        target:
          entity_id: "{{ trigger.event.data.camera_entity_id }}"
        data:
          filename: /config/www/domofon_snapshot.jpg
      - action: telegram_bot.send_photo
        data:
          caption: "📞 Кто-то звонит в домофон"
          file: /config/www/domofon_snapshot.jpg
```

## Ограничения

* Один регион — **Омск** (`api.modus-omsk.ru`).
* Сессия «Модуса» не имеет refresh-токена → периодически требуется повторная
  авторизация (HA сам покажет плашку повторного входа по flash-call).

## Установка

* После установки перезапустите сервер Home Assistant.
* Добавьте интеграцию в разделе **Настройки → Устройства и службы**.
* Авторизация — по номеру телефона, привязанному к аккаунту «Модуса», через
  flash-call (отвечать на звонок не нужно, код — последние цифры номера).

## Отказ от ответственности

Данное ПО построено на реверс-инжиниринге приватного API «Модуса», никак не
связано с разработчиком домофонной системы и не одобрено им. Используйте на свой
страх и риск. Автор не несёт ответственности за любые последствия использования.
