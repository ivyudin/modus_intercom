"""ModusAPI against an in-process aiohttp server mimicking api.modus-omsk.ru."""
from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from aiohttp import web

from component_loader import load

api_module: Any = load("api")
ModusAPI = api_module.ModusAPI
ModusAuthError = api_module.ModusAuthError
ModusConnectionError = api_module.ModusConnectionError

DEVICES_PATH = "/api/members/controls/devices"
OPEN_PATH = "/api/members/controls/devices/domofon/open"
DEVICES: list[dict[str, Any]] = [
    {
        "type": "домофон",
        "name": "Подъезд 1",
        "description": "open-uuid-1",
        "device_id": "94.1.1.1:20530",
        "link": "rtsp://94.1.1.1:20530/stream0&user=u&password=p:q",
        "intercom_type": 2,
    },
    {
        "type": "регистратор",
        "name": "DVR",
        "description": "dvr",
        "device_id": "1.1.1.1:1",
        "link": "",
        "intercom_type": 0,
    },
    {
        "type": "домофон",
        "name": "",
        "description": "open-uuid-2",
        "device_id": "",
        "link": "rtsp://[2001:db8::1]:554/stream0&user=u&password=p",
    },
]


class FakeModus:
    def __init__(self) -> None:
        self.responses: dict[tuple[str, str], tuple[int, Any]] = {}
        self.requests: list[dict[str, Any]] = []

    async def handle(self, request: web.Request) -> web.Response:
        text = await request.text()
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "headers": dict(request.headers),
                "json": json.loads(text) if text else None,
            }
        )
        status, payload = self.responses[(request.method, request.path)]
        if isinstance(payload, str):
            return web.Response(status=status, text=payload)
        return web.json_response(payload, status=status)


Scenario = Callable[[Any, FakeModus], Awaitable[Any]]


def run(
    scenario: Scenario,
    responses: dict[tuple[str, str], tuple[int, Any]],
    *,
    session_id: str | None = "sess-1",
) -> Any:
    async def main() -> Any:
        fake = FakeModus()
        fake.responses = responses
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", fake.handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        client = ModusAPI(
            session_id=session_id,
            device_id="device-1",
            base_url=f"http://127.0.0.1:{port}",
        )
        try:
            return await scenario(client, fake)
        finally:
            await client.close()
            await runner.cleanup()

    return asyncio.run(main())


def test_get_doors_maps_fields_and_skips_dvr() -> None:
    async def scenario(client: Any, fake: FakeModus) -> Any:
        return await client.get_doors()

    doors = run(scenario, {("GET", DEVICES_PATH): (200, {"code": 0, "data": DEVICES})})
    assert doors == [
        {
            "open_id": "open-uuid-1",
            "name": "Подъезд 1",
            "rtsp": DEVICES[0]["link"],
            "raw_device_id": "94.1.1.1:20530",
            "device_ip": "94.1.1.1:20530",
        },
        {
            "open_id": "open-uuid-2",
            "name": "Дверь",
            "rtsp": DEVICES[2]["link"],
            "raw_device_id": "",
            "device_ip": "[2001:db8::1]:554",
        },
    ]


def test_requests_carry_modus_headers_and_session_cookie() -> None:
    async def scenario(client: Any, fake: FakeModus) -> Any:
        await client.get_devices()
        return fake.requests[0]["headers"]

    headers = run(scenario, {("GET", DEVICES_PATH): (200, {"code": 0, "data": []})})
    assert headers["Cookie"] == "session_id=sess-1"
    assert headers["X-Api-Version"] == "2"
    assert headers["X-DeviceId"] == "device-1"
    assert headers["User-Agent"].startswith("Dalvik/")


def test_http_401_invalidates_session_and_requests_reauth() -> None:
    reauth_calls: list[int] = []

    async def scenario(client: Any, fake: FakeModus) -> Any:
        client.set_auth_failure_callback(lambda: reauth_calls.append(1))
        with pytest.raises(ModusAuthError):
            await client.get_devices()
        assert not client.session_valid
        with pytest.raises(ModusAuthError):
            await client.get_devices()
        return len(fake.requests)

    assert run(scenario, {("GET", DEVICES_PATH): (401, "")}) == 1
    assert reauth_calls


def test_envelope_auth_error_is_auth_failure() -> None:
    async def scenario(client: Any, fake: FakeModus) -> Any:
        with pytest.raises(ModusAuthError):
            await client.get_devices()
        return client.session_valid

    body = {"code": 403, "message": "Сессия не найдена"}
    assert run(scenario, {("GET", DEVICES_PATH): (200, body)}) is False


