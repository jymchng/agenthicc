"""A signed-in ChatGPT plan account against the fake server, for the PRD-268 provider tests.

``signed_in`` logs a fake account in (the real login code against :class:`FakeSIWC`), points
``HOME`` at a temporary directory, and re-points the three places that name OpenAI's
production hosts (the API base, the models endpoint and the token issuer) at the fake. A test
then builds the same ``LLMConfig`` the session builds and talks to the fake ``/v1/responses``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import pytest_asyncio

from agenthicc.providers.chatgpt import models, oauth, policy
from agenthicc.providers.chatgpt.store import ChatGPTStore
from tests.chatgpt_fake_server import FakeSIWC
from tests.integration.test_chatgpt_login_flow import Browser, make_login


@dataclass(frozen=True)
class SignedIn:
    server: FakeSIWC
    store: ChatGPTStore
    client_id: str
    home: Path


async def sign_in(
    server: FakeSIWC, home: Path, monkeypatch: pytest.MonkeyPatch, *, background: bool = False
) -> SignedIn:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(policy, "API_BASE_URL", server.api_base)
    monkeypatch.setattr(models, "MODELS_URL", f"{server.api_base}/models")
    monkeypatch.setattr(
        oauth, "default_endpoints", lambda: oauth.ChatGPTEndpoints.for_issuer(server.issuer)
    )
    store = ChatGPTStore(home / ".agenthicc" / "providers" / "chatgpt")
    result = await make_login(store, server, Browser()).run(
        new_account=False, background_consent=background
    )
    return SignedIn(server, store, result.client_id, home)


@pytest_asyncio.fixture
async def signed_in(
    fake_siwc: FakeSIWC, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SignedIn]:
    yield await sign_in(fake_siwc, tmp_path, monkeypatch)
