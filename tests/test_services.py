"""Door opening helper shared by the button and the open_door service (needs HA)."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("homeassistant.exceptions")

from homeassistant.exceptions import HomeAssistantError  # noqa: E402

from component_loader import load  # noqa: E402

api: Any = load("api")
services: Any = load("services")


class FakeAPI:
    def __init__(self, result: bool = True, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[str] = []

    async def open_door(self, open_id: str) -> bool:
        self.calls.append(open_id)
        if self.error is not None:
            raise self.error
        return self.result


def test_open_door_success() -> None:
    fake = FakeAPI()
    asyncio.run(services.async_open_door(fake, "open-uuid-1"))
    assert fake.calls == ["open-uuid-1"]


@pytest.mark.parametrize(
    "fake, translation_key",
    [
        (FakeAPI(result=False), "open_refused"),
        (FakeAPI(error=api.ModusAuthError("expired")), "session_expired"),
        (FakeAPI(error=api.ModusConnectionError("HTTP 502")), "open_failed"),
    ],
)
def test_open_door_failures_are_translated(fake: FakeAPI, translation_key: str) -> None:
    with pytest.raises(HomeAssistantError) as raised:
        asyncio.run(services.async_open_door(fake, "open-uuid-1"))
    assert raised.value.translation_domain == "modus_intercom"
    assert raised.value.translation_key == translation_key