@pytest.mark.parametrize(
    "status, payload",
    [
        (500, "Internal Server Error"),
        (502, "Bad Gateway"),
        (200, "<html>not json</html>"),
        (200, {"code": 0, "data": {"unexpected": "object"}}),
    ],
)
def test_server_failures_are_connection_errors_not_auth(
    status: int, payload: Any
) -> None:
    reauth_calls: list[int] = []

    async def scenario(client: Any, fake: FakeModus) -> Any:
        client.set_auth_failure_callback(lambda: reauth_calls.append(1))
        with pytest.raises(ModusConnectionError):
            await client.get_doors()
        return client.session_valid

    assert run(scenario, {("GET", DEVICES_PATH): (status, payload)}) is True
    assert reauth_calls == []


def test_network_failure_is_connection_error() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]

    async def main() -> None:
        client = ModusAPI(session_id="s", base_url=f"http://127.0.0.1:{closed_port}")
        try:
            with pytest.raises(ModusConnectionError):
                await client.get_devices()
            assert client.session_valid
        finally:
            await client.close()

    asyncio.run(main())


def test_missing_session_fails_without_http_request() -> None:
    async def scenario(client: Any, fake: FakeModus) -> Any:
        with pytest.raises(ModusAuthError):
            await client.open_door("open-uuid-1")
        return fake.requests

    assert run(scenario, {}, session_id=None) == []


@pytest.mark.parametrize(
    "payload, expected",
    [
        ({"code": 0, "message": "ok"}, True),
        ({"message": "ok"}, True),
        ({"code": 5, "message": "Устройство недоступно"}, False),
    ],
)
def test_open_door_checks_envelope_code(payload: dict[str, Any], expected: bool) -> None:
    async def scenario(client: Any, fake: FakeModus) -> Any:
        result = await client.open_door("open-uuid-1")
        assert fake.requests[0]["json"] == {"device_id": "open-uuid-1"}
        return result

    assert run(scenario, {("POST", OPEN_PATH): (200, payload)}) is expected


def test_login_takes_session_from_body() -> None:
    async def scenario(client: Any, fake: FakeModus) -> Any:
        token = await client.request_login("+79990000000")
        ok = await client.login("1234", token)
        return token, ok, client.session_id, client.client_id, fake.requests

    token, ok, session_id, client_id, requests = run(
        scenario,
        {
            ("POST", "/api/members/request_login"): (
                200,
                {"code": 0, "data": {"request_code_token": "tok", "timeout": 60}},
            ),
            ("POST", "/api/members/login"): (
                200,
                {"code": 0, "data": {"session_id": "new-session", "id": 42}},
            ),
        },
        session_id=None,
    )
    assert (token, ok, session_id, client_id) == ("tok", True, "new-session", 42)
    assert requests[0]["json"] == {
        "phone": "+79990000000",
        "new_push_token": "",
        "type": "flash_call",
    }
    assert requests[1]["json"] == {"code": "1234", "request_code_token": "tok"}
    assert "Cookie" not in requests[0]["headers"]


def test_login_without_session_id_fails() -> None:
    async def scenario(client: Any, fake: FakeModus) -> Any:
        return await client.login("1234", "tok"), client.session_valid

    result = run(
        scenario,
        {("POST", "/api/members/login"): (200, {"code": 1, "data": {}})},
        session_id=None,
    )
    assert result == (False, False)


def test_request_login_returns_none_on_server_error() -> None:
    async def scenario(client: Any, fake: FakeModus) -> Any:
        return await client.request_login("+79990000000")

    assert run(scenario, {("POST", "/api/members/request_login"): (500, "")}) is None


@pytest.mark.parametrize(
    "body, expected",
    [
        ({"code": 0, "message": "session"}, False),
        ({"code": 401}, True),
        ({"code": 403}, True),
        ({"code": 9, "message": "Сессия истекла"}, True),
        ({"code": 9, "message": "Invalid token"}, True),
        ({"code": 9, "message": "Устройство не найдено"}, False),
        ({"code": True, "message": "session"}, False),
        ({"code": "401"}, False),
        ([], False),
        (None, False),
    ],
)
def test_is_auth_error(body: Any, expected: bool) -> None:
    assert ModusAPI._is_auth_error(body) is expected


@pytest.mark.parametrize(
    "raw_device_id, rtsp, expected",
    [
        (" 94.1.1.1:20530 ", "", "94.1.1.1:20530"),
        (None, "rtsp://94.1.1.1:20530/stream0&user=u&password=p:q", "94.1.1.1:20530"),
        ("", "rtsp://cam.example/stream0", "cam.example"),
        (None, "rtsp://[2001:db8::1]:554/s", "[2001:db8::1]:554"),
        (None, "", None),
        (None, None, None),
    ],
)
def test_device_ip(raw_device_id: Any, rtsp: Any, expected: str | None) -> None:
    assert api_module._device_ip(raw_device_id, rtsp) == expected
