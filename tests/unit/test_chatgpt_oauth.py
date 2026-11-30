"""Sign in with ChatGPT protocol pieces (PRD-268 FR-3, section 11 unit tests)."""

from __future__ import annotations

import sys
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from agenthicc.providers.chatgpt import oauth
from agenthicc.providers.chatgpt.errors import ChatGPTExtraMissingError, ChatGPTLoginError
from tests.chatgpt_fake_server import FakeSIWC, fake_siwc  # noqa: F401

pytestmark = pytest.mark.unit

HOST = "urn:uuid:11111111-1111-4111-8111-111111111111"


def test_prd268_pkce_s256_challenge_matches_the_rfc_vector() -> None:
    # RFC 7636 appendix B.
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert oauth.pkce_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_prd268_pkce_state_and_nonce_are_fresh_each_time() -> None:
    pairs = [oauth.new_pkce() for _ in range(20)]
    assert len({pair.verifier for pair in pairs}) == 20
    assert all(43 <= len(pair.verifier) <= 128 for pair in pairs)
    assert all(oauth.pkce_challenge(pair.verifier) == pair.challenge for pair in pairs)
    assert len({oauth.new_state() for _ in range(20)}) == 20
    assert len({oauth.new_nonce() for _ in range(20)}) == 20
    assert pairs[0].verifier not in repr(pairs[0])


def test_prd268_redirect_uri_rules() -> None:
    assert oauth.build_redirect_uri(53682) == "http://127.0.0.1:53682/auth/callback"
    for bad in (
        "http://localhost:5000/auth/callback",
        "http://127.0.0.1:5000/callback",
        "https://127.0.0.1:5000/auth/callback",
        "http://127.0.0.1/auth/callback",
        "http://127.0.0.1:5000/auth/callback?x=1",
        "http://user@127.0.0.1:5000/auth/callback",
        "http://127.0.0.1:0/auth/callback",
        "http://127.0.0.1:99999/auth/callback",
        "http://127.0.0.1:5000/auth/callback#frag",
    ):
        with pytest.raises(ChatGPTLoginError):
            oauth.validate_redirect_uri(bad)


def _authorize_query(**overrides: object) -> dict[str, list[str]]:
    endpoints = oauth.ChatGPTEndpoints.for_issuer("https://auth.openai.com")
    arguments: dict[str, object] = {
        "client_id": oauth.DYNAMIC_CLIENT_ID,
        "first_sign_in": True,
        "id_token_hint": "",
    }
    arguments.update({key: value for key, value in overrides.items()})
    url = oauth.build_authorize_url(
        endpoints,
        client_id=str(arguments["client_id"]),
        redirect_uri="http://127.0.0.1:5000/auth/callback",
        state="st",
        nonce="no",
        pkce=oauth.new_pkce(),
        host_id=HOST,
        first_sign_in=bool(arguments["first_sign_in"]),
        id_token_hint=str(arguments["id_token_hint"]),
    )
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == endpoints.authorization
    return parse_qs(parts.query)


def test_prd268_first_sign_in_authorize_url() -> None:
    query = _authorize_query()
    assert query["client_id"] == ["dynamic_agent_client"]
    assert query["agent_name_hint"] == ["agenthicc"]
    assert query["ext_agent_host_id"] == [HOST]
    assert query["redirect_uri"] == ["http://127.0.0.1:5000/auth/callback"]
    assert query["scope"] == [
        "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
    ]
    assert query["resource"] == ["https://api.openai.com/v1"]
    assert query["response_type"] == ["code"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] == ["st"] and query["nonce"] == ["no"]
    assert "id_token_hint" not in query


def test_prd268_later_sign_in_reuses_the_client_and_sends_the_id_token_hint() -> None:
    query = _authorize_query(client_id="oaiapp_x", first_sign_in=False, id_token_hint="idt")
    assert query["client_id"] == ["oaiapp_x"]
    assert query["id_token_hint"] == ["idt"]
    assert "agent_name_hint" not in query
    assert "id_token_hint" not in _authorize_query(client_id="oaiapp_x", first_sign_in=False)


def test_prd268_callback_parsing() -> None:
    ok = oauth.parse_callback(
        {"state": "s", "code": "c", "client_id": "oaiapp_1"}, expected_state="s"
    )
    assert (ok.code, ok.client_id) == ("c", "oaiapp_1")
    assert oauth.parse_callback({"state": "s", "code": "c"}, expected_state="s").client_id == ""
    for query, code in (
        ({"state": "other", "code": "c"}, "state"),
        ({"code": "c"}, "state"),
        ({"state": "s", "error": "access_denied"}, "access_denied"),
        ({"state": "s", "error": "server_error"}, "server_error"),
        ({"state": "s"}, ""),
    ):
        with pytest.raises(ChatGPTLoginError) as raised:
            oauth.parse_callback(query, expected_state="s")
        assert raised.value.code == code
        assert "\n" not in str(raised.value) and len(str(raised.value)) <= 240


