"""Live probe: Codex's device-code sign-in, and which inference endpoint accepts its token.

Why this exists. A VPS has no browser, and OpenAI's Sign in with ChatGPT (SIWC) flow is
loopback-only. Codex has a device-code flow (``codex login --device-auth``); this script runs
that same protocol, as written in Codex's open source (``codex-rs/login/src/device_code_auth.rs``
and ``server.rs``), and then answers the one question the source cannot: **where does the
resulting token work?** Codex sends it to ``chatgpt.com/backend-api/codex``; agenthicc's
``chatgpt`` provider sends SIWC tokens to ``api.openai.com/v1``. This script tries both with
one tiny request each and reports what OpenAI said.

This is a policy decision by the repository owner (PRD-268 D-1 chose official SIWC and ruled
out Codex's client id and ``backend-api``; the owner overrode it for the device flow). It uses
Codex's public client id, so OpenAI sees an unofficial client using Codex's registration.
Run it only with your own account, on your own machine, and not in CI.

How to run (one eligible ChatGPT account; about three small requests of plan allowance)::

    uv run python scripts/chatgpt_device_probe.py --model <slug>

``--model`` defaults to the first model with ``visibility == "list"`` that the account's
model list returns. The script prints a one-time code and the page to open on *any* device
with a browser (your phone or laptop); it then waits up to 15 minutes. Nothing is written to
disk unless you pass ``--out``, and tokens are never printed: the report is redacted of
bearer tokens, JWTs and the account id. Read it before you share it.

Steps (each is reported with its HTTP status and OpenAI's own error code, if any):

1. ``POST {issuer}/api/accounts/deviceauth/usercode`` with ``{"client_id": ...}``.
2. Poll ``POST {issuer}/api/accounts/deviceauth/token`` with the device id and user code;
   403 and 404 mean "not approved yet".
3. ``POST {issuer}/oauth/token`` (form): ``authorization_code`` grant with
   ``redirect_uri={issuer}/deviceauth/callback`` and the PKCE verifier OpenAI returned.
4. List models and send one streaming ``/responses`` request to each of:
   ``https://api.openai.com/v1`` (the SIWC route agenthicc uses today) and
   ``https://chatgpt.com/backend-api/codex`` (the route Codex uses, with the
   ``chatgpt-account-id`` header from the ID token's ``https://api.openai.com/auth`` claim).

The refresh grant is deliberately **not** exercised: refresh tokens rotate, this script does
not persist them, and spending one would only cost you a sign-in.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import httpx

__all__ = [
    "CODEX_CLIENT_ID",
    "DeviceCode",
    "ProbeResult",
    "account_id_of",
    "build_report",
    "complete_device_login",
    "request_device_code",
    "redact",
]

ISSUER: Final = "https://auth.openai.com"
#: Codex's public OAuth client id (``codex-rs/login/src/auth/manager.rs``, ``CLIENT_ID``).
CODEX_CLIENT_ID: Final = "app_EMoamEEZ73f0CkXaXp7hrann"
PUBLIC_API_BASE: Final = "https://api.openai.com/v1"
CODEX_BASE: Final = "https://chatgpt.com/backend-api/codex"
#: How long Codex waits for the approval (``poll_for_token``: ``15 * 60`` seconds).
MAX_WAIT_S: Final = 15 * 60.0
_REQUEST_TIMEOUT_S: Final = 60.0
_AUTH_CLAIM: Final = "https://api.openai.com/auth"

_JWT = re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}")
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]{12,}")

Sleeper = Callable[[float], Awaitable[None]]
Clock = Callable[[], float]


def redact(value: str, *secrets: str) -> str:
    """*value* with every JWT, bearer credential and each literal secret removed."""
    cleaned = _BEARER.sub("Bearer [redacted]", _JWT.sub("[redacted-jwt]", value))
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned


@dataclass(frozen=True, slots=True)
class DeviceCode:
    """What OpenAI returns for a new device sign-in (Codex's ``UserCodeResp``)."""

    device_auth_id: str = field(repr=False)
    user_code: str
    interval_s: float
    verification_url: str


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """One recorded request: what was asked, what status and error code came back."""

    step: str
    status: int
    code: str = ""
    param: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class DeviceLoginError(RuntimeError):
    """The device sign-in could not be completed; the message is one bounded line."""


def _parse_interval(value: object) -> float:
    """Codex deserializes ``interval`` from a *string*; accept a number too."""
    if isinstance(value, bool):
        return 5.0
    if isinstance(value, (int, float)):
        return max(float(value), 1.0)
    if isinstance(value, str):
        try:
            return max(float(value.strip()), 1.0)
        except ValueError:
            return 5.0
    return 5.0


def _error_fields(body: object) -> tuple[str, str, str]:
    """``(code, param, message)`` from either error shape OpenAI uses.

    One is ``{"error": {"code", "param", "message"}}``; the other (seen on the SIWC route)
    is ``{"detail": "..."}``.
    """
    if isinstance(body, Mapping):
        error = body.get("error")
        if isinstance(error, Mapping):
            return (
                str(error.get("code") or error.get("type") or ""),
                str(error.get("param") or ""),
                str(error.get("message") or ""),
            )
        if isinstance(error, str):
            return error, "", str(body.get("error_description") or "")
        if "detail" in body:
            return "", "", str(body["detail"])
    return "", "", ""


def _json_or_empty(response: httpx.Response) -> object:
    try:
        return response.json()
    except ValueError:
        return {}


async def request_device_code(
    client: httpx.AsyncClient, *, issuer: str = ISSUER, client_id: str = CODEX_CLIENT_ID
) -> DeviceCode:
    """Step 1: ask for a user code (Codex's ``request_user_code``)."""
    base = issuer.rstrip("/")
    response = await client.post(
        f"{base}/api/accounts/deviceauth/usercode", json={"client_id": client_id}
    )
    if response.status_code == 404:
        raise DeviceLoginError("Device-code sign-in is not enabled for this client (HTTP 404).")
    if not response.is_success:
        code, _, message = _error_fields(_json_or_empty(response))
        raise DeviceLoginError(
            redact(
                f"The device-code request failed (HTTP {response.status_code} {code} {message})."
            )
        )
    body = _json_or_empty(response)
    if not isinstance(body, Mapping):
        raise DeviceLoginError("The device-code response was not a JSON object.")
    device_auth_id = body.get("device_auth_id")
    user_code = body.get("user_code") or body.get("usercode")
    if not isinstance(device_auth_id, str) or not isinstance(user_code, str):
        raise DeviceLoginError("The device-code response had no device id or user code.")
    return DeviceCode(
        device_auth_id=device_auth_id,
        user_code=user_code,
        interval_s=_parse_interval(body.get("interval")),
        verification_url=f"{base}/codex/device",
    )


async def complete_device_login(
    client: httpx.AsyncClient,
    device: DeviceCode,
    *,
    issuer: str = ISSUER,
    client_id: str = CODEX_CLIENT_ID,
    sleep: Sleeper = asyncio.sleep,
    clock: Clock = time.monotonic,
    max_wait_s: float = MAX_WAIT_S,
) -> dict[str, str]:
    """Steps 2 and 3: wait for the approval, then exchange the code for tokens.

    Returns ``{"access_token", "refresh_token", "id_token"}``. Polling treats 403 and 404 as
    "not approved yet" (Codex's ``poll_for_token``); any other failure ends the sign-in.
    """
    base = issuer.rstrip("/")
    started = clock()
    while True:
        response = await client.post(
            f"{base}/api/accounts/deviceauth/token",
            json={"device_auth_id": device.device_auth_id, "user_code": device.user_code},
        )
        if response.is_success:
            polled = _json_or_empty(response)
            break
        if response.status_code not in (403, 404):
            raise DeviceLoginError(f"Device-code approval failed (HTTP {response.status_code}).")
        remaining = max_wait_s - (clock() - started)
        if remaining <= 0:
            raise DeviceLoginError("The device code expired before it was approved.")
        await sleep(min(device.interval_s, remaining))
    if not isinstance(polled, Mapping):
        raise DeviceLoginError("The approval response was not a JSON object.")
    try:
        authorization_code = str(polled["authorization_code"])
        code_verifier = str(polled["code_verifier"])
    except KeyError as exc:
        raise DeviceLoginError("The approval response lacked the authorization code.") from exc
    exchanged = await client.post(
        f"{base}/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": authorization_code,
            "redirect_uri": f"{base}/deviceauth/callback",
            "client_id": client_id,
            "code_verifier": code_verifier,
        },
    )
    body = _json_or_empty(exchanged)
    if not exchanged.is_success or not isinstance(body, Mapping):
        code, _, message = _error_fields(body)
        raise DeviceLoginError(
            redact(f"The code exchange failed (HTTP {exchanged.status_code} {code} {message}).")
        )
    tokens = {name: body.get(name) for name in ("access_token", "refresh_token", "id_token")}
    if not all(isinstance(value, str) and value for value in tokens.values()):
        raise DeviceLoginError("The token response lacked an access, refresh or ID token.")
    return {name: str(value) for name, value in tokens.items()}


