Предлагаемый diff для `custom_components/modus_intercom/camera.py`:

```diff
diff --git a/custom_components/modus_intercom/camera.py b/custom_components/modus_intercom/camera.py
--- a/custom_components/modus_intercom/camera.py
+++ b/custom_components/modus_intercom/camera.py
@@ -1,10 +1,9 @@
 from __future__ import annotations
 
+import asyncio
 import logging
 
-from haffmpeg.tools import IMAGE_JPEG
 from homeassistant.components.camera import Camera, CameraEntityFeature
-from homeassistant.components.ffmpeg import async_get_image
 from homeassistant.config_entries import ConfigEntry
 from homeassistant.core import HomeAssistant
 from homeassistant.helpers.device_registry import DeviceInfo
@@ -60,13 +59,30 @@
         self, width: int | None = None, height: int | None = None
     ) -> bytes | None:
+        process = None
         try:
-            return await async_get_image(
-                self.hass,
-                self._rtsp,
-                output_format=IMAGE_JPEG,
-                extra_cmd="-rtsp_transport tcp",
+            process = await asyncio.create_subprocess_exec(
+                "ffmpeg",
+                "-rtsp_transport",
+                "tcp",
+                "-i",
+                self._rtsp,
+                "-frames:v",
+                "1",
+                "-f",
+                "image2pipe",
+                "-vcodec",
+                "mjpeg",
+                "pipe:1",
+                stdout=asyncio.subprocess.PIPE,
+                stderr=asyncio.subprocess.DEVNULL,
             )
-        except (KeyError, OSError, RuntimeError, ValueError):
+            image, _ = await asyncio.wait_for(
+                process.communicate(),
+                timeout=8,
+            )
+        except asyncio.TimeoutError:
+            if process is not None:
+                process.kill()
+                await process.wait()
+            _LOGGER.warning("Unable to capture image from Modus camera: timeout")
+            return None
+        except (OSError, RuntimeError):
+            if process is not None and process.returncode is None:
+                process.kill()
+                await process.wait()
             _LOGGER.warning("Unable to capture image from Modus camera")
             return None
+
+        if process.returncode != 0:
+            _LOGGER.warning("Unable to capture image from Modus camera")
+            return None
+        return image
```

`stream_source` не меняется, `async_get_image` не используется, RTSP URL передаётся одним аргументом.

Изменения пока **не применены**. Подтвердите применение этого diff.
