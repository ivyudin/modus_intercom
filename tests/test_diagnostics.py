"""Diagnostics output must not leak credentials, phone, URLs or addresses (needs HA)."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("homeassistant.components.diagnostics")

from component_loader import load  # noqa: E402

diagnostics: Any = load("diagnostics")
runtime_status: Any = load("runtime_status")
const: Any = load("const")

SECRETS = (
    "+79990000000",
    "session-secret",
    "device-secret",
    "rtsp://",
    "password=",
    "open-uuid-1",
    "94.1.1.1",
    "Подъезд",
)


def test_diagnostics_contain_state_but_no_secrets() -> None:
    status = runtime_status.SipStatus()
    status.update("registered")
    status.update("reconnecting", "TimeoutError: SIP REGISTER response timed out")
    runtime = {
        const.API: SimpleNamespace(session_valid=True),
        const.DOORS: [
            {
                "open_id": "open-uuid-1",
                "name": "Подъезд 1",
                "rtsp": "rtsp://94.1.1.1:20530/stream0&user=u&password=p",
                "device_ip": "94.1.1.1:20530",
            }
        ],
        const.SIP_STATUS: status,
        const.SIP_CLIENT: SimpleNamespace(registered=False),
    }
    entry = SimpleNamespace(
        entry_id="entry-1",
        version=1,
        state="loaded",
        data={
            const.CONF_PHONE_NUMBER: "+79990000000",
            const.PARAM_SESSION_ID: "session-secret",
            const.PARAM_DEVICE_ID: "device-secret",
            const.PARAM_CLIENT_ID: 42,
        },
    )
    hass = SimpleNamespace(data={const.DOMAIN: {"entry-1": runtime}})

    result = asyncio.run(diagnostics.async_get_config_entry_diagnostics(hass, entry))

    assert result["api"] == {"session_valid": True}
    assert result["doors"] == [
        {"has_open_id": True, "has_rtsp": True, "has_device_ip": True}
    ]
    assert result["sip"]["state"] == "reconnecting"
    assert result["sip"]["reconnects"] == 1
    assert result["sip"]["client_running"] is True
    assert set(result["entry"]["data"].values()) == {"**REDACTED**"}
    dumped = json.dumps(result, ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in dumped, secret
    assert "42" not in json.dumps(result["entry"])