def _jwt_claims(token: str) -> dict[str, object]:
    """The payload of *token*, **unverified**. Only used to read a routing header here."""
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    padded = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        decoded = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, json.JSONDecodeError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def account_id_of(id_token: str) -> str:
    """``chatgpt_account_id`` from the ID token's ``https://api.openai.com/auth`` claim."""
    claim = _jwt_claims(id_token).get(_AUTH_CLAIM)
    if isinstance(claim, Mapping):
        value = claim.get("chatgpt_account_id")
        if isinstance(value, str):
            return value
    return ""


def _probe_body(model: str) -> dict[str, object]:
    """The smallest request both routes should accept: streaming, ``store`` false."""
    return {
        "model": model,
        "instructions": "You are a connectivity check. Answer in one word.",
        "input": [
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Reply with the single word: ok"}],
            }
        ],
        "store": False,
        "stream": True,
    }


async def _first_models(
    client: httpx.AsyncClient, url: str, headers: Mapping[str, str]
) -> tuple[ProbeResult, list[str]]:
    response = await client.get(url, headers=headers)
    body = _json_or_empty(response)
    slugs: list[str] = []
    if isinstance(body, Mapping):
        models = body.get("models")
        if isinstance(models, list):
            for item in models:
                if isinstance(item, Mapping) and item.get("visibility") == "list":
                    slug = item.get("slug")
                    if isinstance(slug, str):
                        slugs.append(slug)
    code, param, message = _error_fields(body)
    detail = f"{len(slugs)} listed model(s)" if response.is_success else message
    return ProbeResult(f"GET {url}", response.status_code, code, param, detail), slugs


