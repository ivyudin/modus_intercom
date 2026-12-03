"""ModusSIPClient end-to-end against a fake Asterisk over TCP.

Runs without Home Assistant: `pytest tests/` or `python3 tests/test_sip.py`.
"""
import asyncio
import sys
from typing import Any

from component_loader import load

sip: Any = load("sip")
FAST_TIMINGS = {
    "SIP_KEEPALIVE_INTERVAL": 0.3,
    "SIP_MAX_CALL_DURATION": 1.0,
    "SIP_RECONNECT_DELAY": 0.2,
    "SIP_UNREGISTER_TIMEOUT": 1.0,
}

OFFER = (
    "v=0\r\no=- 1 1 IN IP4 10.0.0.1\r\ns=-\r\nc=IN IP4 10.0.0.1\r\nt=0 0\r\n"
    "m=audio 4000 RTP/AVP 8 101\r\na=rtpmap:8 PCMA/8000\r\n"
    "a=rtpmap:101 telephone-event/8000\r\na=fmtp:101 0-16\r\na=sendrecv\r\n"
)


class FakeAsterisk:
    def __init__(self, register_mode="ok"):
        self.register_mode = register_mode
        self.queue: asyncio.Queue = asyncio.Queue()
        self.raw_pings = 0
        self.writer: asyncio.StreamWriter | None = None
        self.registers = []

    async def handle(self, reader, writer):
        self.writer = writer
        buf = b""
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    return
                buf += chunk
                while True:
                    if buf.startswith(b"\r\n\r\n"):
                        self.raw_pings += 1
                    buf = buf.lstrip(b"\r\n")
                    if b"\r\n\r\n" not in buf:
                        break
                    head, rest = buf.split(b"\r\n\r\n", 1)
                    length = 0
                    for line in head.split(b"\r\n"):
                        if line.lower().startswith(b"content-length:"):
                            length = int(line.split(b":", 1)[1])
                    if len(rest) < length:
                        break
                    body, buf = rest[:length], rest[length:]
                    await self.on_message(head.decode(), body.decode())
        except ConnectionError:
            return

    async def on_message(self, head, body):
        start = head.split("\r\n", 1)[0]
        if start.startswith("REGISTER"):
            self.registers.append(head)
            await self.answer_register(head)
            return
        await self.queue.put((head, body))

    def header(self, head, name):
        for line in head.split("\r\n")[1:]:
            k, _, v = line.partition(":")
            if k.strip().lower() == name.lower():
                return v.strip()
        return None

    async def answer_register(self, head):
        has_auth = self.header(head, "Authorization") is not None
        expires = self.header(head, "Expires")
        if self.register_mode == "forbidden":
            status = "403 Forbidden"
        elif self.register_mode == "always401" or not has_auth:
            status = "401 Unauthorized"
        else:
            status = "200 OK"
        extra = ""
        if status.startswith("401"):
            extra = 'WWW-Authenticate: Digest realm="asterisk", nonce="abc", algorithm=MD5, qop="auth"\r\n'
        if status.startswith("200"):
            extra = f"Expires: {expires}\r\n"
        self.send(
            f"SIP/2.0 {status}\r\nVia: {self.header(head, 'Via')}\r\n"
            f"CSeq: {self.header(head, 'CSeq')}\r\nCall-ID: {self.header(head, 'Call-ID')}\r\n"
            f"{extra}Content-Length: 0\r\n\r\n"
        )

    def send(self, text):
        assert self.writer is not None
        self.writer.write(text.encode())

    def invite(self, call_id):
        body = OFFER
        self.send(
            f"INVITE sip:100@1.2.3.4:5000;transport=TCP SIP/2.0\r\n"
            f"Via: SIP/2.0/TCP 83.0.0.1:5060;branch=z9hG4bK{call_id}\r\n"
            f'From: "94.1.1.1:20530" <sip:160261@83.0.0.1>;tag=remote{call_id}\r\n'
            f"To: <sip:100@83.0.0.1>\r\nCall-ID: {call_id}\r\nCSeq: 1 INVITE\r\n"
            f"Contact: <sip:160261@83.0.0.1:5060;transport=tcp>\r\n"
            f"Record-Route: <sip:83.0.0.1;lr;transport=tcp>\r\n"
            f"X-DEVICE-IP: 94.1.1.1:20530\r\nContent-Type: application/sdp\r\n"
            f"Content-Length: {len(body)}\r\n\r\n{body}"
        )

    def request(self, method, call_id, cseq=1):
        self.send(
            f"{method} sip:100@1.2.3.4:5000 SIP/2.0\r\n"
            f"Via: SIP/2.0/TCP 83.0.0.1:5060;branch=z9hG4bK{method}{call_id}\r\n"
            f"From: <sip:160261@83.0.0.1>;tag=remote{call_id}\r\n"
            f"To: <sip:100@83.0.0.1>\r\nCall-ID: {call_id}\r\nCSeq: {cseq} {method}\r\n"
            f"Content-Length: 0\r\n\r\n"
        )

    async def expect(self, predicate, timeout=3.0):
        while True:
            head, body = await asyncio.wait_for(self.queue.get(), timeout)
            if predicate(head):
                return head, body


