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
    SIP_KEEPALIVE_INTERVAL,
    SIP_MAX_AUTH_ATTEMPTS,
    SIP_MAX_CALL_DURATION,
    SIP_PORT,
    SIP_RECONNECT_DELAY,
    SIP_RECONNECT_MAX_DELAY,
    SIP_REGISTER_EXPIRES,
    SIP_RESPONSE_TIMEOUT,
    SIP_UNREGISTER_TIMEOUT,
)
from .runtime_status import (
    SIP_STATE_CONNECTING,
    SIP_STATE_RECONNECTING,
    SIP_STATE_REGISTERED,
)

_LOGGER = logging.getLogger(__name__)

_DIGEST_PARAM_RE = re.compile(r'(\w+)\s*=\s*(?:"([^"]*)"|([^,\s]+))')
_CONTACT_EXPIRES_RE = re.compile(r"(?:^|;)\s*expires\s*=\s*(\d+)", re.IGNORECASE)
_ANGLE_URI_RE = re.compile(r"<([^>]+)>")
_MAX_SIP_BODY_SIZE = 64 * 1024
_KEEPALIVE_PING = b"\r\n\r\n"
_HEADER_ALIASES = {
    "via": "v",
    "from": "f",
    "to": "t",
    "call-id": "i",
    "content-length": "l",
    "contact": "m",
    "content-type": "c",
}
_CREDENTIALS_REJECTED_STATUSES = frozenset({403, 404})

CallCallback = Callable[[str], Awaitable[None] | None]
StateCallback = Callable[[str, str | None], None]


class SIPAuthenticationError(Exception):
    """Registrar rejected the SIP credentials."""


@dataclass
class _SIPMessage:
    start_line: str
    headers: dict[str, list[str]]
    body: bytes

    def all(self, name: str) -> list[str]:
        normalized_name = name.lower()
        return self.headers.get(normalized_name) or self.headers.get(
            _HEADER_ALIASES.get(normalized_name, ""), []
        )

    def first(self, name: str) -> str | None:
        values = self.all(name)
        return values[0] if values else None


