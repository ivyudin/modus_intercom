from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import re
from dataclasses import dataclass
from secrets import token_hex
from typing import Awaitable, Callable
from uuid import uuid4

from .const import (
    SIP_CONNECT_TIMEOUT,
    SIP_PORT,
    SIP_RECONNECT_DELAY,
    SIP_REGISTER_EXPIRES,
    SIP_RESPONSE_TIMEOUT,
)

_LOGGER = logging.getLogger(__name__)

_DIGEST_PARAM_RE = re.compile(r'(\w+)\s*=\s*(?:"([^"]*)"|([^,\s]+))')
_CONTACT_EXPIRES_RE = re.compile(r"(?:^|;)\s*expires\s*=\s*(\d+)", re.IGNORECASE)
_MAX_SIP_BODY_SIZE = 64 * 1024

CallCallback = Callable[[str], Awaitable[None] | None]


@dataclass
class _SIPMessage:
    start_line: str
    headers: dict[str, list[str]]
    body: bytes

    def first(self, name: str) -> str | None:
        normalized_name = name.lower()
        aliases = {
            "via": "v",
            "from": "f",
            "to": "t",
            "call-id": "i",
            "content-length": "l",
        }
        values = self.headers.get(normalized_name) or self.headers.get(
            aliases.get(normalized_name, "")
        )
        return values[0] if values else None


@dataclass
class _ActiveCall:
    invite: _SIPMessage
    device_ip: str
    to_tag: str
    notified: bool = False


