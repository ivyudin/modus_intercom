В `camera.py` сейчас реализован только `stream_source`; его менять не буду.

В локальном окружении пакеты Home Assistant/`haffmpeg` не установлены, поэтому версию установленного у вас HA определить из репозитория нельзя. Проверил актуальный API Home Assistant: подходит `homeassistant.components.ffmpeg.async_get_image(...)`. Он использует настроенный HA путь к `ffmpeg`, а внутренний `ImageFrame.get_image()` имеет таймаут 15 секунд и при таймауте возвращает `None`.

Чтобы `hass.data["ffmpeg"]` гарантированно был инициализирован, нужно также добавить `ffmpeg` в зависимости интеграции.

Предлагаю применить такой diff:

```diff
diff --git a/custom_components/modus_intercom/camera.py b/custom_components/modus_intercom/camera.py
--- a/custom_components/modus_intercom/camera.py
+++ b/custom_components/modus_intercom/camera.py
@@
 import logging
 
+from haffmpeg.tools import IMAGE_JPEG
 from homeassistant.components.camera import Camera, CameraEntityFeature
+from homeassistant.components.ffmpeg import async_get_image
 from homeassistant.config_entries import ConfigEntry
 from homeassistant.core import HomeAssistant
 from homeassistant.helpers.device_registry import DeviceInfo
 from homeassistant.helpers.entity_platform import AddEntitiesCallback
@@
     async def stream_source(self) -> str:
         return self._rtsp
+
+    async def async_camera_image(
+        self, width: int | None = None, height: int | None = None
+    ) -> bytes | None:
+        try:
+            return await async_get_image(
+                self.hass,
+                self._rtsp,
+                output_format=IMAGE_JPEG,
+                extra_cmd="-rtsp_transport tcp",
+            )
+        except (KeyError, OSError, RuntimeError, ValueError):
+            _LOGGER.warning("Unable to capture image from Modus camera")
+            return None
diff --git a/custom_components/modus_intercom/manifest.json b/custom_components/modus_intercom/manifest.json
--- a/custom_components/modus_intercom/manifest.json
+++ b/custom_components/modus_intercom/manifest.json
@@
-  "dependencies": ["http"],
+  "dependencies": ["ffmpeg", "http"],
```

`width` и `height` намеренно не передаются помощнику: они необязательны для контракта камеры, а это сохраняет совместимость с версиями HA, где у `async_get_image` ещё не было этих параметров. Получение JPEG и `-rtsp_transport tcp` поддерживаются более ранним API.

Изменения пока **не применены**. После вашего подтверждения применю diff и проверю оба Python- и JSON-модуля.

Источник API: [Home Assistant `ffmpeg/camera.py`](https://github.com/home-assistant/core/blob/dev/homeassistant/components/ffmpeg/camera.py).
