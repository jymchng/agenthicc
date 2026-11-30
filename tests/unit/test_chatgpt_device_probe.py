"""The Codex device-code probe script, against scripted answers (no network, no account)."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from urllib.parse import parse_qs

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "chatgpt_device_probe.py"
ACCESS = "access-token-value-0123456789"
REFRESH = "refresh-token-value-0123456789"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("chatgpt_device_probe", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["chatgpt_device_probe"] = module
    spec.loader.exec_module(module)
    return module


probe = _load()


def _jwt(payload: dict[str, object]) -> str:
    def part(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(payload)}.signature-bytes"


ID_TOKEN = _jwt({"https://api.openai.com/auth": {"chatgpt_account_id": "acct-123"}})


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _no_sleep(_: float) -> None:
    return None


async def test_device_code_request_matches_codex_and_accepts_a_string_interval() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"device_auth_id": "dev-1", "usercode": "ABCD-EFGH", "interval": "7"}
        )

    async with _client(handler) as client:
        device = await probe.request_device_code(client)
    assert str(seen[0].url) == "https://auth.openai.com/api/accounts/deviceauth/usercode"
    assert json.loads(seen[0].content) == {"client_id": probe.CODEX_CLIENT_ID}
    assert device.user_code == "ABCD-EFGH"
    assert device.interval_s == 7.0
    assert device.verification_url == "https://auth.openai.com/codex/device"
    assert "dev-1" not in repr(device)


async def test_a_404_on_the_usercode_endpoint_says_device_login_is_not_enabled() -> None:
    async with _client(lambda _: httpx.Response(404)) as client:
        with pytest.raises(probe.DeviceLoginError, match="not enabled"):
            await probe.request_device_code(client)


async def test_polling_waits_on_403_and_404_then_exchanges_the_code() -> None:
    polls = 0
    exchange: dict[str, list[str]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal polls
        path = request.url.path
        if path.endswith("/deviceauth/token"):
            polls += 1
            assert json.loads(request.content) == {"device_auth_id": "dev-1", "user_code": "CODE"}
            if polls == 1:
                return httpx.Response(403)
            if polls == 2:
                return httpx.Response(404)
            return httpx.Response(
                200,
                json={
                    "authorization_code": "auth-code",
                    "code_challenge": "c",
                    "code_verifier": "ver",
                },
            )
        assert path == "/oauth/token"
        exchange.update(parse_qs(request.content.decode()))
        return httpx.Response(
            200, json={"access_token": ACCESS, "refresh_token": REFRESH, "id_token": ID_TOKEN}
        )

    device = probe.DeviceCode("dev-1", "CODE", 5.0, "https://auth.openai.com/codex/device")
    async with _client(handler) as client:
        tokens = await probe.complete_device_login(client, device, sleep=_no_sleep)
    assert polls == 3
    assert tokens == {"access_token": ACCESS, "refresh_token": REFRESH, "id_token": ID_TOKEN}
    assert exchange == {
        "grant_type": ["authorization_code"],
        "code": ["auth-code"],
        "redirect_uri": ["https://auth.openai.com/deviceauth/callback"],
        "client_id": [probe.CODEX_CLIENT_ID],
        "code_verifier": ["ver"],
    }


async def test_polling_gives_up_after_the_deadline() -> None:
    now = [0.0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    device = probe.DeviceCode("dev-1", "CODE", 60.0, "https://auth.openai.com/codex/device")
    async with _client(lambda _: httpx.Response(403)) as client:
        with pytest.raises(probe.DeviceLoginError, match="expired"):
            await probe.complete_device_login(
                client, device, sleep=sleep, clock=lambda: now[0], max_wait_s=120.0
            )
    assert now[0] == 120.0


async def test_a_polling_error_other_than_pending_ends_the_sign_in() -> None:
    device = probe.DeviceCode("dev-1", "CODE", 5.0, "https://auth.openai.com/codex/device")
    async with _client(lambda _: httpx.Response(500)) as client:
        with pytest.raises(probe.DeviceLoginError, match="HTTP 500"):
            await probe.complete_device_login(client, device, sleep=_no_sleep)


def test_the_account_id_comes_from_the_id_token_claim() -> None:
    assert probe.account_id_of(ID_TOKEN) == "acct-123"
    assert probe.account_id_of("not-a-jwt") == ""
    assert probe.account_id_of(_jwt({"sub": "x"})) == ""


async def test_both_routes_are_tried_and_the_codex_one_carries_the_account_header() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        host = request.url.host
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"slug": "m-1", "visibility": "list"},
                        {"slug": "h", "visibility": "hide"},
                    ]
                },
            )
        if host == "api.openai.com":
            return httpx.Response(
                401, json={"error": {"code": "missing_scope", "message": "no", "param": ""}}
            )
        return httpx.Response(
            200,
            content=b"event: response.created\n\nevent: response.completed\n\n",
            headers={"content-type": "text/event-stream"},
        )

    tokens = {"access_token": ACCESS, "refresh_token": REFRESH, "id_token": ID_TOKEN}
    async with _client(handler) as client:
        results, model = await probe.probe_routes(client, tokens, "")
    assert model == "m-1"
    posts = [r for r in requests if r.method == "POST"]
    assert [r.url.host for r in posts] == ["api.openai.com", "chatgpt.com"]
    assert "chatgpt-account-id" not in posts[0].headers
    assert posts[1].headers["chatgpt-account-id"] == "acct-123"
    assert all(r.headers["authorization"] == f"Bearer {ACCESS}" for r in requests)
    body = json.loads(posts[1].content)
    assert body["store"] is False and body["stream"] is True and body["instructions"]
    report = probe.build_report(results, model=model, secrets=tuple(tokens.values()))
    assert "api.openai.com/v1: REJECTED it (HTTP 401 missing_scope)" in report
    assert "chatgpt.com/backend-api/codex: ACCEPTED" in report


def test_the_report_never_contains_a_token_or_the_account_id() -> None:
    result = probe.ProbeResult(
        "POST https://chatgpt.com/backend-api/codex/responses",
        400,
        "bad",
        "",
        f"echoed Bearer {ACCESS} and {ID_TOKEN} and {REFRESH}",
    )
    report = probe.build_report([result], model="m", secrets=(ACCESS, REFRESH, ID_TOKEN))
    for secret in (ACCESS, REFRESH, ID_TOKEN, "acct-123"):
        assert secret not in report


async def test_run_prints_the_code_and_returns_zero(capsys: pytest.CaptureFixture[str]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/deviceauth/usercode"):
            return httpx.Response(
                200, json={"device_auth_id": "d", "user_code": "WXYZ-1234", "interval": 1}
            )
        if path.endswith("/deviceauth/token"):
            return httpx.Response(
                200, json={"authorization_code": "a", "code_challenge": "c", "code_verifier": "v"}
            )
        if path == "/oauth/token":
            return httpx.Response(
                200, json={"access_token": ACCESS, "refresh_token": REFRESH, "id_token": ID_TOKEN}
            )
        if request.method == "GET":
            return httpx.Response(200, json={"models": [{"slug": "m", "visibility": "list"}]})
        return httpx.Response(
            200,
            content=b"event: response.completed\n\n",
            headers={"content-type": "text/event-stream"},
        )

    async with _client(handler) as client:
        code = await probe.run(probe.build_parser().parse_args([]), client=client)
    captured = capsys.readouterr().out
    assert code == 0
    assert "WXYZ-1234" in captured and "https://auth.openai.com/codex/device" in captured
    for secret in (ACCESS, REFRESH, ID_TOKEN):
        assert secret not in captured
