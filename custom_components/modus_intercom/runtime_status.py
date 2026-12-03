from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .const import DOMAIN

SIP_STATE_WAITING_PROFILE = "waiting_profile"
SIP_STATE_CONNECTING = "connecting"
SIP_STATE_REGISTERED = "registered"
SIP_STATE_RECONNECTING = "reconnecting"
SIP_STATE_CREDENTIALS_REJECTED = "credentials_rejected"
SIP_STATE_SESSION_EXPIRED = "session_expired"
SIP_STATES = [
    SIP_STATE_WAITING_PROFILE,
    SIP_STATE_CONNECTING,
    SIP_STATE_REGISTERED,
    SIP_STATE_RECONNECTING,
    SIP_STATE_CREDENTIALS_REJECTED,
    SIP_STATE_SESSION_EXPIRED,
]


def signal_sip_status(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_sip_status"


@dataclass
class SipStatus:
    """SIP health of one config entry; holds no credentials or addresses."""

    state: str = SIP_STATE_WAITING_PROFILE
    changed_at: datetime | None = None
    last_registered_at: datetime | None = None
    last_error: str | None = None
    reconnects: int = 0

    def update(self, state: str, error: str | None = None) -> None:
        now = datetime.now(UTC)
        if state != self.state:
            self.changed_at = now
        if state == SIP_STATE_REGISTERED:
            self.last_registered_at = now
        if state == SIP_STATE_RECONNECTING:
            self.reconnects += 1
        if error is not None:
            self.last_error = error
        self.state = state

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "changed_at": _iso(self.changed_at),
            "last_registered_at": _iso(self.last_registered_at),
            "last_error": self.last_error,
            "reconnects": self.reconnects,
        }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None
