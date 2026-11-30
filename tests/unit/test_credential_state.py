"""The credential-state seam for the providers that use an environment variable (PRD-268 section 6.5).

``credential_state`` replaced ``credential_variable``: the same answer for every existing
provider, plus ``chatgpt`` (tested in ``test_chatgpt_credential_state.py``), which is never
keyless.
"""

from __future__ import annotations

import pytest

from agenthicc.config import (
    AgenthiccConfig,
    ExecutionSettings,
    ProviderProfile,
    SecretReference,
)
from agenthicc.runners.preflight import (
    CredentialKind,
    check_credentials,
    credential_state,
    describe_credential,
)

pytestmark = pytest.mark.unit


def _config(**execution: object) -> AgenthiccConfig:
    config = AgenthiccConfig()
    config.execution = ExecutionSettings(**execution)  # type: ignore[arg-type]
    return config


def test_the_provider_variable_is_the_source_and_the_fix() -> None:
    config = _config(provider="openai")
    missing = credential_state(config, "openai", "", {})
    assert (missing.kind, missing.source, missing.fix) == (
        CredentialKind.MISSING,
        "OPENAI_API_KEY",
        "set OPENAI_API_KEY",
    )
    assert not missing.usable
    found = credential_state(config, "openai", "", {"OPENAI_API_KEY": "k"})
    assert (found.kind, found.source, found.usable) == (
        CredentialKind.API_KEY,
        "OPENAI_API_KEY",
        True,
    )
    assert credential_state(config, "openai", "", {"OPENAI_API_KEY": ""}).kind is (
        CredentialKind.MISSING
    )


def test_a_literal_key_a_named_variable_and_a_secret_reference() -> None:
    literal = credential_state(_config(provider="openai", api_key="sk-x"), "openai", "", {})
    assert (literal.kind, literal.source) == (CredentialKind.API_KEY, "configuration")
    named = _config(provider="openai", api_key_env="MY_KEY")
    assert credential_state(named, "openai", "", {}).source == "MY_KEY"
    assert credential_state(named, "openai", "", {"MY_KEY": "k"}).usable
    secret = _config(provider="openai", api_key=SecretReference(env="VAULT_KEY"))
    assert credential_state(secret, "openai", "", {}).source == "VAULT_KEY"
    assert credential_state(secret, "openai", "", {"VAULT_KEY": "k"}).usable


def test_a_saved_profile_uses_its_own_key_not_the_execution_one() -> None:
    config = _config(provider="openai", api_key="sk-exec")
    config.providers["work"] = ProviderProfile(name="work", provider="openai", api_key_env="WORK")
    assert credential_state(config, "openai", "work", {}).source == "WORK"
    assert credential_state(config, "openai", "work", {"WORK": "k"}).usable


def test_the_anthropic_bearer_token_still_counts_and_ollama_needs_none() -> None:
    config = _config(provider="anthropic")
    token = credential_state(config, "anthropic", "", {"ANTHROPIC_AUTH_TOKEN": "t"})
    assert (token.kind, token.source) == (CredentialKind.API_KEY, "ANTHROPIC_AUTH_TOKEN")
    assert credential_state(config, "ollama", "", {}).kind is CredentialKind.KEYLESS
    assert credential_state(config, "mystery", "", {}).kind is CredentialKind.KEYLESS


def test_the_missing_key_finding_keeps_its_text() -> None:
    issue = check_credentials(_config(provider="openai"), {})
    assert issue is not None and issue.blocking
    assert issue.text == (
        "No API key for openai. Set OPENAI_API_KEY, or run /model to pick another provider."
    )
    assert check_credentials(_config(provider="openai"), {"OPENAI_API_KEY": "k"}) is None
    assert check_credentials(_config(provider="ollama"), {}) is None


def test_describe_never_names_a_value() -> None:
    state = credential_state(_config(provider="openai"), "openai", "", {"OPENAI_API_KEY": "SECRET"})
    assert describe_credential(state) == "API key from OPENAI_API_KEY"
    assert "SECRET" not in repr(state)
    missing = credential_state(_config(provider="openai"), "openai", "", {})
    assert describe_credential(missing) == "none; set OPENAI_API_KEY"