async def _stream_once(
    client: httpx.AsyncClient, url: str, headers: Mapping[str, str], model: str
) -> ProbeResult:
    """One streaming ``/responses`` request; reads until the first terminal event."""
    step = f"POST {url}"
    async with client.stream("POST", url, headers=headers, json=_probe_body(model)) as response:
        if not response.is_success:
            raw = (await response.aread()).decode("utf-8", "replace")
            try:
                body: object = json.loads(raw)
            except ValueError:
                body = {}
            code, param, message = _error_fields(body)
            return ProbeResult(step, response.status_code, code, param, message or raw[:300])
        events: list[str] = []
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                events.append(line.partition(":")[2].strip())
                if events[-1] in (
                    "response.completed",
                    "response.failed",
                    "response.incomplete",
                    "error",
                ):
                    break
        terminal = events[-1] if events else "no events"
        return ProbeResult(step, response.status_code, detail=f"stream ended with {terminal}")


async def probe_routes(
    client: httpx.AsyncClient, tokens: Mapping[str, str], model: str
) -> tuple[list[ProbeResult], str]:
    """Step 4: list models and send one request to each inference route.

    Returns the results and the model used (the first listed one when *model* is empty).
    """
    results: list[ProbeResult] = []
    bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
    account = account_id_of(tokens["id_token"])
    codex_headers = {**bearer, "chatgpt-account-id": account, "originator": "agenthicc"}
    chosen = model
    for base, headers in ((PUBLIC_API_BASE, bearer), (CODEX_BASE, codex_headers)):
        listing, slugs = await _first_models(client, f"{base}/models", headers)
        results.append(listing)
        if not chosen and slugs:
            chosen = slugs[0]
    if not chosen:
        raise DeviceLoginError("No model was listed; pass --model <slug>.")
    for base, headers in ((PUBLIC_API_BASE, bearer), (CODEX_BASE, codex_headers)):
        results.append(await _stream_once(client, f"{base}/responses", headers, chosen))
    if not account:
        results.append(ProbeResult("ID token", 0, detail="no chatgpt_account_id claim was found"))
    return results, chosen


