"""Unit tests for SIP parsing, digest auth and SDP building."""
from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from component_loader import load

sip: Any = load("sip")


def _client() -> Any:
    return sip.ModusSIPClient("83.0.0.1", "160261", "s3cret")


def _md5(value: str) -> str:
    return hashlib.md5(value.encode()).hexdigest()


def _read(raw: bytes) -> Any:
    async def run() -> Any:
        reader = asyncio.StreamReader()
        reader.feed_data(raw)
        reader.feed_eof()
        client = _client()
        client._reader = reader
        return await client._read_message()

    return asyncio.run(run())


def test_parse_digest_quoted_and_bare_values() -> None:
    parsed = sip.ModusSIPClient._parse_digest(
        'Digest realm="asterisk", nonce="1a2b", algorithm=MD5, qop="auth,auth-int", opaque="xyz"'
    )
    assert parsed == {
        "realm": "asterisk",
        "nonce": "1a2b",
        "algorithm": "MD5",
        "qop": "auth,auth-int",
        "opaque": "xyz",
    }


def test_digest_response_matches_rfc2617_with_qop() -> None:
    client = _client()
    client._auth = {"realm": "asterisk", "nonce": "abc", "qop": "auth", "opaque": "o"}
    header = client._digest_authorization("REGISTER", "sip:83.0.0.1")
    values = sip.ModusSIPClient._parse_digest(header)

    ha1 = _md5("160261:asterisk:s3cret")
    ha2 = _md5("REGISTER:sip:83.0.0.1")
    expected = _md5(f"{ha1}:abc:{values['nc']}:{values['cnonce']}:auth:{ha2}")
    assert values["response"] == expected
    assert values["nc"] == "00000001"
    assert values["opaque"] == "o"
    assert values["username"] == "160261"


def test_digest_nonce_count_increments() -> None:
    client = _client()
    client._auth = {"realm": "asterisk", "nonce": "abc", "qop": "auth"}
    client._digest_authorization("REGISTER", "sip:x")
    second = sip.ModusSIPClient._parse_digest(
        client._digest_authorization("REGISTER", "sip:x")
    )
    assert second["nc"] == "00000002"


def test_digest_without_qop_uses_legacy_formula() -> None:
    client = _client()
    client._auth = {"realm": "asterisk", "nonce": "abc"}
    values = sip.ModusSIPClient._parse_digest(
        client._digest_authorization("REGISTER", "sip:83.0.0.1")
    )
    ha1 = _md5("160261:asterisk:s3cret")
    ha2 = _md5("REGISTER:sip:83.0.0.1")
    assert values["response"] == _md5(f"{ha1}:abc:{ha2}")
    assert "qop" not in values


def test_read_message_compact_and_folded_headers() -> None:
    body = b"v=0\r\n"
    message = _read(
        b"\r\n\r\n"
        b"INVITE sip:160261@10.0.0.2:5060 SIP/2.0\r\n"
        b"v: SIP/2.0/TCP 83.0.0.1;branch=z9hG4bK1\r\n"
        b"i: abc@83.0.0.1\r\n"
        b"f: <sip:1@83.0.0.1>;tag=1\r\n"
        b"m: <sip:1@83.0.0.1:5060>\r\n"
        b"X-DEVICE-IP: 94.1.1.1:20530\r\n"
        b"Subject: first part\r\n"
        b"  second part\r\n"
        b"l: 5\r\n\r\n" + body
    )
    assert message.start_line.startswith("INVITE")
    assert message.first("Call-ID") == "abc@83.0.0.1"
    assert message.first("via") == "SIP/2.0/TCP 83.0.0.1;branch=z9hG4bK1"
    assert message.first("contact") == "<sip:1@83.0.0.1:5060>"
    assert message.first("x-device-ip") == "94.1.1.1:20530"
    assert message.first("subject") == "first part second part"
    assert message.body == body


def test_no_media_sdp_answers_audio_on_port_9_and_rejects_video() -> None:
    offer = (
        b"v=0\r\nc=IN IP4 10.0.0.1\r\n"
        b"m=audio 4000 RTP/AVP 0 8 101\r\na=rtpmap:0 PCMU/8000\r\n"
        b"a=rtpmap:8 PCMA/8000\r\na=rtpmap:101 telephone-event/8000\r\n"
        b"a=fmtp:101 0-16\r\na=sendrecv\r\n"
        b"m=video 4002 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"
    )
    answer = _client()._no_media_sdp(offer).decode()
    assert "m=audio 9 RTP/AVP 0 8 101" in answer
    assert "a=fmtp:101 0-16" in answer
    assert "a=inactive" in answer
    assert "a=sendrecv" not in answer
    assert "m=video 0 RTP/AVP 96" in answer
    assert "H264" not in answer


def test_no_media_sdp_without_offer_falls_back_to_pcma() -> None:
    answer = _client()._no_media_sdp(b"").decode()
    assert "m=audio 9 RTP/AVP 8" in answer
    assert "a=rtpmap:8 PCMA/8000" in answer


def test_uri_from_header() -> None:
    uri = sip.ModusSIPClient._uri_from_header
    assert uri('"Panel" <sip:1@83.0.0.1:5060;transport=tcp>;expires=60') == (
        "sip:1@83.0.0.1:5060;transport=tcp"
    )
    assert uri("sip:1@83.0.0.1;expires=60") == "sip:1@83.0.0.1"
    assert uri(None) is None
    assert uri("") is None


def test_parse_cseq_and_status() -> None:
    assert sip.ModusSIPClient._parse_cseq("12 register") == (12, "REGISTER")
    assert sip.ModusSIPClient._parse_cseq("x REGISTER") is None
    assert sip.ModusSIPClient._parse_cseq(None) is None
    message = sip._SIPMessage("SIP/2.0 401 Unauthorized", {}, b"")
    assert sip.ModusSIPClient._status_code(message) == 401


def test_normalize_device_ip() -> None:
    assert sip.normalize_device_ip("  94.1.1.1:20530 ") == "94.1.1.1:20530"
    assert sip.normalize_device_ip(None) == ""


class _FakeWriter:
    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None:
        return None

    def is_closing(self) -> bool:
        return False


def test_reconnect_delay_is_immediate_then_exponential_with_cap() -> None:
    delays = [sip.reconnect_delay(n) for n in range(1, 9)]
    assert delays == [0, 30, 60, 120, 240, 300, 300, 300]


def test_unanswered_call_is_ended_with_480_not_603() -> None:
    ended: list[str] = []

    async def run() -> bytes:
        client = sip.ModusSIPClient(
            "83.0.0.1", "160261", "s3cret", on_call_ended=ended.append
        )
        writer = _FakeWriter()
        client._writer = writer
        invite = sip._SIPMessage(
            "INVITE sip:160261@10.0.0.2 SIP/2.0",
            {
                "via": ["SIP/2.0/TCP 83.0.0.1;branch=z9hG4bK1"],
                "from": ["<sip:1@83.0.0.1>;tag=a"],
                "to": ["<sip:160261@83.0.0.1>"],
                "call-id": ["c1"],
                "cseq": ["1 INVITE"],
            },
            b"",
        )
        client._active_calls["c1"] = sip._ActiveCall(
            invite=invite, device_ip="94.1.1.1:20530", to_tag="t", deadline=0.0,
            notified=True,
        )
        await client._end_call("c1")
        return bytes(writer.data)

    sent = asyncio.run(run()).decode()
    assert sent.startswith("SIP/2.0 480 Temporarily Unavailable")
    assert "To: <sip:160261@83.0.0.1>;tag=t" in sent
    assert ended == ["94.1.1.1:20530"]