async def start(fake):
    server = await asyncio.start_server(fake.handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


FAILURES: list[str] = []


def ok(label, cond):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        FAILURES.append(label)


async def main_flow():
    fake = FakeAsterisk()
    server, port = await start(fake)
    started: list[str] = []
    ended: list[str] = []
    client = sip.ModusSIPClient(
        "127.0.0.1", "100", "secret", port=port,
        on_incoming_call=started.append, on_call_ended=ended.append,
    )
    task = asyncio.create_task(client.async_run())
    for _ in range(50):
        if client.registered:
            break
        await asyncio.sleep(0.05)
    ok("registers after 401 digest challenge", client.registered and len(fake.registers) == 2)
    ok("digest uses qop=auth", "qop=auth" in (fake.header(fake.registers[1], "Authorization") or ""))

    await asyncio.sleep(0.8)
    ok("keepalive CRLF ping sent while idle", fake.raw_pings >= 1)

    fake.invite("call1")
    h100, _ = await fake.expect(lambda h: h.startswith("SIP/2.0 100"))
    await fake.expect(lambda h: h.startswith("SIP/2.0 180"))
    h200, sdp = await fake.expect(lambda h: h.startswith("SIP/2.0 200") and "INVITE" in h)
    ok("INVITE answered 100/180/200", True)
    ok("SDP answer on port 9 with offered codecs", "m=audio 9 RTP/AVP 8 101" in sdp and "a=inactive" in sdp and "telephone-event" in sdp)
    await asyncio.sleep(0.05)
    ok("incoming callback with X-DEVICE-IP", started == ["94.1.1.1:20530"])

    fake.request("CANCEL", "call1")
    hc, _ = await fake.expect(lambda h: "CANCEL" in h.split("\r\n", 1)[0] or "CSeq: 1 CANCEL" in h)
    ok("CANCEL acknowledged with 200", hc.startswith("SIP/2.0 200"))
    bye, _ = await fake.expect(lambda h: True)
    ok("answered call ended with BYE, not 487", bye.startswith("BYE sip:160261@83.0.0.1:5060;transport=tcp"))
    ok("BYE carries Route from Record-Route", "Route: <sip:83.0.0.1;lr;transport=tcp>" in bye)
    ok("BYE From has our to-tag, To is caller", ";tag=" in fake.header(bye, "From") and "remotecall1" in fake.header(bye, "To"))
    await asyncio.sleep(0.05)
    ok("call_ended fired after CANCEL", ended == ["94.1.1.1:20530"])

    fake.invite("call2")
    await fake.expect(lambda h: h.startswith("SIP/2.0 200") and "INVITE" in h)
    bye2, _ = await fake.expect(lambda h: h.startswith("BYE"), timeout=3)
    await asyncio.sleep(0.05)
    ok("max call duration ends call with BYE", "Call-ID: call2" in bye2 and len(ended) == 2)

    fake.request("BYE", "nope")
    h481, _ = await fake.expect(lambda h: h.startswith("SIP/2.0"))
    ok("BYE for unknown call gets 481", h481.startswith("SIP/2.0 481"))

    fake.send("\r\n")
    fake.request("OPTIONS", "opt")
    hopt, _ = await fake.expect(lambda h: h.startswith("SIP/2.0"))
    ok("CRLF pong before message is tolerated", hopt.startswith("SIP/2.0 200"))

    fake.invite("call3")
    await fake.expect(lambda h: h.startswith("SIP/2.0 200") and "INVITE" in h)
    before = len(fake.registers)
    await asyncio.wait_for(client.async_stop(), 3)
    await asyncio.wait_for(task, 3)
    unreg = fake.registers[before:]
    ok("stop sends REGISTER Expires: 0", any(fake.header(h, "Expires") == "0" for h in unreg))
    bye3, _ = await fake.expect(lambda h: h.startswith("BYE"))
    ok("stop ends active call with BYE", "Call-ID: call3" in bye3 and len(ended) == 3)
    server.close()


async def auth_flow(mode, label):
    fake = FakeAsterisk(mode)
    server, port = await start(fake)
    client = sip.ModusSIPClient("127.0.0.1", "100", "bad", port=port)
    try:
        await asyncio.wait_for(client.async_run(), 3)
        ok(label, False)
    except sip.SIPAuthenticationError:
        expected = 2 if mode == "always401" else 1
        ok(f"{label} ({len(fake.registers)} REGISTERs)", len(fake.registers) == expected)
    server.close()


async def reconnect_flow():
    # A long base delay proves the first reconnect does not wait for it.
    sip.SIP_RECONNECT_DELAY = 5.0
    fake = FakeAsterisk()
    server, port = await start(fake)
    states: list[tuple[str, str | None]] = []
    client = sip.ModusSIPClient(
        "127.0.0.1", "100", "secret", port=port,
        on_state_change=lambda state, error: states.append((state, error)),
    )
    task = asyncio.create_task(client.async_run())
    loop = asyncio.get_running_loop()
    for _ in range(50):
        if client.registered:
            break
        await asyncio.sleep(0.05)

    assert fake.writer is not None
    fake.writer.close()
    dropped_at = loop.time()
    for _ in range(40):
        await asyncio.sleep(0.05)
        if len(fake.registers) >= 4 and client.registered:
            break
    elapsed = loop.time() - dropped_at
    ok(
        f"first reconnect after a healthy session is immediate ({elapsed:.2f} s)",
        len(fake.registers) >= 4 and client.registered and elapsed < 1.0,
    )
    names = [state for state, _ in states]
    ok(
        f"state callback reports the reconnect cycle ({names})",
        names == ["connecting", "registered", "reconnecting", "connecting", "registered"],
    )
    ok(
        "reconnecting state carries the error",
        any(state == "reconnecting" and error for state, error in states),
    )
    await asyncio.wait_for(client.async_stop(), 3)
    await asyncio.wait_for(task, 3)
    server.close()


async def run_all() -> bool:
    FAILURES.clear()
    saved = {name: getattr(sip, name) for name in FAST_TIMINGS}
    for name, value in FAST_TIMINGS.items():
        setattr(sip, name, value)
    try:
        await main_flow()
        await auth_flow("always401", "wrong password stops after 2 attempts")
        await auth_flow("forbidden", "403 raises SIPAuthenticationError")
        await reconnect_flow()
    finally:
        for name, value in saved.items():
            setattr(sip, name, value)
    return not FAILURES


def test_sip_client() -> None:
    assert asyncio.run(run_all())


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(run_all()) else 1)
