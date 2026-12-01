"""Live probe: Codex's device-code sign-in, and which inference endpoint accepts its token.

Why this exists. A VPS has no browser, and OpenAI's Sign in with ChatGPT (SIWC) flow is
loopback-only. Codex has a device-code flow (``codex login --device-auth``); this script runs
that same protocol, as written in Codex's open source (``codex-rs/login/src/device_code_auth.rs``
and ``server.rs``), and then answers the one question the source cannot: **where does the
resulting token work?** Codex sends it to ``chatgpt.com/backend-api/codex``; agenthicc's
``chatgpt`` provider sends SIWC tokens to ``api.openai.com/v1``. This script tries both with
one tiny request each and reports what OpenAI said.

The owner ran it on 2026-12-01 (PRD-268 section 17): the token works only on the codex route,
which agenthicc now uses for device-code accounts. Re-run it to check that the route still
works, and to verify the one thing that run could not: the codex model list, which needs a
``client_version`` query parameter (``agenthicc.providers.chatgpt.models.CODEX_CLIENT_VERSION``,
a value nobody has verified). The route constants come from ``providers.chatgpt.policy`` and
``providers.chatgpt.models``, so this script tests what the product sends.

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
   ``https://api.openai.com/v1`` (the SIWC route) and ``https://chatgpt.com/backend-api/codex``
   (the route Codex uses, with the ``chatgpt-account-id`` header from the ID token's
   ``https://api.openai.com/auth`` claim and the ``client_version`` query on its model list).

Steps 1 to 3 are agenthicc's own device-code sign-in
(``agenthicc.providers.chatgpt.device``, used by ``agenthicc provider login chatgpt
--device-code``); this script imports them rather than carrying a copy, and adds only step 4.

The refresh grant is deliberately **not** exercised: refresh tokens rotate, this script does
not persist them, and spending one would only cost you a sign-in.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.parse import urlencode

import httpx

from agenthicc.providers.chatgpt import oauth, policy
from agenthicc.providers.chatgpt.device import complete_device_login, request_device_code
from agenthicc.providers.chatgpt.errors import ChatGPTAuthError

__all__ = [
    "CODEX_CLIENT_ID",
    "ProbeResult",
    "build_report",
    "probe_routes",
    "redact",
]

CODEX_CLIENT_ID: Final = oauth.CODEX_CLIENT_ID
_REQUEST_TIMEOUT_S: Final = 60.0

_JWT = re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}")
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]{12,}")


def redact(value: str, *secrets: str) -> str:
    """*value* with every JWT, bearer credential and each literal secret removed."""
    cleaned = _BEARER.sub("Bearer [redacted]", _JWT.sub("[redacted-jwt]", value))
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned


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
    client: httpx.AsyncClient, url: str, headers: Mapping[str, str], params: Mapping[str, str]
) -> tuple[ProbeResult, list[str]]:
    response = await client.get(url, headers=headers, params=params)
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
    step = f"GET {url}" + (f"?{urlencode(params)}" if params else "")
    return ProbeResult(step, response.status_code, code, param, detail), slugs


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
    account = oauth.account_id_of(tokens["id_token"])
    # The two routes exactly as the product builds them (policy.route_for): the SIWC route
    # with the bearer alone, the codex route with Codex's headers and models query.
    public = policy.route_for("")
    codex = policy.route_for(oauth.CODEX_CLIENT_ID)
    codex_headers = {
        **bearer,
        "chatgpt-account-id": account,
        "originator": policy.CODEX_ORIGINATOR,
    }
    routes = ((public, bearer), (codex, codex_headers))
    chosen = model
    for route, headers in routes:
        listing, slugs = await _first_models(client, route.models_url, headers, route.models_query)
        results.append(listing)
        if not chosen and slugs:
            chosen = slugs[0]
    if not chosen:
        raise ChatGPTAuthError("No model was listed; pass --model <slug>.")
    for route, headers in routes:
        results.append(await _stream_once(client, f"{route.base_url}/responses", headers, chosen))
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
    public = [item for item in results if item.step.endswith(f"{policy.API_BASE_URL}/responses")]
    codex = [item for item in results if item.step.endswith(f"{policy.CODEX_BASE_URL}/responses")]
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
    endpoints = oauth.default_endpoints()
    try:
        device = await request_device_code(http, endpoints)
        print(f"\n1. On any device with a browser, open:  {device.verification_url}")
        print(
            f"2. Enter this one-time code:            {device.user_code}   (expires in 15 minutes)"
        )
        print(
            "   Continue only if you started this sign-in. If anyone else gave you the code, stop.\n"
        )
        sys.stdout.flush()
        issued = await complete_device_login(http, device, endpoints)
        tokens = {
            "access_token": issued.access_token,
            "refresh_token": issued.refresh_token,
            "id_token": issued.id_token,
        }
        print("Signed in. Testing the two inference routes with one small request each...\n")
        results, model = await probe_routes(http, tokens, arguments.model)
    except ChatGPTAuthError as exc:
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