def test_prd268_a_state_mismatch_is_checked_before_an_error_is_read() -> None:
    with pytest.raises(ChatGPTLoginError) as raised:
        oauth.parse_callback({"state": "x", "error": "access_denied"}, expected_state="s")
    assert raised.value.code == "state"


def test_prd268_token_response_parsing() -> None:
    parsed = oauth.parse_token_response(
        {
            "access_token": "a",
            "refresh_token": "r",
            "id_token": "i",
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": "openid offline_access",
            "earliest_refresh_at": 1796083200,
        }
    )
    assert (parsed.access_token, parsed.refresh_token, parsed.id_token) == ("a", "r", "i")
    assert parsed.scopes == ("openid", "offline_access")
    assert parsed.earliest_refresh_at == 1796083200.0
    assert "access_token" not in repr(parsed)
    for bad in ({}, {"access_token": "a"}, {"access_token": "a", "expires_in": 0}):
        with pytest.raises(oauth.ChatGPTAuthError):
            oauth.parse_token_response(bad)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1796039674, 1796039674.0),
        (5.5, 5.5),
        ("7", None),
        ("1970-01-01T00:00:10Z", None),
        ("garbage", None),
        (None, None),
        (True, None),
    ],
)
def test_prd268_earliest_refresh_at_is_an_epoch_seconds_number(
    value: object, expected: float | None
) -> None:
    assert oauth.parse_instant(value) == expected


def test_prd268_error_codes_are_read_flat_or_nested() -> None:
    assert oauth.error_code({"error": "invalid_grant"}) == "invalid_grant"
    assert oauth.error_code({"error": {"code": "refresh_token_reused"}}) == "refresh_token_reused"
    assert oauth.error_code({"error": 5}) == "" and oauth.error_code({}) == ""


# -- ID-token verification ------------------------------------------------------


async def _verify(server: FakeSIWC, **claims: object) -> oauth.IdTokenClaims:
    endpoints = oauth.ChatGPTEndpoints.for_issuer(server.issuer)
    token = server.id_token(client_id="oaiapp_1", nonce="nonce-1")
    return await oauth.verify_id_token(
        token,
        endpoints=endpoints,
        client_id=str(claims.get("client_id", "oaiapp_1")),
        nonce=str(claims.get("nonce", "nonce-1")),
        jwks=oauth.JwksCache(endpoints.jwks),
        clock=time.time,
    )


async def test_prd268_id_token_validation_accepts_a_good_token(fake_siwc: FakeSIWC) -> None:  # noqa: F811
    claims = await _verify(fake_siwc)
    assert (claims.subject, claims.email) == ("user-123", "person@example.com")


@pytest.mark.parametrize(
    ("knob", "value", "reason"),
    [
        ("sign_with_other_key", True, "invalidsignature"),
        ("id_token_audience", "oaiapp_other", "invalidaudience"),
        ("id_token_issuer", "https://evil.example", "invalidissuer"),
        ("id_token_nonce", "wrong", "nonce"),
        ("id_token_expiry_offset_s", -3600.0, "expired"),
    ],
)
async def test_prd268_id_token_validation_table(
    fake_siwc: FakeSIWC,  # noqa: F811
    knob: str,
    value: object,
    reason: str,
) -> None:
    setattr(fake_siwc, knob, value)
    with pytest.raises(ChatGPTLoginError) as raised:
        await _verify(fake_siwc)
    assert raised.value.code == "id_token"
    assert reason in str(raised.value).lower()


