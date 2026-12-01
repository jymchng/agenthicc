"""The Codex device-code probe script, against scripted answers (no network, no account).

Steps 1 to 3 (the device-code protocol) live in ``agenthicc.providers.chatgpt.device`` and are
tested in ``test_chatgpt_device.py``; this file covers what the script adds: the two-route probe,
the redacted report and the run.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import httpx
import pytest

from agenthicc.providers.chatgpt import models, policy

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "chatgpt_device_probe.py"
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
ACCESS = _jwt({"exp": 4_102_444_800, "jti": "access-token-value-0123456789"})


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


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
    # The model lists: the public one has no query; the codex one needs client_version, and the
    # constants are the product's (policy and models), not a copy.
    lists = [r for r in requests if r.method == "GET"]
    assert [str(r.url.copy_with(query=None)) for r in lists] == [
        "https://api.openai.com/v1/models",
        "https://chatgpt.com/backend-api/codex/models",
    ]
    assert lists[0].url.query == b""
    assert lists[1].url.params["client_version"] == models.CODEX_CLIENT_VERSION
    assert "chatgpt-account-id" in lists[1].headers and "chatgpt-account-id" not in lists[0].headers
    assert [r.url.copy_with(query=None) for r in posts] == [
        httpx.URL(f"{policy.API_BASE_URL}/responses"),
        httpx.URL(f"{policy.CODEX_BASE_URL}/responses"),
    ]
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