def build_report(results: list[ProbeResult], *, model: str, secrets: tuple[str, ...] = ()) -> str:
    """The markdown the owner pastes into the PRD record. Redacted of every secret."""
    lines = [
        "### Device-code probe results",
        "",
        f"- Model probed: {model or '(none)'}",
        f"- Client id: Codex's public client id (`{CODEX_CLIENT_ID}`)",
        "",
        "| Step | HTTP | Error code | Error param | Detail |",
        "|---|---|---|---|---|",
    ]
    for item in results:
        status = str(item.status) if item.status else "-"
        lines.append(f"| {item.step} | {status} | {item.code} | {item.param} | {item.detail} |")
    public = [item for item in results if item.step.endswith(f"{PUBLIC_API_BASE}/responses")]
    codex = [item for item in results if item.step.endswith(f"{CODEX_BASE}/responses")]
    lines += ["", "Verdict:"]
    for name, found in (("api.openai.com/v1", public), ("chatgpt.com/backend-api/codex", codex)):
        if not found:
            lines.append(f"- {name}: not tested")
        elif found[0].ok:
            lines.append(f"- {name}: ACCEPTED the device-code token ({found[0].detail}).")
        else:
            lines.append(f"- {name}: REJECTED it (HTTP {found[0].status} {found[0].code}).")
    return redact("\n".join(lines), *secrets)


def _write_results(path: Path, results: list[ProbeResult]) -> None:
    """The redacted results as JSON (a blocking write, so ``run`` calls it in a thread)."""
    rows = [
        {
            "step": item.step,
            "status": item.status,
            "code": item.code,
            "param": item.param,
            "detail": redact(item.detail),
        }
        for item in results
    ]
    path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


async def run(arguments: argparse.Namespace, *, client: httpx.AsyncClient | None = None) -> int:
    owned = client is None
    http = client or httpx.AsyncClient(timeout=_REQUEST_TIMEOUT_S, follow_redirects=False)
    tokens: dict[str, str] = {}
    try:
        device = await request_device_code(http)
        print(f"\n1. On any device with a browser, open:  {device.verification_url}")
        print(
            f"2. Enter this one-time code:            {device.user_code}   (expires in 15 minutes)"
        )
        print(
            "   Continue only if you started this sign-in. If anyone else gave you the code, stop.\n"
        )
        sys.stdout.flush()
        tokens = await complete_device_login(http, device)
        print("Signed in. Testing the two inference routes with one small request each...\n")
        results, model = await probe_routes(http, tokens, arguments.model)
    except DeviceLoginError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if owned:
            await http.aclose()
    report = build_report(results, model=model, secrets=tuple(tokens.values()))
    print(report)
    if arguments.out:
        await asyncio.to_thread(_write_results, Path(arguments.out), results)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--model", default="", help="model slug (default: the first listed model)")
    parser.add_argument("--out", default="", help="also write the redacted results as JSON here")
    return parser


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(build_parser().parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
