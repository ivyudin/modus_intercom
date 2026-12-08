"""Snapshot requests share one ffmpeg run and reuse it briefly (needs HA)."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("homeassistant.components.camera")

from component_loader import load  # noqa: E402

camera: Any = load("camera")


class FakeProcess:
    def __init__(self, image: bytes, returncode: int = 0) -> None:
        self._image = image
        self.returncode: int | None = None
        self._final_returncode = returncode

    async def communicate(self) -> tuple[bytes, None]:
        await asyncio.sleep(0.05)
        self.returncode = self._final_returncode
        return self._image, None

    def kill(self) -> None:
        pass

    async def wait(self) -> int:
        return self._final_returncode


def _patch_ffmpeg(
    monkeypatch: pytest.MonkeyPatch, results: list[tuple[bytes, int]]
) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    async def fake_exec(*args: Any, **kwargs: Any) -> FakeProcess:
        calls.append(args)
        image, returncode = results[min(len(calls), len(results)) - 1]
        return FakeProcess(image, returncode)

    monkeypatch.setattr(camera.asyncio, "create_subprocess_exec", fake_exec)
    return calls


def _camera() -> Any:
    return camera.ModusCamera("entry", "open-id", "Подъезд", "rtsp://host/stream0")


def test_concurrent_requests_share_one_ffmpeg_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_ffmpeg(monkeypatch, [(b"jpeg-1", 0)])
    cam = _camera()

    async def run() -> list[bytes | None]:
        return list(await asyncio.gather(*(cam.async_camera_image() for _ in range(5))))

    assert asyncio.run(run()) == [b"jpeg-1"] * 5
    assert len(calls) == 1


def test_cache_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_ffmpeg(monkeypatch, [(b"jpeg-1", 0), (b"jpeg-2", 0)])
    now = [1000.0]
    monkeypatch.setattr(camera, "monotonic", lambda: now[0])
    cam = _camera()

    assert asyncio.run(cam.async_camera_image()) == b"jpeg-1"
    now[0] += camera.SNAPSHOT_CACHE_SECONDS - 0.1
    assert asyncio.run(cam.async_camera_image()) == b"jpeg-1"
    now[0] += 0.2
    assert asyncio.run(cam.async_camera_image()) == b"jpeg-2"
    assert len(calls) == 2


def test_failed_attempt_is_not_retried_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_ffmpeg(monkeypatch, [(b"", 1), (b"jpeg-2", 0)])
    now = [1000.0]
    monkeypatch.setattr(camera, "monotonic", lambda: now[0])
    cam = _camera()

    assert asyncio.run(cam.async_camera_image()) is None
    assert asyncio.run(cam.async_camera_image()) is None
    assert len(calls) == 1
    now[0] += camera.SNAPSHOT_CACHE_SECONDS
    assert asyncio.run(cam.async_camera_image()) == b"jpeg-2"