async def test_prd268_id_token_audience_must_be_the_issued_client_id(
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    with pytest.raises(ChatGPTLoginError):
        await _verify(fake_siwc, client_id="oaiapp_2")


async def test_prd268_unsigned_and_hmac_tokens_are_refused(fake_siwc: FakeSIWC) -> None:  # noqa: F811
    import jwt

    endpoints = oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    claims = {"iss": fake_siwc.issuer, "aud": "oaiapp_1", "sub": "u", "exp": int(time.time()) + 99}
    for token in (
        jwt.encode(claims, None, algorithm="none"),
        jwt.encode(claims, "x" * 40, algorithm="HS256", headers={"kid": "test-key-1"}),
    ):
        with pytest.raises(ChatGPTLoginError):
            await oauth.verify_id_token(
                token,
                endpoints=endpoints,
                client_id="oaiapp_1",
                nonce="n",
                jwks=oauth.JwksCache(endpoints.jwks),
            )


# The device-code sign-in (Codex's client) has no authorize request, so no nonce: signature,
# issuer, audience (Codex's client id) and expiry still apply (PRD-268 section 17).


async def _verify_device(
    server: FakeSIWC,
    *,
    client_id: str = oauth.CODEX_CLIENT_ID,
) -> oauth.IdTokenClaims:
    endpoints = oauth.ChatGPTEndpoints.for_issuer(server.issuer)
    token = server.id_token(client_id=oauth.CODEX_CLIENT_ID, nonce=None)
    return await oauth.verify_id_token(
        token,
        endpoints=endpoints,
        client_id=client_id,
        nonce=None,
        jwks=oauth.JwksCache(endpoints.jwks),
        clock=time.time,
    )


async def test_prd268_device_id_token_is_accepted_without_a_nonce(
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    claims = await _verify_device(fake_siwc)
    assert (claims.subject, claims.email) == ("user-123", "person@example.com")


@pytest.mark.parametrize(
    ("knob", "value", "reason"),
    [
        ("sign_with_other_key", True, "invalidsignature"),
        ("id_token_audience", "oaiapp_other", "invalidaudience"),
        ("id_token_issuer", "https://evil.example", "invalidissuer"),
        ("id_token_expiry_offset_s", -3600.0, "expired"),
    ],
)
async def test_prd268_device_id_token_still_checks_signature_issuer_audience_expiry(
    fake_siwc: FakeSIWC,  # noqa: F811
    knob: str,
    value: object,
    reason: str,
) -> None:
    setattr(fake_siwc, knob, value)
    with pytest.raises(ChatGPTLoginError) as raised:
        await _verify_device(fake_siwc)
    assert raised.value.code == "id_token" and reason in str(raised.value).lower()


async def test_prd268_a_siwc_audience_does_not_satisfy_the_codex_client(
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    with pytest.raises(ChatGPTLoginError, match="invalidaudience"):
        await _verify_device(fake_siwc, client_id="dynamic_agent_client")


async def test_prd268_a_nonce_is_still_required_when_one_was_sent(
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    endpoints = oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    token = fake_siwc.id_token(client_id="oaiapp_1", nonce=None)  # no nonce claim at all
    with pytest.raises(ChatGPTLoginError, match="nonce"):
        await oauth.verify_id_token(
            token,
            endpoints=endpoints,
            client_id="oaiapp_1",
            nonce="expected",
            jwks=oauth.JwksCache(endpoints.jwks),
        )


async def test_prd268_jwks_is_fetched_once_and_cached(fake_siwc: FakeSIWC) -> None:  # noqa: F811
    endpoints = oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    cache = oauth.JwksCache(endpoints.jwks)
    token = fake_siwc.id_token(client_id="oaiapp_1", nonce="n")
    for _ in range(3):
        await oauth.verify_id_token(
            token, endpoints=endpoints, client_id="oaiapp_1", nonce="n", jwks=cache
        )
    assert cache.fetches == 1 and fake_siwc.jwks_fetches == 1


async def test_prd268_an_unknown_key_id_refetches_once_then_fails(
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    import jwt

    endpoints = oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    cache = oauth.JwksCache(endpoints.jwks)
    claims = {
        "iss": fake_siwc.issuer,
        "aud": "oaiapp_1",
        "sub": "u",
        "exp": int(time.time()) + 99,
        "nonce": "n",
    }
    token = jwt.encode(claims, fake_siwc.key, algorithm="RS256", headers={"kid": "rotated"})
    with pytest.raises(ChatGPTLoginError):
        await oauth.verify_id_token(
            token, endpoints=endpoints, client_id="oaiapp_1", nonce="n", jwks=cache
        )
    assert cache.fetches == 2


async def test_prd268_without_the_extra_verification_fails_closed(
    fake_siwc: FakeSIWC,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoints = oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    token = fake_siwc.id_token(client_id="oaiapp_1", nonce="n")
    monkeypatch.setitem(sys.modules, "jwt", None)
    with pytest.raises(ChatGPTExtraMissingError) as raised:
        await oauth.verify_id_token(
            token,
            endpoints=endpoints,
            client_id="oaiapp_1",
            nonce="n",
            jwks=oauth.JwksCache(endpoints.jwks),
        )
    assert "agenthicc[chatgpt]" in str(raised.value)


async def test_prd268_revocation_endpoint_is_discovered_on_the_issuers_origin(
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    endpoints = oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    assert await oauth.discover_revocation_endpoint(endpoints) == endpoints.revocation
    # A document pointing at another origin is ignored for the documented endpoint.
    other = oauth.ChatGPTEndpoints.for_issuer("http://127.0.0.1:9")
    assert await oauth.discover_revocation_endpoint(other) == other.revocation
