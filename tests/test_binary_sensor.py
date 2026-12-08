"""Incoming-call sensor is available only while SIP is registered (needs HA)."""
from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("homeassistant.components.binary_sensor")

from component_loader import load  # noqa: E402

binary_sensor: Any = load("binary_sensor")
runtime_status: Any = load("runtime_status")


def _sensor(status: Any) -> Any:
    return binary_sensor.ModusIncomingCallBinarySensor(
        "entry", "open-id", "Подъезд", "10.0.0.1", status
    )


def test_unavailable_until_registered() -> None:
    status = runtime_status.SipStatus()
    sensor = _sensor(status)
    assert sensor.available is False, "waiting for the SIP profile"

    status.update(runtime_status.SIP_STATE_CONNECTING)
    assert sensor.available is False

    status.update(runtime_status.SIP_STATE_REGISTERED)
    assert sensor.available is True
    assert sensor.is_on is False


@pytest.mark.parametrize(
    "state",
    [
        "reconnecting",
        "credentials_rejected",
        "session_expired",
    ],
)
def test_unavailable_when_sip_lost(state: str) -> None:
    assert state in runtime_status.SIP_STATES
    status = runtime_status.SipStatus()
    status.update(runtime_status.SIP_STATE_REGISTERED)
    sensor = _sensor(status)
    assert sensor.available is True

    status.update(state)
    assert sensor.available is False
