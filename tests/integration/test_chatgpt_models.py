"""PRD-268 FR-13: the account's model list, its cache key and ``/model`` (fake server)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from agenthicc.config import AgenthiccConfig
from agenthicc.providers.chatgpt.store import ChatGPTStore
from agenthicc.runners.model_catalog import (
    CHATGPT_KEY,
    ModelCatalog,
    ModelCatalogCache,
    ModelCatalogError,
    scope_endpoint,
)
from agenthicc.runners.model_switch import execution_for, model_choices
from tests.chatgpt_fake_server import FakeSIWC, fake_siwc  # noqa: F401
from tests.chatgpt_session import SignedIn, signed_in, sign_in  # noqa: F401
from tests.integration.test_chatgpt_login_flow import Browser, make_login

pytestmark = pytest.mark.integration


def _catalog(tmp_path: Path) -> tuple[AgenthiccConfig, ModelCatalog]:
    config = AgenthiccConfig()
    return config, ModelCatalog(config, cache=ModelCatalogCache(tmp_path / "models.json"))


async def test_prd268_models_endpoint_shape_and_account_switch(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
) -> None:
    _config, catalog = _catalog(tmp_path)
    assert catalog.endpoints() == [CHATGPT_KEY]
    slugs = await catalog.ensure(CHATGPT_KEY)
    # The plan's ``models`` array, listed models only, in the server's order.
    assert slugs == ("gpt-6.1-sol", "gpt-6.1-luna")
    assert [model.label for model in catalog.details(CHATGPT_KEY)] == [
        "GPT-6.1 Sol",
        "GPT-6.1 Luna",
    ]
    assert signed_in.server.models_bearers[0].startswith("Bearer ")
    # A second look is a cache hit: no second request.
    assert catalog.cached(CHATGPT_KEY) == slugs
    assert len(signed_in.server.models_bearers) == 1
    # A fresh session reads the disk entry, details included, without a request.
    _config, fresh = _catalog(tmp_path)
    assert fresh.cached(CHATGPT_KEY) == slugs
    assert [m.reasoning_levels[:2] for m in fresh.details(CHATGPT_KEY)] == [
        ("low", "medium"),
        ("low", "medium"),
    ]
    assert len(signed_in.server.models_bearers) == 1

    # Switching account invalidates it: the key includes the issued client id.
    store = ChatGPTStore(signed_in.home / ".agenthicc" / "providers" / "chatgpt")
    await make_login(store, signed_in.server, Browser()).run(
        new_account=True, background_consent=False
    )
    assert store.active_client_id() != signed_in.client_id
    assert fresh.cached(CHATGPT_KEY) is None
    signed_in.server.models_body = {
        "models": [{"slug": "other-model", "display_name": "Other", "visibility": "list"}]
    }
    assert await fresh.ensure(CHATGPT_KEY) == ("other-model",)
    assert len(signed_in.server.models_bearers) == 2
    rows = [line for line in fresh.report() if "chatgpt" in line]
    assert len(rows) == 2  # one entry per account, none shows a token or a full client id


async def test_prd268_signed_out_means_no_endpoint_and_a_plain_failure(
    fake_siwc: FakeSIWC,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _config, catalog = _catalog(tmp_path)
    assert catalog.endpoints() == []
    with pytest.raises(ModelCatalogError) as raised:
        await catalog.ensure(CHATGPT_KEY)
    assert raised.value.failure == "not_signed_in"
    assert "agenthicc provider login chatgpt" in raised.value.text
    assert fake_siwc.models_bearers == []


async def test_prd268_a_malformed_list_degrades_with_a_named_failure(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
) -> None:
    _config, catalog = _catalog(tmp_path)
    signed_in.server.models_body = {"data": [{"id": "gpt-4o"}]}
    with pytest.raises(ModelCatalogError) as raised:
        await catalog.ensure(CHATGPT_KEY)
    assert raised.value.failure == "no_list"


async def test_prd268_model_choices_offer_the_account_models_never_a_guess(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
) -> None:
    config, catalog = _catalog(tmp_path)
    before = [c for c in model_choices(config) if c.provider == "chatgpt"]
    assert before == []  # signed in, list not fetched yet: nothing to guess
    await catalog.ensure(CHATGPT_KEY)
    listed = [
        c
        for c in model_choices(config, chatgpt_models=catalog.details(CHATGPT_KEY))
        if c.provider == "chatgpt"
    ]
    assert [(c.model, c.display_name, c.available) for c in listed] == [
        ("gpt-6.1-sol", "GPT-6.1 Sol", True),
        ("gpt-6.1-luna", "GPT-6.1 Luna", True),
    ]
    assert listed[0].efforts == ("low", "medium", "high", "xhigh", "max")
    assert listed[0].context_window == 272000
    # Choosing one runs it on the window the account's list states.
    execution = execution_for(config, listed[1])
    assert (execution.provider, execution.model) == ("chatgpt", "gpt-6.1-luna")
    assert execution.effective_context_window() == 128000


def test_prd268_signed_out_the_row_carries_the_login_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    rows = [c for c in model_choices(AgenthiccConfig()) if c.provider == "chatgpt"]
    assert len(rows) == 1 and not rows[0].available
    assert "agenthicc provider login chatgpt" in rows[0].credential.fix


def test_prd268_the_chatgpt_scope_names_one_endpoint(tmp_path: Path) -> None:
    config = AgenthiccConfig()
    assert scope_endpoint(config, "chatgpt") == CHATGPT_KEY
    config.execution = replace(config.execution, provider="chatgpt", model="x")
    assert scope_endpoint(config, "chatgpt") == CHATGPT_KEY
