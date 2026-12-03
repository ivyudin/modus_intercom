"""SipStatus bookkeeping and the SIP state vocabulary shared with sip.py."""
from __future__ import annotations

from typing import Any

from component_loader import load

runtime_status: Any = load("runtime_status")
sip: Any = load("sip")


def test_initial_state() -> None:
    status = runtime_status.SipStatus()
    assert status.as_dict() == {
        "state": "waiting_profile",
        "changed_at": None,
        "last_registered_at": None,
        "last_error": None,
        "reconnects": 0,
    }


def test_update_tracks_registration_reconnects_and_errors() -> None:
    status = runtime_status.SipStatus()
    status.update("connecting")
    status.update("registered")
    registered_at = status.last_registered_at
    changed_at = status.changed_at
    assert registered_at is not None and changed_at is not None

    status.update("registered")
    assert status.changed_at == changed_at, "refresh is not a state change"
    assert status.last_registered_at is not None
    assert status.last_registered_at >= registered_at

    status.update("reconnecting", "TimeoutError: SIP REGISTER response timed out")
    status.update("connecting")
    status.update("reconnecting", "ConnectionResetError: reset")
    data = status.as_dict()
    assert data["state"] == "reconnecting"
    assert data["reconnects"] == 2
    assert data["last_error"] == "ConnectionResetError: reset"
    assert data["last_registered_at"].endswith("+00:00")


def test_error_is_kept_until_replaced() -> None:
    status = runtime_status.SipStatus()
    status.update("reconnecting", "boom")
    status.update("registered")
    assert status.last_error == "boom"


def test_sip_client_states_are_known_options() -> None:
    used = {
        sip.SIP_STATE_CONNECTING,
        sip.SIP_STATE_REGISTERED,
        sip.SIP_STATE_RECONNECTING,
    }
    assert used <= set(runtime_status.SIP_STATES)
    assert len(runtime_status.SIP_STATES) == len(set(runtime_status.SIP_STATES))
