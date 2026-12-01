"""A signed-in ChatGPT plan account against the fake server, for the PRD-268 provider tests.

``signed_in`` logs a fake loopback account in (the real login code against :class:`FakeSIWC`),
points ``HOME`` at a temporary directory, and re-points the places that name OpenAI's
production hosts (the API base, the codex base, both models endpoints and the token issuer) at
the fake. A test then builds the same ``LLMConfig`` the session builds and talks to the fake
``/v1/responses``. ``device_signed_in`` is the same for a device-code account, whose requests go
to the fake's codex route (``/backend-api/codex``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import pytest_asyncio

from agenthicc.providers.chatgpt import models, oauth, policy
from agenthicc.providers.chatgpt.device import ChatGPTDeviceLogin
from agenthicc.providers.chatgpt.store import ChatGPTStore
from tests.chatgpt_fake_server import FakeSIWC
from tests.integration.test_chatgpt_login_flow import Browser, make_login


@dataclass(frozen=True)
class SignedIn:
    server: FakeSIWC
    store: ChatGPTStore
    client_id: str
    home: Path


async def _no_sleep(_: float) -> None:
    return None


def point_at_fake(server: FakeSIWC, home: Path, monkeypatch: pytest.MonkeyPatch) -> ChatGPTStore:
    """Re-point every OpenAI production host at *server*; the store under *home*."""
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(policy, "API_BASE_URL", server.api_base)
    monkeypatch.setattr(policy, "CODEX_BASE_URL", server.codex_base)
    monkeypatch.setattr(models, "MODELS_URL", f"{server.api_base}/models")
    monkeypatch.setattr(models, "CODEX_MODELS_URL", f"{server.codex_base}/models")
    monkeypatch.setattr(
        oauth, "default_endpoints", lambda: oauth.ChatGPTEndpoints.for_issuer(server.issuer)
    )
    return ChatGPTStore(home / ".agenthicc" / "providers" / "chatgpt")


async def sign_in(
    server: FakeSIWC, home: Path, monkeypatch: pytest.MonkeyPatch, *, background: bool = False
) -> SignedIn:
    store = point_at_fake(server, home, monkeypatch)
    result = await make_login(store, server, Browser()).run(
        new_account=False, background_consent=background
    )
    return SignedIn(server, store, result.client_id, home)


async def device_sign_in(
    server: FakeSIWC, home: Path, monkeypatch: pytest.MonkeyPatch, *, background: bool = False
) -> SignedIn:
    """A device-code account (Codex's client) signed in through the real device login."""
    store = point_at_fake(server, home, monkeypatch)
    login = ChatGPTDeviceLogin(
        store,
        endpoints=oauth.ChatGPTEndpoints.for_issuer(server.issuer),
        announce=lambda _text: None,
        sleep=_no_sleep,
    )
    result = await login.run(background_consent=background)
    return SignedIn(server, store, result.client_id, home)


@pytest_asyncio.fixture
async def signed_in(
    fake_siwc: FakeSIWC, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SignedIn]:
    yield await sign_in(fake_siwc, tmp_path, monkeypatch)


@pytest_asyncio.fixture
async def device_signed_in(
    fake_siwc: FakeSIWC, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SignedIn]:
    yield await device_sign_in(fake_siwc, tmp_path, monkeypatch)