class ModusSIPClient:
    """Minimal signalling-only SIP client for incoming Modus calls."""

    def __init__(
        self,
        sip_ip: str,
        sip_login: str,
        sip_password: str,
        *,
        port: int = SIP_PORT,
        on_incoming_call: CallCallback | None = None,
        on_call_ended: CallCallback | None = None,
    ) -> None:
        self._sip_ip = sip_ip
        self._sip_login = sip_login
        self._sip_password = sip_password
        self._port = port
        self._on_incoming_call = on_incoming_call
        self._on_call_ended = on_call_ended

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._write_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._local_host = "127.0.0.1"
        self._local_port = SIP_PORT

        self._register_call_id = f"{uuid4()}@home-assistant"
        self._from_tag = token_hex(8)
        self._register_cseq = 0
        self._pending_register_cseq: int | None = None
        self._register_deadline = 0.0
        self._refresh_deadline = 0.0
        self._expires = SIP_REGISTER_EXPIRES
        self._registered = False
        self._auth: dict[str, str] | None = None
        self._nonce_count = 0

        self._active_calls: dict[str, _ActiveCall] = {}

    @property
    def registered(self) -> bool:
        return self._registered

    async def async_run(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._connect_and_run()
            except asyncio.CancelledError:
                raise
            except (EOFError, ConnectionError, asyncio.IncompleteReadError) as err:
                if not self._stop_event.is_set():
                    _LOGGER.warning("Modus SIP connection ended: %s", err)
            except Exception:
                if not self._stop_event.is_set():
                    _LOGGER.warning("Modus SIP session failed", exc_info=True)
            finally:
                await self._close_connection()
                await self._end_all_calls()

            if not self._stop_event.is_set():
                _LOGGER.info(
                    "Reconnecting Modus SIP in %s seconds", SIP_RECONNECT_DELAY
                )
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(), timeout=SIP_RECONNECT_DELAY
                    )
                except asyncio.TimeoutError:
                    pass

    async def async_stop(self) -> None:
        self._stop_event.set()
        await self._close_connection()
        await self._end_all_calls()

    async def _connect_and_run(self) -> None:
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self._sip_ip, self._port),
            timeout=SIP_CONNECT_TIMEOUT,
        )
        sockname = self._writer.get_extra_info("sockname")
        if sockname:
            self._local_host = str(sockname[0])
            self._local_port = int(sockname[1])

        self._registered = False
        self._auth = None
        self._nonce_count = 0
        await self._send_register()

        while not self._stop_event.is_set():
            timeout = self._next_timeout()
            try:
                message = await asyncio.wait_for(
                    self._read_message(), timeout=timeout
                )
            except asyncio.TimeoutError:
                if self._pending_register_cseq is not None:
                    raise TimeoutError("SIP REGISTER response timed out")
                await self._send_register()
                continue
            await self._handle_message(message)

    def _next_timeout(self) -> float:
        loop_time = asyncio.get_running_loop().time()
        deadline = (
            self._register_deadline
            if self._pending_register_cseq is not None
            else self._refresh_deadline
        )
        return max(0.1, deadline - loop_time)

    async def _handle_message(self, message: _SIPMessage) -> None:
        if message.start_line.startswith("SIP/2.0"):
            await self._handle_response(message)
            return

        parts = message.start_line.split(" ", 1)
        method = parts[0].upper() if parts else ""
        if method == "INVITE":
            await self._handle_invite(message)
        elif method == "ACK":
            return
        elif method == "BYE":
            await self._send_response(message, 200, "OK")
            await self._finish_call(message.first("call-id"))
        elif method == "CANCEL":
            await self._handle_cancel(message)
        elif method == "OPTIONS":
            await self._send_response(
                message, 200, "OK", to_tag=self._request_to_tag(message)
            )
        else:
            await self._send_response(
                message,
                501,
                "Not Implemented",
                to_tag=self._request_to_tag(message),
            )

    async def _handle_response(self, message: _SIPMessage) -> None:
        cseq = self._parse_cseq(message.first("cseq"))
        if (
            cseq is None
            or cseq[1] != "REGISTER"
            or cseq[0] != self._pending_register_cseq
        ):
            return

        status = self._status_code(message)
        if status < 200:
            return
        if status in (401, 407):
            challenge_name = (
                "www-authenticate" if status == 401 else "proxy-authenticate"
            )
            challenge = message.first(challenge_name)
            if not challenge:
                raise RuntimeError("SIP authentication challenge is missing")
            auth = self._parse_digest(challenge)
            if not auth.get("realm") or not auth.get("nonce"):
                raise RuntimeError("SIP authentication challenge is incomplete")
            algorithm = auth.get("algorithm", "MD5").upper()
            if algorithm != "MD5":
                raise RuntimeError(f"Unsupported SIP digest algorithm {algorithm}")
            qop_values = {
                value.strip().lower()
                for value in auth.get("qop", "").split(",")
                if value.strip()
            }
            if qop_values and "auth" not in qop_values:
                raise RuntimeError("SIP digest challenge does not support qop=auth")
            if self._auth is None or self._auth.get("nonce") != auth["nonce"]:
                self._nonce_count = 0
            auth["header"] = (
                "Authorization" if status == 401 else "Proxy-Authorization"
            )
            self._auth = auth
            await self._send_register()
            return
        if status == 423:
            min_expires = message.first("min-expires")
            try:
                self._expires = max(self._expires, int(min_expires or ""))
            except ValueError as err:
                raise RuntimeError(
                    "SIP registrar rejected registration expiry"
                ) from err
            await self._send_register()
            return
        if 200 <= status < 300:
            self._pending_register_cseq = None
            self._registered = True
            self._expires = self._response_expires(message)
            self._refresh_deadline = (
                asyncio.get_running_loop().time() + max(1.0, self._expires / 2)
            )
            _LOGGER.info(
                "Modus SIP account registered; refresh in %s seconds",
                max(1, self._expires // 2),
            )
            return
        raise RuntimeError(f"SIP registration failed with status {status}")

    async def _handle_invite(self, message: _SIPMessage) -> None:
        call_id = message.first("call-id")
        call = self._active_calls.get(call_id or "")
        is_new = call is None
        if call is None:
            device_ip = normalize_device_ip(message.first("x-device-ip"))
            call = _ActiveCall(
                invite=message,
                device_ip=device_ip,
                to_tag=token_hex(8),
            )
            if call_id:
                self._active_calls[call_id] = call

        await self._send_response(message, 100, "Trying")
        await self._send_response(message, 180, "Ringing", to_tag=call.to_tag)
        await self._send_response(
            message,
            200,
            "OK",
            to_tag=call.to_tag,
            extra_headers=[
                f"Contact: <{self._contact_uri()}>",
                "Allow: INVITE, ACK, CANCEL, BYE, OPTIONS",
                "Content-Type: application/sdp",
            ],
            body=self._inactive_sdp(),
        )

        if not call_id:
            _LOGGER.warning("Incoming Modus SIP INVITE has no Call-ID")
        if not call.device_ip:
            _LOGGER.warning("Incoming Modus SIP INVITE has no X-DEVICE-IP")
        if is_new and call.device_ip:
            call.notified = True
            await self._invoke_callback(self._on_incoming_call, call.device_ip)
            _LOGGER.info("Incoming Modus call from %s", call.device_ip)

    async def _handle_cancel(self, message: _SIPMessage) -> None:
        call_id = message.first("call-id")
        call = self._active_calls.get(call_id or "")
        await self._send_response(
            message,
            200,
            "OK",
            to_tag=call.to_tag if call is not None else self._request_to_tag(message),
        )
        if call is not None:
            await self._send_response(
                call.invite,
                487,
                "Request Terminated",
                to_tag=call.to_tag,
            )
        await self._finish_call(call_id)

    async def _finish_call(self, call_id: str | None) -> None:
        if not call_id:
            return
        call = self._active_calls.pop(call_id, None)
        if call is not None and call.notified:
            await self._invoke_callback(self._on_call_ended, call.device_ip)

    async def _end_all_calls(self) -> None:
        calls = list(self._active_calls.values())
        self._active_calls.clear()
        for call in calls:
            if call.notified:
                await self._invoke_callback(self._on_call_ended, call.device_ip)

    async def _send_register(self) -> None:
        self._register_cseq += 1
        cseq = self._register_cseq
        request_uri = self._server_uri()
        identity = f"sip:{self._sip_login}@{self._format_host(self._sip_ip)}"
        headers = [
            (
                "Via: SIP/2.0/TCP "
                f"{self._format_host(self._local_host)}:{self._local_port};"
                f"branch=z9hG4bK{token_hex(12)};rport;alias"
            ),
            "Max-Forwards: 70",
            f"From: <{identity}>;tag={self._from_tag}",
            f"To: <{identity}>",
            f"Call-ID: {self._register_call_id}",
            f"CSeq: {cseq} REGISTER",
            f"Contact: <{self._contact_uri()}>;expires={self._expires}",
            f"Expires: {self._expires}",
            "Supported: path, outbound",
            "User-Agent: Modus Intercom Home Assistant",
        ]
        if self._auth is not None:
            header_name = self._auth.get("header", "Authorization")
            headers.append(
                f"{header_name}: {self._digest_authorization('REGISTER', request_uri)}"
            )
        await self._send(f"REGISTER {request_uri} SIP/2.0", headers)
        self._pending_register_cseq = cseq
        self._register_deadline = (
            asyncio.get_running_loop().time() + SIP_RESPONSE_TIMEOUT
        )

    async def _send_response(
        self,
        request: _SIPMessage,
        status: int,
        reason: str,
        *,
        to_tag: str | None = None,
        extra_headers: list[str] | None = None,
        body: bytes = b"",
    ) -> None:
        headers: list[str] = []
        for via in request.headers.get("via", []) or request.headers.get("v", []):
            headers.append(f"Via: {via}")
        for name in ("from", "to", "call-id", "cseq"):
            value = request.first(name)
            if value is None:
                continue
            if name == "to" and to_tag and ";tag=" not in value.lower():
                value = f"{value};tag={to_tag}"
            headers.append(f"{self._display_header(name)}: {value}")
        headers.append("Server: Modus Intercom Home Assistant")
        if extra_headers:
            headers.extend(extra_headers)
        await self._send(f"SIP/2.0 {status} {reason}", headers, body)

    async def _send(
        self, start_line: str, headers: list[str], body: bytes = b""
    ) -> None:
        writer = self._writer
        if writer is None or writer.is_closing():
            raise ConnectionError("SIP connection is not open")
        packet = (
            start_line
            + "\r\n"
            + "\r\n".join(headers)
            + f"\r\nContent-Length: {len(body)}\r\n\r\n"
        ).encode() + body
        async with self._write_lock:
            writer.write(packet)
            await writer.drain()

    async def _read_message(self) -> _SIPMessage:
        reader = self._reader
        if reader is None:
            raise ConnectionError("SIP connection is not open")

        while True:
            raw_headers = await reader.readuntil(b"\r\n\r\n")
            raw_headers = raw_headers.lstrip(b"\r\n")
            if raw_headers != b"\r\n\r\n" and raw_headers:
                break

        lines = raw_headers[:-4].decode(errors="replace").split("\r\n")
        if not lines or not lines[0]:
            raise ValueError("SIP message has no start line")
        headers: dict[str, list[str]] = {}
        current_name: str | None = None
        for line in lines[1:]:
            if line[:1] in (" ", "\t") and current_name:
                headers[current_name][-1] += " " + line.strip()
                continue
            if ":" not in line:
                continue
            name, value = line.split(":", 1)
            current_name = name.strip().lower()
            headers.setdefault(current_name, []).append(value.strip())

        length_value = (headers.get("content-length") or headers.get("l") or ["0"])[0]
        try:
            length = int(length_value)
        except ValueError as err:
            raise ValueError("Invalid SIP Content-Length") from err
        if length < 0 or length > _MAX_SIP_BODY_SIZE:
            raise ValueError("SIP body exceeds the allowed size")
        body = await reader.readexactly(length) if length else b""
        return _SIPMessage(lines[0], headers, body)

    def _digest_authorization(self, method: str, uri: str) -> str:
        auth = self._auth or {}
        realm = auth.get("realm", "")
        nonce = auth.get("nonce", "")
        qop_values = {
            value.strip().lower()
            for value in auth.get("qop", "").split(",")
            if value.strip()
        }
        qop = "auth" if "auth" in qop_values else ""
        cnonce = token_hex(16)
        self._nonce_count += 1
        nc = f"{self._nonce_count:08x}"
        ha1 = self._md5(f"{self._sip_login}:{realm}:{self._sip_password}")
        ha2 = self._md5(f"{method}:{uri}")
        response = (
            self._md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
            if qop
            else self._md5(f"{ha1}:{nonce}:{ha2}")
        )
        values = [
            f'username="{self._sip_login}"',
            f'realm="{realm}"',
            f'nonce="{nonce}"',
            f'uri="{uri}"',
            f'response="{response}"',
            "algorithm=MD5",
        ]
        if qop:
            values.extend((f"qop={qop}", f"nc={nc}", f'cnonce="{cnonce}"'))
        if opaque := auth.get("opaque"):
            values.append(f'opaque="{opaque}"')
        return "Digest " + ", ".join(values)

    def _response_expires(self, message: _SIPMessage) -> int:
        expires = message.first("expires")
        if expires:
            try:
                return max(1, int(expires))
            except ValueError:
                pass
        contact = message.first("contact") or ""
        match = _CONTACT_EXPIRES_RE.search(contact)
        if match:
            return max(1, int(match.group(1)))
        return self._expires

    def _inactive_sdp(self) -> bytes:
        address_type = "IP6" if ":" in self._local_host else "IP4"
        return (
            "v=0\r\n"
            f"o=modus 0 0 IN {address_type} {self._local_host}\r\n"
            "s=Modus Intercom\r\n"
            f"c=IN {address_type} {self._local_host}\r\n"
            "t=0 0\r\n"
            "m=audio 0 RTP/AVP 0\r\n"
            "a=inactive\r\n"
        ).encode()

    def _server_uri(self) -> str:
        return f"sip:{self._format_host(self._sip_ip)}"

    def _contact_uri(self) -> str:
        return (
            f"sip:{self._sip_login}@{self._format_host(self._local_host)}:"
            f"{self._local_port};transport=tcp"
        )

    @staticmethod
    async def _invoke_callback(
        callback: CallCallback | None, device_ip: str
    ) -> None:
        if callback is None:
            return
        try:
            result = callback(device_ip)
            if inspect.isawaitable(result):
                await result
        except Exception:
            _LOGGER.warning("Modus SIP callback failed", exc_info=True)

    @staticmethod
    def _parse_digest(value: str) -> dict[str, str]:
        if value.lower().startswith("digest "):
            value = value[7:]
        return {
            match.group(1).lower(): match.group(2) or match.group(3) or ""
            for match in _DIGEST_PARAM_RE.finditer(value)
        }

    @staticmethod
    def _parse_cseq(value: str | None) -> tuple[int, str] | None:
        if not value:
            return None
        parts = value.split()
        if len(parts) != 2:
            return None
        try:
            return int(parts[0]), parts[1].upper()
        except ValueError:
            return None

    @staticmethod
    def _status_code(message: _SIPMessage) -> int:
        try:
            return int(message.start_line.split(" ", 2)[1])
        except (IndexError, ValueError):
            return 0

    @staticmethod
    def _request_to_tag(message: _SIPMessage) -> str:
        to_header = message.first("to") or ""
        match = re.search(r";\s*tag=([^;\s>]+)", to_header, re.IGNORECASE)
        return match.group(1) if match else token_hex(8)

    @staticmethod
    def _md5(value: str) -> str:
        return hashlib.md5(value.encode(), usedforsecurity=False).hexdigest()

    @staticmethod
    def _format_host(host: str) -> str:
        return f"[{host}]" if ":" in host and not host.startswith("[") else host

    @staticmethod
    def _display_header(name: str) -> str:
        return {"call-id": "Call-ID", "cseq": "CSeq"}.get(name, name.title())

    async def _close_connection(self) -> None:
        self._registered = False
        self._pending_register_cseq = None
        writer = self._writer
        self._writer = None
        self._reader = None
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


def normalize_device_ip(value: object) -> str:
    return value.strip().lower() if isinstance(value, str) else ""
