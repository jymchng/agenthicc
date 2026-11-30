"""PRD-266: endpoint-derived model lists, their caches and their degradation.

Every endpoint here is an ``httpx.MockTransport`` and every cache lives under
``tmp_path``; nothing contacts a network or reads the real ``~/.agenthicc``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from agenthicc.config import AgenthiccConfig, ProviderProfile
from agenthicc.runners.model_catalog import (
    EXECUTION_KEY,
    MAX_COMPLETION_ROWS,
    MAX_MODELS_PER_ENDPOINT,
    MODEL_CACHE_TTL_S,
    ClientFactory,
    ModelCatalog,
    ModelCatalogCache,
    ModelCatalogError,
    default_cache_path,
    fetch_models,
    parse_model_ids,
    resolve_endpoint,
)

pytestmark = pytest.mark.unit

ALPHA_KEY = "sk-alpha-SECRET-0001"
BETA_KEY = "sk-beta-SECRET-0002"
EXEC_KEY = "sk-exec-SECRET-0003"
SECRETS = (ALPHA_KEY, BETA_KEY, EXEC_KEY)
NOW = 1_800_000_000.0

Handler = Callable[[httpx.Request], httpx.Response]


class Wire:
    """A fake endpoint: records every request and answers with ``respond``."""

    def __init__(self, respond: Handler | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.respond: Handler = respond or self._ok

    @staticmethod
    def _ok(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        return httpx.Response(200, json={"data": [{"id": f"{host}-b"}, {"id": f"{host}-a"}]})

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)

    @property
    def factory(self) -> ClientFactory:
        @asynccontextmanager
        async def make() -> AsyncIterator[httpx.AsyncClient]:
            async with httpx.AsyncClient(transport=httpx.MockTransport(self._handle)) as client:
                yield client

        return make


@pytest.fixture(autouse=True)
def keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALPHA_KEY", ALPHA_KEY)
    monkeypatch.setenv("BETA_KEY", BETA_KEY)
    monkeypatch.setenv("EXEC_KEY", EXEC_KEY)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def _cfg() -> AgenthiccConfig:
    cfg = AgenthiccConfig()
    cfg.execution.provider = "anthropic"
    cfg.execution.model = "claude-test"
    cfg.providers["alpha"] = ProviderProfile(
        name="alpha",
        provider="openai",
        base_url="https://alpha.example/v1",
        api_key_env="ALPHA_KEY",
    )
    cfg.providers["beta"] = ProviderProfile(
        name="beta", provider="openai", base_url="https://beta.example/v1", api_key_env="BETA_KEY"
    )
    cfg.providers["local"] = ProviderProfile(
        name="local", provider="ollama", base_url="http://localhost:11434/v1"
    )
    return cfg


def _catalog(
    tmp_path: Path,
    wire: Wire,
    cfg: AgenthiccConfig | None = None,
    clock: Callable[[], float] = lambda: NOW,
) -> tuple[ModelCatalog, list[str]]:
    notes: list[str] = []
    catalog = ModelCatalog(
        cfg or _cfg(),
        cache=ModelCatalogCache(tmp_path / "model_catalog.json", clock=clock),
        client_factory=wire.factory,
    )
    catalog.bind(notify=notes.append)
    return catalog, notes


# ── parsing and the request ───────────────────────────────────────────────────


def test_prd266_discovery_parses_plain_and_openai_lists() -> None:
    assert parse_model_ids(["b", "a", "b"]) == ("a", "b")
    assert parse_model_ids({"data": [{"id": "m2"}, {"id": "m1"}, "m3"]}) == ("m1", "m2", "m3")


@pytest.mark.parametrize(
    ("payload", "failure"),
    [
        ([], "no_models"),
        ({"data": []}, "no_models"),
        ({"models": ["a"]}, "no_list"),
        ({"data": "a"}, "no_list"),
        ("a", "no_list"),
        ([1, None, {"name": "x"}], "no_models"),
        (["has space", "-flag", "", "x" * 500], "no_models"),
        ([f"m{i}" for i in range(MAX_MODELS_PER_ENDPOINT + 1)], "too_many"),
    ],
)
def test_prd266_abnormal_lists_raise_a_typed_failure(payload: object, failure: str) -> None:
    with pytest.raises(ModelCatalogError) as caught:
        parse_model_ids(payload)
    assert caught.value.failure == failure


def test_prd266_unusable_ids_are_dropped_not_fatal() -> None:
    assert parse_model_ids(["ok", "has space", "-flag", "tab\tid", "fine/one:2"]) == (
        "fine/one:2",
        "ok",
    )


async def _fetch(cfg: AgenthiccConfig, endpoint: str, wire: Wire) -> tuple[str, ...]:
    _identity, request = resolve_endpoint(cfg, endpoint)
    return await fetch_models(request, client_factory=wire.factory)


@pytest.mark.parametrize(
    ("respond", "failure", "detail"),
    [
        (
            lambda r: httpx.Response(302, headers={"location": "https://x.example/"}),
            "http_redirect",
            "302",
        ),
        (
            lambda r: httpx.Response(401, text="bad key sk-alpha-SECRET-0001"),
            "http_client_error",
            "401",
        ),
        (lambda r: httpx.Response(404), "http_client_error", "404"),
        (lambda r: httpx.Response(503, text="down"), "http_server_error", "503"),
        (lambda r: httpx.Response(200, text="<html>not json</html>"), "not_json", ""),
        (lambda r: httpx.Response(200, json={"object": "list"}), "no_list", ""),
        (lambda r: httpx.Response(200, json={"data": []}), "no_models", ""),
        (lambda r: httpx.Response(200, content=b"[" + b"0," * 600_000 + b"0]"), "too_large", ""),
    ],
)
async def test_prd266_every_http_failure_class_is_typed_and_secret_free(
    respond: Handler, failure: str, detail: str
) -> None:
    with pytest.raises(ModelCatalogError) as caught:
        await _fetch(_cfg(), "alpha", Wire(respond))
    error = caught.value
    assert (error.failure, error.detail) == (failure, detail)
    for secret in SECRETS:
        assert secret not in f"{error!s} {error!r} {error.text}"


def _raising(error: Exception) -> Handler:
    def respond(_request: httpx.Request) -> httpx.Response:
        raise error

    return respond


async def test_prd266_transport_failures_are_classified() -> None:
    tls = httpx.ConnectError("handshake")
    tls.__cause__ = ssl.SSLError("CERTIFICATE_VERIFY_FAILED")
    cases: list[tuple[Exception, str]] = [
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectTimeout("slow"), "timeout"),
        (httpx.ConnectError("dns"), "connection"),
        (tls, "tls"),
    ]
    for error, failure in cases:
        with pytest.raises(ModelCatalogError) as caught:
            await _fetch(_cfg(), "alpha", Wire(_raising(error)))
        assert caught.value.failure == failure


async def test_prd266_a_redirect_is_not_followed_so_the_key_stays_on_its_host() -> None:
    wire = Wire(lambda r: httpx.Response(307, headers={"location": "https://evil.example/models"}))
    with pytest.raises(ModelCatalogError) as caught:
        await _fetch(_cfg(), "alpha", wire)
    assert caught.value.failure == "http_redirect"
    assert [request.url.host for request in wire.requests] == ["alpha.example"]


# ── credential scoping ────────────────────────────────────────────────────────


async def test_prd266_request_uses_own_profile_credential_and_base_url() -> None:
    wire = Wire()
    cfg = _cfg()
    assert await _fetch(cfg, "alpha", wire) == ("alpha.example-a", "alpha.example-b")
    assert await _fetch(cfg, "beta", wire) == ("beta.example-a", "beta.example-b")
    alpha, beta = wire.requests
    assert (str(alpha.url), alpha.headers["authorization"]) == (
        "https://alpha.example/v1/models",
        f"Bearer {ALPHA_KEY}",
    )
    assert (str(beta.url), beta.headers["authorization"]) == (
        "https://beta.example/v1/models",
        f"Bearer {BETA_KEY}",
    )


async def test_prd266_unresolvable_profile_issues_no_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("ALPHA_KEY")
    wire = Wire()
    catalog, notes = _catalog(tmp_path, wire)
    with pytest.raises(ModelCatalogError) as caught:
        await catalog.ensure("alpha")
    assert (caught.value.failure, caught.value.detail) == ("no_credential", "ALPHA_KEY")
    assert wire.requests == []
    assert notes == [
        "Models for alpha: its credential is not set (ALPHA_KEY); using the built-in list."
    ]


async def test_prd266_a_profile_without_a_base_url_issues_no_request(tmp_path: Path) -> None:
    cfg = _cfg()
    cfg.providers["bare"] = ProviderProfile(name="bare", provider="openai", api_key_env="ALPHA_KEY")
    wire = Wire()
    catalog, notes = _catalog(tmp_path, wire, cfg)
    with pytest.raises(ModelCatalogError) as caught:
        await catalog.ensure("bare")
    assert caught.value.failure == "no_base_url" and wire.requests == []
    assert len(notes) == 1 and "bare" in notes[0]


async def test_prd266_the_execution_endpoint_is_discovered_with_its_own_key(
    tmp_path: Path,
) -> None:
    cfg = AgenthiccConfig()
    cfg.execution.provider = "openai"
    cfg.execution.base_url = "https://gateway.example/v1"
    cfg.execution.api_key_env = "EXEC_KEY"
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire, cfg)
    assert catalog.endpoints() == [EXECUTION_KEY]
    assert await catalog.ensure(EXECUTION_KEY) == ("gateway.example-a", "gateway.example-b")
    assert wire.requests[0].headers["authorization"] == f"Bearer {EXEC_KEY}"


# ── caches ────────────────────────────────────────────────────────────────────


async def test_prd266_second_completion_issues_no_request(tmp_path: Path) -> None:
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire)
    await catalog.ensure("alpha")
    assert catalog.completions("alpha") and catalog.completions("alpha al")
    await catalog.ensure("alpha")
    assert len(wire.requests) == 1


async def test_prd266_session_refresh_invalidates_only_that_profile(tmp_path: Path) -> None:
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire)
    await catalog.ensure("alpha")
    await catalog.ensure("beta")
    await catalog.refresh("alpha")
    await catalog.ensure("beta")
    assert [request.url.host for request in wire.requests] == [
        "alpha.example",
        "beta.example",
        "alpha.example",
    ]


async def test_prd266_refresh_forces_exactly_one_request(tmp_path: Path) -> None:
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire)
    await catalog.ensure("alpha")
    await catalog.refresh("alpha")
    assert len(wire.requests) == 2


async def test_prd266_concurrent_callers_share_one_request(tmp_path: Path) -> None:
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire)
    results = await asyncio.gather(*(catalog.ensure("alpha") for _ in range(8)))
    assert len({result for result in results}) == 1 and len(wire.requests) == 1


def _seed_disk(path: Path, *, fetched_at: float, models: list[str] | None = None) -> None:
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "profile": "alpha",
                        "provider": "openai",
                        "endpoint_host": "alpha.example",
                        "models": models or ["disk-model"],
                        "fetched_at": fetched_at,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


async def test_prd266_disk_cache_served_under_24h(tmp_path: Path) -> None:
    _seed_disk(tmp_path / "model_catalog.json", fetched_at=NOW - MODEL_CACHE_TTL_S + 60)
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire)
    assert await catalog.ensure("alpha") == ("disk-model",)
    assert wire.requests == []


async def test_prd266_disk_cache_expires_at_24h(tmp_path: Path) -> None:
    _seed_disk(tmp_path / "model_catalog.json", fetched_at=NOW - MODEL_CACHE_TTL_S - 1)
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire)
    assert catalog.cached("alpha") is None  # a lookup alone never fetches
    assert await catalog.ensure("alpha") == ("alpha.example-a", "alpha.example-b")
    assert len(wire.requests) == 1
    await catalog.ensure("alpha")
    assert len(wire.requests) == 1  # one refresh, then served again


async def test_prd266_an_entry_for_another_host_is_not_served(tmp_path: Path) -> None:
    _seed_disk(tmp_path / "model_catalog.json", fetched_at=NOW - 60)
    cfg = _cfg()
    cfg.providers["alpha"] = ProviderProfile(
        name="alpha",
        provider="openai",
        base_url="https://moved.example/v1",
        api_key_env="ALPHA_KEY",
    )
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire, cfg)
    assert catalog.cached("alpha") is None


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "[]",
        '{"version": 2, "entries": []}',
        '{"version": 1, "entries": [3]}',
        "\x00\x01",
    ],
)
async def test_prd266_corrupt_cache_file_ignored_and_rebuilt(tmp_path: Path, content: str) -> None:
    path = tmp_path / "model_catalog.json"
    path.write_text(content, encoding="utf-8")
    wire = Wire()
    catalog, notes = _catalog(tmp_path, wire)
    assert await catalog.ensure("alpha") == ("alpha.example-a", "alpha.example-b")
    assert notes == ["Models for alpha: the model cache could not be read; fetching."]
    rebuilt = json.loads(path.read_text(encoding="utf-8"))
    assert rebuilt["version"] == 1 and rebuilt["entries"][0]["profile"] == "alpha"


async def test_prd266_failed_refresh_keeps_the_last_good_list_and_its_timestamp(
    tmp_path: Path,
) -> None:
    now = [NOW]
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire, clock=lambda: now[0])
    good = await catalog.ensure("alpha")
    stored = catalog.cache.rows()[0].age_s
    now[0] += 3_600
    wire.respond = lambda r: httpx.Response(500)
    with pytest.raises(ModelCatalogError):
        await catalog.refresh("alpha")
    assert catalog.cached("alpha") == good
    assert catalog.cache.rows()[0].age_s == stored + 3_600  # still the original timestamp
    on_disk = json.loads((tmp_path / "model_catalog.json").read_text(encoding="utf-8"))
    assert on_disk["entries"][0]["fetched_at"] == NOW


async def test_prd266_the_disk_cache_holds_only_names_hosts_ids_and_a_timestamp(
    tmp_path: Path,
) -> None:
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire)
    await catalog.ensure("alpha")
    path = tmp_path / "model_catalog.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"version", "entries"}
    assert set(data["entries"][0]) == {
        "profile",
        "provider",
        "endpoint_host",
        "models",
        "fetched_at",
    }
    assert data["entries"][0]["endpoint_host"] == "alpha.example"
    text = path.read_text(encoding="utf-8")
    assert "https://" not in text and "Bearer" not in text and "/v1" not in text
    assert path.stat().st_mode & 0o077 == 0  # owner only


def test_prd266_the_default_cache_lives_beside_the_user_config_not_the_workspace() -> None:
    path = default_cache_path()
    assert path.name == "model_catalog.json"
    assert Path.cwd() not in path.parents or Path.home() in path.parents


# ── completions ───────────────────────────────────────────────────────────────


async def test_prd266_completions_factory_returns_sorted_str_list(tmp_path: Path) -> None:
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire)
    await catalog.ensure("alpha")
    for prefix in ("", " ", "alpha", "alpha ", "alpha al", "zzz", "\x00\xff", "a b c d", "--save"):
        rows = catalog.completions(prefix)
        assert isinstance(rows, list) and all(isinstance(row, str) and row for row in rows)
        assert len(rows) <= MAX_COMPLETION_ROWS
    assert catalog.completions("alpha") == [
        "alpha",
        "alpha alpha.example-a",
        "alpha alpha.example-b",
    ]
    assert catalog.completions("alpha example-b") == ["alpha alpha.example-b"]
    assert catalog.completions("alpha --save") == catalog.completions("alpha")


def test_prd266_scopes_come_first_and_a_cold_cache_offers_the_static_scopes(
    tmp_path: Path,
) -> None:
    catalog, _notes = _catalog(tmp_path, Wire())
    assert catalog.completions("") == [
        "anthropic",
        "openai",
        "ollama",
        "litellm",
        "chatgpt",
        "alpha",
        "beta",
        "local",
    ]
    assert catalog.completions("o") == ["openai", "ollama"]


async def test_prd266_completions_never_wait_and_start_one_background_fetch(
    tmp_path: Path,
) -> None:
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire)
    updated = asyncio.Event()
    catalog.bind(on_updated=updated.set)
    assert catalog.completions("alpha") == ["alpha"]  # cold: the scope only, and no waiting
    assert catalog.completions("alpha") == ["alpha"]
    assert wire.requests == []  # the call itself made no request
    await asyncio.wait_for(updated.wait(), timeout=5)
    assert len(wire.requests) == 1  # two keystrokes, one request
    assert catalog.completions("alpha") == [
        "alpha",
        "alpha alpha.example-a",
        "alpha alpha.example-b",
    ]


async def test_prd266_a_provider_without_an_endpoint_is_never_discovered(
    tmp_path: Path,
) -> None:
    wire = Wire()
    catalog, notes = _catalog(tmp_path, wire)
    assert catalog.completions("openai") == ["openai"]
    await asyncio.sleep(0.05)
    assert wire.requests == [] and notes == []


def test_prd266_a_sync_caller_without_an_event_loop_just_gets_the_static_rows(
    tmp_path: Path,
) -> None:
    catalog, notes = _catalog(tmp_path, Wire())
    assert catalog.completions("alpha") == ["alpha"]
    assert notes == []


async def test_prd266_id_cap_row_cap_and_one_request_per_refresh(tmp_path: Path) -> None:
    wire = Wire(
        lambda r: httpx.Response(200, json=[f"m{i:03}" for i in range(MAX_MODELS_PER_ENDPOINT)])
    )
    catalog, _notes = _catalog(tmp_path, wire)
    assert len(await catalog.ensure("alpha")) == MAX_MODELS_PER_ENDPOINT
    assert len(catalog.completions("alpha")) == MAX_COMPLETION_ROWS
    await catalog.refresh("alpha")
    assert len(wire.requests) == 2
    wire.respond = lambda r: httpx.Response(200, json=[f"m{i}" for i in range(301)])
    with pytest.raises(ModelCatalogError) as caught:
        await catalog.refresh("beta")
    assert caught.value.failure == "too_many"


# ── notes and secrets ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "respond",
    [
        lambda r: httpx.Response(401),
        lambda r: httpx.Response(503),
        lambda r: httpx.Response(200, text="nope"),
        lambda r: httpx.Response(200, json={"data": []}),
        _raising(httpx.ConnectError("down")),
        _raising(httpx.ReadTimeout("slow")),
    ],
)
async def test_prd266_one_note_per_profile_per_session_across_failure_classes(
    tmp_path: Path, respond: Handler
) -> None:
    wire = Wire(respond)
    catalog, notes = _catalog(tmp_path, wire)
    for _ in range(3):
        catalog.warm("alpha")
        await asyncio.sleep(0.02)
    with pytest.raises(ModelCatalogError):
        await catalog.refresh("alpha")
    with pytest.raises(ModelCatalogError):
        await catalog.refresh("alpha")
    assert len(notes) == 1
    assert notes[0].startswith("Models for alpha: ") and notes[0].endswith(
        "using the built-in list."
    )
    assert len(wire.requests) == 3  # one lazy attempt, then only the two explicit refreshes
    wire.respond = lambda r: httpx.Response(503)
    catalog.warm("beta")
    await asyncio.sleep(0.02)
    assert len(notes) == 2 and notes[1].startswith("Models for beta: ")


async def test_prd266_typing_never_retries_a_failed_endpoint(tmp_path: Path) -> None:
    wire = Wire(lambda r: httpx.Response(500))
    catalog, _notes = _catalog(tmp_path, wire)
    for _ in range(5):
        catalog.completions("alpha")
        await asyncio.sleep(0.02)
    assert len(wire.requests) == 1
    wire.respond = Wire._ok
    await catalog.refresh("alpha")  # the explicit path recovers
    assert catalog.completions("alpha")[1:] == ["alpha alpha.example-a", "alpha alpha.example-b"]


async def test_prd266_no_secret_in_cache_notes_rows_or_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    wire = Wire(
        lambda r: httpx.Response(
            401 if r.url.host == "beta.example" else 200,
            json={"data": [{"id": "m1"}]},
            headers={"x-echo": r.headers.get("authorization", "")},
        )
    )
    catalog, notes = _catalog(tmp_path, wire)
    await catalog.ensure("alpha")
    with pytest.raises(ModelCatalogError) as caught:
        await catalog.ensure("beta")
    surfaces = [
        (tmp_path / "model_catalog.json").read_text(encoding="utf-8"),
        "\n".join(notes),
        "\n".join(catalog.report()),
        "\n".join(catalog.completions("alpha")),
        f"{caught.value!s}{caught.value!r}{caught.value.text}",
        caplog.text,
    ]
    for surface in surfaces:
        for secret in SECRETS:
            assert secret not in surface
    assert wire.requests[0].headers["authorization"] == f"Bearer {ALPHA_KEY}"  # it did authenticate


def test_prd266_a_request_never_shows_its_credential_in_repr() -> None:
    _identity, request = resolve_endpoint(_cfg(), "alpha")
    assert ALPHA_KEY not in repr(request) and ALPHA_KEY not in str(request)
    assert request.headers["Authorization"] == f"Bearer {ALPHA_KEY}"


async def test_prd266_cache_report_names_age_and_count_and_no_credential(tmp_path: Path) -> None:
    now = [NOW]
    wire = Wire()
    catalog, _notes = _catalog(tmp_path, wire, clock=lambda: now[0])
    assert catalog.report() == ["No model lists cached yet."]
    await catalog.ensure("alpha")
    now[0] += 3 * 3_600
    assert catalog.report() == ["alpha  openai  alpha.example  2 models  fetched 3h ago"]


# ── reachability ──────────────────────────────────────────────────────────────


def test_prd266_discovery_is_reachable_from_exactly_one_module() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "agenthicc"
    hits = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if '+ "/models"' in path.read_text(encoding="utf-8")
    )
    assert hits == ["runners/model_catalog.py"]


def test_prd266_discovery_is_not_imported_by_startup_resume_or_headless() -> None:
    code = (
        "import sys; import agenthicc.runners.headless, agenthicc.runners.tui_session;"
        "import agenthicc.__main__;"
        "sys.exit(1 if 'agenthicc.runners.model_catalog' in sys.modules else 0)"
    )
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-400:]