@dataclass
class _ActiveCall:
    invite: _SIPMessage
    device_ip: str
    to_tag: str
    deadline: float
    answered: bool = False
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
        on_state_change: StateCallback | None = None,
    ) -> None:
        self._sip_ip = sip_ip
        self._sip_login = sip_login
        self._sip_password = sip_password
        self._port = port
        self._on_incoming_call = on_incoming_call
        self._on_call_ended = on_call_ended
        self._on_state_change = on_state_change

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
        self._keepalive_deadline = 0.0
        self._expires = SIP_REGISTER_EXPIRES
        self._registered = False
        self._registered_this_session = False
        self._auth: dict[str, str] | None = None
        self._auth_attempts = 0
        self._nonce_count = 0
        self._unregistering = False
        self._unregister_done = asyncio.Event()

        self._dialog_cseq = 0
        self._active_calls: dict[str, _ActiveCall] = {}

    @property
    def registered(self) -> bool:
        return self._registered

    async def async_run(self) -> None:
        """Run until stopped; raises SIPAuthenticationError on rejected credentials."""
        failures = 0
        while not self._stop_event.is_set():
            self._registered_this_session = False
            self._notify_state(SIP_STATE_CONNECTING)
            error: str | None = None
            try:
                await self._connect_and_run()
            except (asyncio.CancelledError, SIPAuthenticationError):
                raise
            except (
                EOFError,
                ConnectionError,
                TimeoutError,
                asyncio.IncompleteReadError,
            ) as err:
                error = f"{type(err).__name__}: {err}"
                if not self._stop_event.is_set():
                    _LOGGER.warning("Modus SIP connection ended: %s", err)
            except Exception as err:
                error = f"{type(err).__name__}: {err}"
                if not self._stop_event.is_set():
                    _LOGGER.warning("Modus SIP session failed", exc_info=True)
            finally:
                await self._close_connection()
                await self._end_all_calls()

            if self._stop_event.is_set():
                break
            self._notify_state(SIP_STATE_RECONNECTING, error or "Connection closed")
            # A session that got registered was healthy: its first failure is
            # likely a one-off (e.g. a lost REGISTER), so retry at once.
            failures = 1 if self._registered_this_session else failures + 1
            delay = reconnect_delay(failures)
            if not delay:
                _LOGGER.info("Reconnecting Modus SIP now")
                continue
            _LOGGER.info("Reconnecting Modus SIP in %s seconds", delay)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def async_stop(self) -> None:
        self._stop_event.set()
        await self._end_all_calls()
        await self._unregister()
        await self._close_connection()

    async def _connect_and_run(self) -> None:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self._sip_ip, self._port),
            timeout=SIP_CONNECT_TIMEOUT,
        )
        self._reader, self._writer = reader, writer
        sockname = writer.get_extra_info("sockname")
        if sockname:
            self._local_host = str(sockname[0])
            self._local_port = int(sockname[1])

        self._registered = False
        self._auth = None
        self._auth_attempts = 0
        self._nonce_count = 0
        await self._send_register()

        # Reading and timers run separately: cancelling a read on timeout
        # could drop a half-read message and break TCP framing.
        tasks = (
            asyncio.create_task(self._read_loop()),
            asyncio.create_task(self._timer_loop()),
        )
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        for task in done:
            task.result()

    async def _read_loop(self) -> None:
        while True:
            message = await self._read_message()
            await self._handle_message(message)

    async def _timer_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(self._next_timeout())
            if self._stop_event.is_set():
                continue
            now = loop.time()
            if self._pending_register_cseq is not None:
                if now >= self._register_deadline:
                    raise TimeoutError("SIP REGISTER response timed out")
            elif now >= self._refresh_deadline:
                await self._send_register()
            for call_id, call in list(self._active_calls.items()):
                if now >= call.deadline:
                    _LOGGER.info(
                        "Modus call from %s exceeded %s seconds; ending it",
                        call.device_ip or "unknown device",
                        SIP_MAX_CALL_DURATION,
                    )
                    await self._end_call(call_id)
            if now >= self._keepalive_deadline:
                await self._send_raw(_KEEPALIVE_PING)

    def _next_timeout(self) -> float:
        if self._stop_event.is_set():
            return SIP_KEEPALIVE_INTERVAL
        deadlines = [
            self._register_deadline
            if self._pending_register_cseq is not None
            else self._refresh_deadline,
            self._keepalive_deadline,
            *(call.deadline for call in self._active_calls.values()),
        ]
        return max(0.1, min(deadlines) - asyncio.get_running_loop().time())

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
            await self._handle_bye(message)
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
            self._auth_attempts += 1
            if self._auth_attempts >= SIP_MAX_AUTH_ATTEMPTS:
                if self._unregistering:
                    self._complete_unregister()
                    return
                raise SIPAuthenticationError(
                    f"SIP registrar rejected credentials after "
                    f"{self._auth_attempts} attempts (status {status})"
                )
            self._apply_auth_challenge(message, status)
            await self._send_register()
            return

        self._auth_attempts = 0
        if self._unregistering:
            self._complete_unregister()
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
            self._registered_this_session = True
            self._notify_state(SIP_STATE_REGISTERED)
            self._expires = self._response_expires(message)
            self._refresh_deadline = (
                asyncio.get_running_loop().time() + max(1.0, self._expires / 2)
            )
            _LOGGER.info(
                "Modus SIP account registered; refresh in %s seconds",
                max(1, self._expires // 2),
            )
            return
        if status in _CREDENTIALS_REJECTED_STATUSES:
            raise SIPAuthenticationError(
                f"SIP registrar rejected credentials (status {status})"
            )
        raise RuntimeError(f"SIP registration failed with status {status}")

    def _apply_auth_challenge(self, message: _SIPMessage, status: int) -> None:
        challenge_name = "www-authenticate" if status == 401 else "proxy-authenticate"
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
        auth["header"] = "Authorization" if status == 401 else "Proxy-Authorization"
        self._auth = auth

    async def _handle_invite(self, message: _SIPMessage) -> None:
        call_id = message.first("call-id")
        call = self._active_calls.get(call_id or "")
        is_new = call is None
        if call is None:
            call = _ActiveCall(
                invite=message,
                device_ip=normalize_device_ip(message.first("x-device-ip")),
                to_tag=token_hex(8),
                deadline=asyncio.get_running_loop().time() + SIP_MAX_CALL_DURATION,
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
            body=self._no_media_sdp(message.body),
        )
        call.answered = True

        if not call_id:
            _LOGGER.warning("Incoming Modus SIP INVITE has no Call-ID")
        if not call.device_ip:
            _LOGGER.warning("Incoming Modus SIP INVITE has no X-DEVICE-IP")
        if is_new and call.device_ip:
            call.notified = True
            await self._invoke_callback(self._on_incoming_call, call.device_ip)
            _LOGGER.info("Incoming Modus call from %s", call.device_ip)

    async def _handle_bye(self, message: _SIPMessage) -> None:
        call_id = message.first("call-id")
        call = self._active_calls.get(call_id or "")
        if call is None:
            await self._send_response(
                message,
                481,
                "Call/Transaction Does Not Exist",
                to_tag=self._request_to_tag(message),
            )
            return
        await self._send_response(message, 200, "OK")
        await self._finish_call(call_id)

    async def _handle_cancel(self, message: _SIPMessage) -> None:
        call_id = message.first("call-id")
        call = self._active_calls.get(call_id or "")
        await self._send_response(
            message,
            200,
            "OK",
            to_tag=call.to_tag if call is not None else self._request_to_tag(message),
        )
        if call is None or call_id is None:
            return
        if call.answered:
            # A final response was already sent, so 487 is not allowed:
            # the established dialog has to be closed with BYE instead.
            await self._end_call(call_id)
            return
        await self._send_response(
            call.invite, 487, "Request Terminated", to_tag=call.to_tag
        )
        await self._finish_call(call_id)

    async def _end_call(self, call_id: str) -> None:
        call = self._active_calls.get(call_id)
        if call is None:
            return
        try:
            if call.answered:
                await self._send_bye(call)
            else:
                # Not 603: a 6xx is a global failure and makes Asterisk
                # cancel the parallel ring on the user's phone too.
                await self._send_response(
                    call.invite, 480, "Temporarily Unavailable", to_tag=call.to_tag
                )
        except ConnectionError as err:
            _LOGGER.debug("Could not end Modus SIP call cleanly: %s", err)
        await self._finish_call(call_id)

    async def _finish_call(self, call_id: str | None) -> None:
        if not call_id:
            return
        call = self._active_calls.pop(call_id, None)
        if call is not None and call.notified:
            await self._invoke_callback(self._on_call_ended, call.device_ip)

    async def _end_all_calls(self) -> None:
        for call_id in list(self._active_calls):
            await self._end_call(call_id)

    async def _send_bye(self, call: _ActiveCall) -> None:
        invite = call.invite
        self._dialog_cseq += 1
        target = self._uri_from_header(invite.first("contact")) or self._server_uri()
        local_identity = invite.first("to") or ""
        if ";tag=" not in local_identity.lower():
            local_identity = f"{local_identity};tag={call.to_tag}"
        headers = [
            (
                "Via: SIP/2.0/TCP "
                f"{self._format_host(self._local_host)}:{self._local_port};"
                f"branch=z9hG4bK{token_hex(12)};rport"
            ),
            "Max-Forwards: 70",
            f"From: {local_identity}",
            f"To: {invite.first('from') or ''}",
            f"Call-ID: {invite.first('call-id') or ''}",
            f"CSeq: {self._dialog_cseq} BYE",
            *(f"Route: {route}" for route in invite.all("record-route")),
            "User-Agent: Modus Intercom Home Assistant",
        ]
        await self._send(f"BYE {target} SIP/2.0", headers)

    async def _unregister(self) -> None:
        writer = self._writer
        if not self._registered or writer is None or writer.is_closing():
            return
        self._unregistering = True
        self._unregister_done.clear()
        self._auth_attempts = 0
        try:
            await self._send_register()
            await asyncio.wait_for(
                self._unregister_done.wait(), timeout=SIP_UNREGISTER_TIMEOUT
            )
        except (ConnectionError, asyncio.TimeoutError) as err:
            _LOGGER.debug("Modus SIP unregister did not complete: %s", err)
        finally:
            self._unregistering = False

    def _complete_unregister(self) -> None:
        self._pending_register_cseq = None
        self._registered = False
        self._unregister_done.set()

    async def _send_register(self) -> None:
        self._register_cseq += 1
        cseq = self._register_cseq
        expires = 0 if self._unregistering else self._expires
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
            f"Contact: <{self._contact_uri()}>;expires={expires}",
            f"Expires: {expires}",
            "Supported: path, outbound",
            "User-Agent: Modus Intercom Home Assistant",
        ]
        if self._auth is not None:
            header_name = self._auth.get("header", "Authorization")
            headers.append(
                f"{header_name}: {self._digest_authorization('REGISTER', request_uri)}"
            )
        self._pending_register_cseq = cseq
        self._register_deadline = (
            asyncio.get_running_loop().time() + SIP_RESPONSE_TIMEOUT
        )
        await self._send(f"REGISTER {request_uri} SIP/2.0", headers)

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
        headers = [f"Via: {via}" for via in request.all("via")]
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
        packet = (
            start_line
            + "\r\n"
            + "\r\n".join(headers)
            + f"\r\nContent-Length: {len(body)}\r\n\r\n"
        ).encode() + body
        await self._send_raw(packet)

    async def _send_raw(self, packet: bytes) -> None:
        writer = self._writer
        if writer is None or writer.is_closing():
            raise ConnectionError("SIP connection is not open")
        async with self._write_lock:
            writer.write(packet)
            await writer.drain()
        self._keepalive_deadline = (
            asyncio.get_running_loop().time() + SIP_KEEPALIVE_INTERVAL
        )

    async def _read_message(self) -> _SIPMessage:
        reader = self._reader
        if reader is None:
            raise ConnectionError("SIP connection is not open")

        # Leading CRLFs are keepalive pongs (RFC 5626) and are skipped.
        while True:
            raw_headers = await reader.readuntil(b"\r\n\r\n")
            raw_headers = raw_headers.lstrip(b"\r\n")
            if raw_headers:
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

    def _no_media_sdp(self, offer: bytes) -> bytes:
        """Answer the offered codecs on the discard port 9 with a=inactive."""
        sections: list[tuple[list[str], list[str]]] = []
        for raw_line in offer.decode(errors="replace").splitlines():
            line = raw_line.strip()
            if line.startswith("m="):
                sections.append((line[2:].split(), []))
            elif sections and line.startswith(("a=rtpmap:", "a=fmtp:")):
                sections[-1][1].append(line)
        if not any(len(parts) >= 4 and parts[0] == "audio" for parts, _ in sections):
            sections = [(["audio", "9", "RTP/AVP", "8"], ["a=rtpmap:8 PCMA/8000"])]

        address_type = "IP6" if ":" in self._local_host else "IP4"
        lines = [
            "v=0",
            f"o=modus 0 0 IN {address_type} {self._local_host}",
            "s=Modus Intercom",
            f"c=IN {address_type} {self._local_host}",
            "t=0 0",
        ]
        audio_answered = False
        for parts, attributes in sections:
            if len(parts) < 4:
                continue
            media, _, proto, *formats = parts
            if media == "audio" and not audio_answered:
                audio_answered = True
                lines.append(f"m=audio 9 {proto} {' '.join(formats)}")
                lines.extend(attributes)
                lines.append("a=inactive")
            else:
                lines.append(f"m={media} 0 {proto} {' '.join(formats)}")
        return ("\r\n".join(lines) + "\r\n").encode()

    def _server_uri(self) -> str:
        return f"sip:{self._format_host(self._sip_ip)}"

    def _contact_uri(self) -> str:
        return (
            f"sip:{self._sip_login}@{self._format_host(self._local_host)}:"
            f"{self._local_port};transport=tcp"
        )

    def _notify_state(self, state: str, error: str | None = None) -> None:
        if self._on_state_change is None:
            return
        try:
            self._on_state_change(state, error)
        except Exception:
            _LOGGER.warning("Modus SIP state callback failed", exc_info=True)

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
    def _uri_from_header(value: str | None) -> str | None:
        if not value:
            return None
        match = _ANGLE_URI_RE.search(value)
        uri = match.group(1) if match else value.split(";", 1)[0]
        return uri.strip() or None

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


def reconnect_delay(failures: int) -> float:
    """0 for the first failure, then SIP_RECONNECT_DELAY doubling up to the cap."""
    if failures <= 1:
        return 0
    return float(
        min(SIP_RECONNECT_DELAY * 2 ** (failures - 2), SIP_RECONNECT_MAX_DELAY)
    )


def normalize_device_ip(value: object) -> str:
    return value.strip().lower() if isinstance(value, str) else ""
