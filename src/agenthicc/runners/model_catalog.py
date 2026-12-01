"""Model ids an endpoint serves, for ``/model`` completion (PRD-266).

``/model`` offers a fixed catalogue (:mod:`agenthicc.runners.model_switch`).
This module adds the ids a configured endpoint actually serves, discovered
lazily, cached for the session and for 24 hours on disk, and always degrading
to that catalogue:

* :func:`fetch_models` makes one bounded ``GET {base_url}/models`` and returns
  sorted, de-duplicated ids, or raises :class:`ModelCatalogError` carrying a
  *failure class* (never a response body, a URL or a header).
* :class:`ModelCatalogCache` is the two-level cache. The disk file holds the
  profile name, provider, endpoint host, ids and a timestamp, nothing else.
* :class:`ModelCatalog` is the session's service: the composer reads it
  (:meth:`ModelCatalog.completions`, cache lookups only, never the network),
  and background tasks fill it.

A credential is read only to authenticate the one request that needs it. It is
never stored on an object that is printed, compared or cached, and no
exception raised here carries any text from the request or the response.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import time
from collections.abc import Callable, Coroutine, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal
from urllib.parse import urlsplit

from agenthicc.runners.model_switch import resolve_scope
from agenthicc.runners.preflight import credential_state

if TYPE_CHECKING:
    import httpx

    from agenthicc.config import AgenthiccConfig
    from agenthicc.providers.chatgpt.models import ChatGPTModel

__all__ = [
    "CHATGPT_KEY",
    "EXECUTION_KEY",
    "MAX_COMPLETION_ROWS",
    "MAX_MODELS_PER_ENDPOINT",
    "MODEL_CACHE_TTL_S",
    "CacheRow",
    "EndpointIdentity",
    "FailureClass",
    "ModelCatalog",
    "ModelCatalogCache",
    "ModelCatalogEntry",
    "ModelCatalogError",
    "default_cache_path",
    "execution_scope",
    "fetch_models",
    "list_chatgpt_models",
    "parse_model_ids",
    "resolve_endpoint",
    "scope_endpoint",
]

#: The cache key of the ``[execution]`` endpoint, which has no profile name.
EXECUTION_KEY: Final = "@execution"

#: The endpoint of the ChatGPT plan (PRD-268): one per machine's signed-in account, whichever
#: provider name or saved profile selects it. Its cache entry is keyed by the issued client id.
CHATGPT_KEY: Final = "@chatgpt"

#: A discovered list is served without a request for this long (PRD-266 §6.2).
MODEL_CACHE_TTL_S: Final = 24 * 60 * 60
#: More ids than this from one endpoint is treated as a failure, not truncated.
MAX_MODELS_PER_ENDPOINT: Final = 300
#: Rows one completion call returns.
MAX_COMPLETION_ROWS: Final = 50
#: Bytes of a response read before it is refused.
MAX_RESPONSE_BYTES: Final = 1_000_000
#: Longest model id kept; longer ids are dropped as unusable.
MAX_MODEL_ID_CHARS: Final = 200
#: Characters of a degradation note.
MAX_NOTE_CHARS: Final = 200
#: Read timeout of the one discovery request (the shared client bounds the connect).
MODEL_FETCH_TIMEOUT_S: Final = 8.0
#: Entries the disk cache keeps.
MAX_CACHE_ENTRIES: Final = 64
#: Bytes of the disk cache file read before it is treated as unreadable.
MAX_CACHE_FILE_BYTES: Final = 2_000_000
CACHE_VERSION: Final = 1

FailureClass = Literal[
    "no_base_url",
    "no_credential",
    "profile_invalid",
    "not_signed_in",
    "connection",
    "timeout",
    "tls",
    "http_client_error",
    "http_server_error",
    "http_redirect",
    "not_json",
    "no_list",
    "no_models",
    "too_many",
    "too_large",
]

_FAILURE_TEXT: Final[dict[FailureClass, str]] = {
    "no_base_url": "it has no base_url",
    "no_credential": "its credential is not set",
    "profile_invalid": "its settings could not be resolved",
    "not_signed_in": "you are not signed in to ChatGPT (run `agenthicc provider login chatgpt`)",
    "connection": "the endpoint could not be reached",
    "timeout": "the endpoint timed out",
    "tls": "the TLS handshake failed",
    "http_client_error": "the endpoint refused the request",
    "http_server_error": "the endpoint failed",
    "http_redirect": "the endpoint redirected; set base_url to the final address",
    "not_json": "the endpoint did not answer with JSON",
    "no_list": "the answer has no model list",
    "no_models": "the endpoint lists no usable model ids",
    "too_many": f"the endpoint lists more than {MAX_MODELS_PER_ENDPOINT} models",
    "too_large": "the answer is too large",
}


class ModelCatalogError(Exception):
    """Discovery failed. Carries a failure class and a short, secret-free detail.

    ``detail`` is only ever an HTTP status code or the *name* of an unset
    environment variable, so ``str(error)`` and ``text`` are safe to show.
    """

    def __init__(self, failure: FailureClass, detail: str = "") -> None:
        super().__init__(failure)
        self.failure: FailureClass = failure
        self.detail = detail[:64]

    @property
    def text(self) -> str:
        """One clause saying why, for a note."""
        base = _FAILURE_TEXT[self.failure]
        return f"{base} ({self.detail})" if self.detail else base


@dataclass(frozen=True, slots=True)
class EndpointIdentity:
    """Which endpoint a list belongs to. Holds no credential, only where it came from."""

    #: Cache key: the profile name, or ``@execution`` for the ``[execution]`` endpoint.
    key: str
    #: The saved profile, or ``""`` for the ``[execution]`` endpoint.
    profile: str
    provider: str
    host: str
    #: The variable (or ``literal``/``none``) the credential comes from, for in-session
    #: invalidation only; never written to disk.
    credential_source: str
    #: The ChatGPT plan account's issued client id; ``""`` for every other endpoint.
    account: str = ""

    @property
    def label(self) -> str:
        """The name a note and the cache report use."""
        if self.account:
            return "chatgpt"
        return self.profile or f"{self.provider} (execution)"


@dataclass(frozen=True, slots=True)
class ModelCatalogEntry:
    """One endpoint's discovered ids; the whole content of a disk-cache entry."""

    profile: str
    provider: str
    endpoint_host: str
    models: tuple[str, ...]
    fetched_at: float
    #: The ChatGPT plan account's issued client id (PRD-268: the cache key includes it, so a
    #: list is never served to another account); ``""`` for every other endpoint.
    account: str = ""
    #: What ``/model`` shows beyond the id (ChatGPT only): display name, reasoning levels.
    details: tuple[ChatGPTModel, ...] = ()

    @property
    def key(self) -> str:
        if self.account:
            return f"{CHATGPT_KEY}:{self.account}"
        return self.profile or EXECUTION_KEY


@dataclass(frozen=True, slots=True)
class CacheRow:
    """What ``/model cache`` reports for one entry."""

    label: str
    provider: str
    host: str
    count: int
    age_s: float


def default_cache_path() -> Path:
    """``model_catalog.json`` beside the user configuration, never in the workspace."""
    from agenthicc.tui.preferences import user_config_path

    return user_config_path().parent / "model_catalog.json"


# ── identity and request ──────────────────────────────────────────────────────


def _credential_source(cfg: AgenthiccConfig, profile_name: str) -> str:
    from agenthicc.config import SecretReference

    profile = cfg.providers.get(profile_name) if profile_name else None
    sources: list[tuple[str | SecretReference | None, str]] = []
    if profile is not None:
        sources.append((profile.api_key, profile.api_key_env))
    sources.append((cfg.execution.api_key or None, cfg.execution.api_key_env))
    for key, key_env in sources:
        if isinstance(key, SecretReference):
            return key.env
        if key:
            return "literal"
        if key_env:
            return key_env
    return "provider-default"


def execution_scope(cfg: AgenthiccConfig) -> str | None:
    """The provider name that stands for the ``[execution]`` endpoint, if it has one.

    Only an unnamed profile with an explicit ``base_url`` counts: a provider with
    no endpoint of its own is the static catalogue's business (PRD-266 §5).
    """
    execution = cfg.execution
    return execution.provider if not execution.profile and execution.base_url else None


def scope_endpoint(cfg: AgenthiccConfig, scope: str) -> str | None:
    """The profile name or ``@execution`` that discovery for *scope* uses, or ``None``."""
    resolved = resolve_scope(cfg, scope)
    if resolved is None:
        return None
    provider, profile = resolved
    if provider == "chatgpt":
        return CHATGPT_KEY
    if profile:
        return profile
    return EXECUTION_KEY if execution_scope(cfg) == provider else None


@dataclass(frozen=True, slots=True)
class _Request:
    """One discovery request. The credential lives only here, out of ``repr``."""

    url: str
    headers: dict[str, str] = field(repr=False)
    params: dict[str, str] = field(repr=False)


def _query_params(query: object) -> dict[str, str]:
    if not isinstance(query, dict):
        return {}
    return {
        str(name): str(value)
        for name, value in query.items()
        if isinstance(value, (str, int, float)) and not isinstance(value, bool)
    }


def _with_bearer(headers: dict[str, str], api_key: str | None) -> dict[str, str]:
    if not api_key or any(name.lower() == "authorization" for name in headers):
        return headers
    return {**headers, "Authorization": f"Bearer {api_key}"}


def _require_catalog_credential(
    cfg: AgenthiccConfig, provider: str, profile: str, env: Mapping[str, str]
) -> None:
    """Refuse discovery that has no credential this module could send."""
    state = credential_state(cfg, provider, profile, env)
    if not state.usable:
        raise ModelCatalogError("no_credential", state.source)


def _chatgpt_endpoint(
    cfg: AgenthiccConfig, env: Mapping[str, str]
) -> tuple[EndpointIdentity, _Request]:
    """Identity and request of the signed-in ChatGPT plan account (PRD-268 section 6.5).

    The request carries no credential: the token (and, for a device-code account, the account
    id header) is read, refreshed under the account lock, only when the request is about to
    be sent (:meth:`ModelCatalog._fetch`).
    """
    from agenthicc.providers.chatgpt.state import chatgpt_status, store_for_home

    if not credential_state(cfg, "chatgpt", "", env).usable:
        raise ModelCatalogError("not_signed_in")
    client_id = chatgpt_status(store_for_home(None)).client_id
    request = _chatgpt_request(client_id)
    identity = EndpointIdentity(
        key=f"{CHATGPT_KEY}:{client_id}",
        profile="",
        provider="chatgpt",
        host=urlsplit(request.url).hostname or "",
        credential_source=f"chatgpt:{client_id}",
        account=client_id,
    )
    return identity, request


def _chatgpt_request(client_id: str) -> _Request:
    """The credential-free model-list request of the account *client_id* (its own route)."""
    from agenthicc.providers.chatgpt.policy import route_for

    route = route_for(client_id)  # read now, so a test can point the route at a fake server
    return _Request(url=route.models_url, headers={}, params=dict(route.models_query))


def resolve_endpoint(cfg: AgenthiccConfig, endpoint: str) -> tuple[EndpointIdentity, _Request]:
    """Identity and request for *endpoint* (a profile name or ``@execution``).

    Resolution is the runtime's own: a profile is resolved exactly as at start-up
    (``resolve_provider_profile``) on a copy, so one profile's key and endpoint are
    never used for another. Raises :class:`ModelCatalogError` when the endpoint has
    no ``base_url`` or its credential does not resolve; no request is made then.
    """
    from agenthicc.config import _resolve_headers

    env = os.environ
    query: Mapping[str, object]
    if endpoint == CHATGPT_KEY or (
        endpoint in cfg.providers and cfg.providers[endpoint].provider == "chatgpt"
    ):
        return _chatgpt_endpoint(cfg, env)
    if endpoint == EXECUTION_KEY:
        execution = cfg.execution
        provider, profile_name = execution.provider, ""
        _require_catalog_credential(cfg, provider, "", env)
        try:
            base_url = execution.base_url
            headers = _resolve_headers(
                execution.default_headers, environ=env, path="execution.default_headers"
            )
            api_key = execution.effective_api_key()
            query = execution.default_query
        except ValueError:
            raise ModelCatalogError("profile_invalid") from None
    else:
        profile = cfg.providers.get(endpoint)
        if profile is None:
            raise ModelCatalogError("profile_invalid")
        provider, profile_name = profile.provider, endpoint
        _require_catalog_credential(cfg, provider, endpoint, env)
        candidate = copy.copy(cfg)
        candidate.execution = replace(cfg.execution, profile=endpoint, _resolved_profile=None)
        try:
            candidate.resolve_provider_profile(strict=False, requires_streaming=False)
        except ValueError:
            raise ModelCatalogError("profile_invalid") from None
        resolved = candidate.execution._resolved_profile
        if resolved is None:
            raise ModelCatalogError("profile_invalid")
        base_url = resolved.base_url
        headers = dict(resolved.default_headers)
        api_key = resolved.api_key
        query = resolved.default_query
    if not base_url:
        raise ModelCatalogError("no_base_url")
    identity = EndpointIdentity(
        key=profile_name or EXECUTION_KEY,
        profile=profile_name,
        provider=provider,
        host=urlsplit(base_url).hostname or "",
        credential_source=_credential_source(cfg, profile_name),
    )
    request = _Request(
        url=base_url.rstrip("/") + "/models",
        headers=_with_bearer(headers, api_key),
        params=_query_params(query),
    )
    return identity, request


# ── the request ───────────────────────────────────────────────────────────────

ClientFactory = Callable[[], AbstractAsyncContextManager["httpx.AsyncClient"]]


def _shared_client() -> AbstractAsyncContextManager[httpx.AsyncClient]:
    """The shared client. No destination policy: a profile's ``base_url`` is operator
    configuration, trusted exactly as the model calls to it are, and the policy would
    refuse the loopback and private endpoints (Ollama, internal gateways) this is for.
    Redirects are not followed, so the credential never travels to another host."""
    from agenthicc.tools.http import agenthicc_http_client

    return agenthicc_http_client(timeout=MODEL_FETCH_TIMEOUT_S, follow_redirects=False)


def _usable_id(raw: str) -> bool:
    return (
        0 < len(raw) <= MAX_MODEL_ID_CHARS
        and raw.isprintable()
        and not any(char.isspace() for char in raw)
        and not raw.startswith("-")
    )


def parse_model_ids(payload: object) -> tuple[str, ...]:
    """Sorted, de-duplicated ids from a bare list or an OpenAI-shaped ``{"data": [...]}``."""
    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ModelCatalogError("no_list")
    found: set[str] = set()
    for item in items:
        raw = item.get("id") if isinstance(item, dict) else item
        if isinstance(raw, str) and _usable_id(raw):
            found.add(raw)
    if not found:
        raise ModelCatalogError("no_models")
    if len(found) > MAX_MODELS_PER_ENDPOINT:
        raise ModelCatalogError("too_many")
    return tuple(sorted(found))


async def fetch_json(request: _Request, *, client_factory: ClientFactory | None = None) -> object:
    """One bounded ``GET`` of *request*; its parsed JSON. Raises :class:`ModelCatalogError`.

    Nothing from the exchange survives into an error: httpx exceptions are mapped to a
    failure class and dropped with ``from None``.
    """
    import ssl

    import httpx

    factory = client_factory or _shared_client
    try:
        async with factory() as client:
            async with client.stream(
                "GET", request.url, headers=request.headers, params=request.params
            ) as response:
                status = response.status_code
                if 300 <= status < 400:
                    raise ModelCatalogError("http_redirect", str(status))
                if 400 <= status < 500:
                    raise ModelCatalogError("http_client_error", str(status))
                if status >= 500 or status < 200:
                    raise ModelCatalogError("http_server_error", str(status))
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise ModelCatalogError("too_large")
    except ModelCatalogError:
        raise
    except httpx.TimeoutException:
        raise ModelCatalogError("timeout") from None
    except httpx.HTTPError as exc:
        cause = exc.__cause__
        tls = isinstance(cause, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in str(exc)
        raise ModelCatalogError("tls" if tls else "connection") from None
    except OSError:
        raise ModelCatalogError("connection") from None
    try:
        parsed: object = json.loads(bytes(body))
    except ValueError:
        raise ModelCatalogError("not_json") from None
    return parsed


async def fetch_models(
    request: _Request, *, client_factory: ClientFactory | None = None
) -> tuple[str, ...]:
    """One bounded ``GET`` of *request*; the ids it lists. Raises :class:`ModelCatalogError`."""
    return parse_model_ids(await fetch_json(request, client_factory=client_factory))


async def fetch_chatgpt_models(
    request: _Request, account: str, *, client_factory: ClientFactory | None = None
) -> tuple[ChatGPTModel, ...]:
    """The signed-in account's listed models (PRD-268 section 6.5).

    The bearer token is obtained here, through the account's serialized refresh, and lives
    only in the request headers of this call, with the route's account headers (a device-code
    account's ``chatgpt-account-id``). Raises :class:`ModelCatalogError`.
    """
    from agenthicc.providers.chatgpt.credentials import ChatGPTCredentials
    from agenthicc.providers.chatgpt.errors import ChatGPTAuthError
    from agenthicc.providers.chatgpt.models import ModelListShapeError, parse_models
    from agenthicc.providers.chatgpt.policy import route_for
    from agenthicc.providers.chatgpt.state import store_for_home

    store = store_for_home(None)
    try:
        token = await ChatGPTCredentials(store, account).access_token()
        record = store.load(account)  # after the refresh: it may have rotated the ID token
        if record is None:
            raise ChatGPTAuthError("Not signed in to ChatGPT.", code="signed_out")
        account_headers = route_for(account).headers(record.id_token)
    except ChatGPTAuthError:
        raise ModelCatalogError("not_signed_in") from None
    authorised = _Request(
        url=request.url,
        headers={"Authorization": f"Bearer {token}", **account_headers},
        params=request.params,
    )
    payload = await fetch_json(authorised, client_factory=client_factory)
    try:
        models = parse_models(payload)
    except ModelListShapeError as exc:
        failure: FailureClass = "no_list" if exc.failure == "no_list" else "no_models"
        raise ModelCatalogError(failure) from None
    if len(models) > MAX_MODELS_PER_ENDPOINT:
        raise ModelCatalogError("too_many")
    return models


async def list_chatgpt_models(
    account: str, *, client_factory: ClientFactory | None = None
) -> tuple[ChatGPTModel, ...]:
    """The signed-in account's listed models, for a caller with no configuration (``provider login``).

    The endpoint is the account kind's own (:func:`agenthicc.providers.chatgpt.policy.route_for`).
    """
    return await fetch_chatgpt_models(
        _chatgpt_request(account), account, client_factory=client_factory
    )


# ── the cache ─────────────────────────────────────────────────────────────────


def _parse_cache(data: object) -> list[ModelCatalogEntry]:
    """Entries of a cache file; raises :class:`ValueError` on any malformed content."""
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        raise ValueError("unsupported model cache")
    raw_entries = data.get("entries")
    if not isinstance(raw_entries, list) or len(raw_entries) > MAX_CACHE_ENTRIES:
        raise ValueError("malformed model cache")
    entries: list[ModelCatalogEntry] = []
    for raw in raw_entries:
        if not isinstance(raw, dict):
            raise ValueError("malformed model cache entry")
        profile, provider = raw.get("profile"), raw.get("provider")
        host, models = raw.get("endpoint_host"), raw.get("models")
        fetched_at = raw.get("fetched_at")
        account = raw.get("account", "")
        if (
            not isinstance(profile, str)
            or not isinstance(provider, str)
            or not isinstance(host, str)
            or not isinstance(models, list)
            or len(models) > MAX_MODELS_PER_ENDPOINT
            or not all(isinstance(model, str) and _usable_id(model) for model in models)
            or not isinstance(fetched_at, (int, float))
            or isinstance(fetched_at, bool)
            or not isinstance(account, str)
        ):
            raise ValueError("malformed model cache entry")
        details: tuple[ChatGPTModel, ...] = ()
        if raw.get("details"):
            from agenthicc.providers.chatgpt.models import models_from_json

            details = models_from_json(raw["details"])
        entries.append(
            ModelCatalogEntry(
                profile=profile,
                provider=provider,
                endpoint_host=host,
                # Order is the server's (a ChatGPT list is not sorted); duplicates are dropped.
                models=tuple(dict.fromkeys(models)),
                fetched_at=float(fetched_at),
                account=account,
                details=details,
            )
        )
    return entries


class ModelCatalogCache:
    """Session memory in front of a 24-hour disk file (PRD-266 §6.2).

    Memory entries live for the process and are dropped when the endpoint's provider,
    host or credential source changes. A disk entry younger than
    :data:`MODEL_CACHE_TTL_S` is served without a request. Reading or writing the file
    can never raise: a file that cannot be read is ignored, flagged once through
    :meth:`take_unreadable`, and rebuilt by the next successful fetch.
    """

    def __init__(self, path: Path | None = None, *, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self._clock = clock
        self._memory: dict[str, tuple[ModelCatalogEntry, str]] = {}
        self._disk: dict[str, ModelCatalogEntry] | None = None
        self._unreadable = False

    @property
    def path(self) -> Path:
        if self._path is None:
            self._path = default_cache_path()
        return self._path

    def _read_disk(self) -> dict[str, ModelCatalogEntry]:
        try:
            path = self.path
            if not path.is_file():
                return {}
            if path.stat().st_size > MAX_CACHE_FILE_BYTES:
                raise ValueError("model cache too large")
            entries = _parse_cache(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            self._unreadable = True
            return {}
        return {entry.key: entry for entry in entries}

    def _disk_entries(self) -> dict[str, ModelCatalogEntry]:
        if self._disk is None:
            self._disk = self._read_disk()
        return self._disk

    def take_unreadable(self) -> bool:
        """Whether the disk file was unreadable since the last call (reported once)."""
        self._disk_entries()
        flagged, self._unreadable = self._unreadable, False
        return flagged

    def lookup(self, identity: EndpointIdentity) -> ModelCatalogEntry | None:
        """The usable entry for *identity*: this process's, else a disk entry under 24 hours."""
        held = self._memory.get(identity.key)
        if held is not None:
            entry, source = held
            if (
                entry.provider == identity.provider
                and entry.endpoint_host == identity.host
                and source == identity.credential_source
            ):
                return entry
            del self._memory[identity.key]
        stored = self._disk_entries().get(identity.key)
        if (
            stored is None
            or stored.provider != identity.provider
            or stored.endpoint_host != identity.host
            or not 0 <= self._clock() - stored.fetched_at < MODEL_CACHE_TTL_S
        ):
            return None
        self._memory[identity.key] = (stored, identity.credential_source)
        return stored

    def store(
        self,
        identity: EndpointIdentity,
        models: tuple[str, ...],
        details: tuple[ChatGPTModel, ...] = (),
    ) -> ModelCatalogEntry:
        """Remember a successful discovery in memory and on disk."""
        entry = ModelCatalogEntry(
            profile=identity.profile,
            provider=identity.provider,
            endpoint_host=identity.host,
            models=models,
            fetched_at=self._clock(),
            account=identity.account,
            details=details,
        )
        self._memory[identity.key] = (entry, identity.credential_source)
        # Merge with what another session wrote since this one read the file.
        merged = {**self._read_disk_quietly(), entry.key: entry}
        newest = sorted(merged.values(), key=lambda held: held.fetched_at, reverse=True)
        self._disk = {held.key: held for held in newest[:MAX_CACHE_ENTRIES]}
        self._write_disk()
        return entry

    def _read_disk_quietly(self) -> dict[str, ModelCatalogEntry]:
        flagged = self._unreadable
        entries = self._read_disk()
        self._unreadable = flagged  # a rebuild is not a second report
        return entries

    def _write_disk(self) -> None:
        from agenthicc.runners.process_lease import atomic_replace

        def entry_json(entry: ModelCatalogEntry) -> dict[str, object]:
            row: dict[str, object] = {
                "profile": entry.profile,
                "provider": entry.provider,
                "endpoint_host": entry.endpoint_host,
                "models": list(entry.models),
                "fetched_at": entry.fetched_at,
            }
            if entry.account:
                # Only a ChatGPT plan entry carries these: the account's client id and the
                # display names and reasoning levels (no token, no email).
                from agenthicc.providers.chatgpt.models import model_to_json

                row["account"] = entry.account
                row["details"] = [model_to_json(model) for model in entry.details]
            return row

        payload = {
            "version": CACHE_VERSION,
            "entries": [entry_json(entry) for entry in (self._disk or {}).values()],
        }
        try:
            atomic_replace(
                self.path,
                (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
                prefix=".model-catalog-",
            )
        except OSError:
            pass  # a cache that cannot be written is only slower, never wrong

    def rows(self) -> list[CacheRow]:
        """Every cached endpoint, for ``/model cache``: ages and counts, no credentials."""
        now = self._clock()
        held = {**self._disk_entries(), **{key: pair[0] for key, pair in self._memory.items()}}
        return [
            CacheRow(
                label=(
                    f"chatgpt (...{entry.account[-6:]})"
                    if entry.account
                    else entry.profile or f"{entry.provider} (execution)"
                ),
                provider=entry.provider,
                host=entry.endpoint_host,
                count=len(entry.models),
                age_s=max(0.0, now - entry.fetched_at),
            )
            for _key, entry in sorted(held.items())
        ]


# ── the session service ───────────────────────────────────────────────────────

Scheduler = Callable[[Coroutine[object, object, None]], object]


def _age_text(seconds: float) -> str:
    if seconds < 90:
        return f"{int(seconds)}s"
    if seconds < 90 * 60:
        return f"{int(seconds // 60)}m"
    if seconds < 36 * 3600:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


class ModelCatalog:
    """The session's view of what each endpoint serves.

    The composer calls :meth:`completions`, which reads caches and schedules a fetch
    when an endpoint is cold; it never touches the network or the event loop's time. A
    fetch is one request per endpoint (concurrent callers share it), and a failure is
    remembered for the session, so typing never retries; ``/model refresh`` does.
    """

    def __init__(
        self,
        config: AgenthiccConfig,
        *,
        cache: ModelCatalogCache | None = None,
        client_factory: ClientFactory | None = None,
    ) -> None:
        self._config = config
        self._cache = cache or ModelCatalogCache()
        self._client_factory = client_factory
        self._inflight: dict[str, asyncio.Future[tuple[str, ...]]] = {}
        self._failed: dict[str, ModelCatalogError] = {}
        self._noted: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._notify: Callable[[str], None] | None = None
        self._on_updated: Callable[[], None] | None = None
        self._schedule: Scheduler | None = None

    def bind(
        self,
        *,
        notify: Callable[[str], None] | None = None,
        on_updated: Callable[[], None] | None = None,
        schedule: Scheduler | None = None,
    ) -> None:
        """Late-bind the session's surfaces: a notice, a picker refresh, a task owner."""
        self._notify = notify if notify is not None else self._notify
        self._on_updated = on_updated if on_updated is not None else self._on_updated
        self._schedule = schedule if schedule is not None else self._schedule

    @property
    def cache(self) -> ModelCatalogCache:
        return self._cache

    # -- scopes ----------------------------------------------------------------

    def endpoints(self) -> list[str]:
        """Every endpoint discovery can reach: saved profiles, then ``@execution``."""
        names = sorted(
            name
            for name, profile in self._config.providers.items()
            if profile.provider != "chatgpt"
        )
        listed = [*names, EXECUTION_KEY] if execution_scope(self._config) is not None else names
        if credential_state(self._config, "chatgpt", "", os.environ).usable:
            listed = [*listed, CHATGPT_KEY]
        return listed

    def scope_names(self) -> list[str]:
        """What ``/model`` completes first: the providers, then the saved profiles."""
        from agenthicc.config import SUPPORTED_PROVIDERS

        return [*SUPPORTED_PROVIDERS, *sorted(self._config.providers)]

    # -- lookups (no I/O beyond one small file read) -----------------------------

    def cached(self, endpoint: str) -> tuple[str, ...] | None:
        """The usable ids for *endpoint*, or ``None`` when nothing usable is cached."""
        try:
            identity, _request = resolve_endpoint(self._config, endpoint)
        except ModelCatalogError:
            return None
        entry = self._cache.lookup(identity)
        return None if entry is None else entry.models

    def serving(self, model_id: str) -> list[str]:
        """Endpoints whose cached list contains *model_id* (profile names, or ``@execution``)."""
        return [name for name in self.endpoints() if model_id in (self.cached(name) or ())]

    def label(self, endpoint: str) -> str:
        """The name shown for *endpoint*: the profile, or its provider for ``@execution``."""
        if endpoint == CHATGPT_KEY:
            return "chatgpt"
        return self._config.execution.provider if endpoint == EXECUTION_KEY else endpoint

    def host(self, endpoint: str) -> str:
        """The host *endpoint* is served from, so profiles serving one id can be told apart."""
        try:
            identity, _request = resolve_endpoint(self._config, endpoint)
        except ModelCatalogError:
            return ""
        return identity.host

    def completions(self, prefix: str) -> list[str]:
        """Argument strings for ``/model <prefix>``; never raises, never waits.

        Providers and profiles first. Once the first word is a scope, the model ids its
        endpoint serves, as ``SCOPE MODEL`` so accepting one writes a complete command.
        An endpoint with nothing cached yet is fetched in the background and the open
        picker is refreshed when it arrives.
        """
        try:
            return self._completions(prefix)
        except Exception:  # noqa: BLE001 - a completion must never break the input loop
            return []

    def _completions(self, prefix: str) -> list[str]:
        words = [word for word in prefix.split() if not word.startswith("--")]
        if len(words) > 2:
            return []
        typed = words[0] if words else ""
        spaced = len(words) == 2
        fragment = words[1].casefold() if spaced else ""
        scopes = self.scope_names()
        if not spaced:
            rows = [name for name in scopes if name.casefold().startswith(typed.casefold())]
            exact = next((name for name in scopes if name.casefold() == typed.casefold()), None)
            if exact is None:
                return rows[:MAX_COMPLETION_ROWS]
            scope = exact
        else:
            scope = typed
            rows = []
        resolved = resolve_scope(self._config, scope)
        endpoint = scope_endpoint(self._config, scope)
        if resolved is None or endpoint is None:
            return rows[:MAX_COMPLETION_ROWS]
        shown = resolved[1] or resolved[0]
        models = self.cached(endpoint)
        if models is None:
            self.warm(endpoint)
            return rows[:MAX_COMPLETION_ROWS]
        wanted = [model for model in models if fragment in model.casefold()]
        return [*rows, *(f"{shown} {model}" for model in wanted)][:MAX_COMPLETION_ROWS]

    # -- fetching ---------------------------------------------------------------

    def warm(self, endpoint: str) -> None:
        """Start one background fetch for *endpoint* unless it is cached, running or failed."""
        if endpoint in self._inflight or endpoint in self._failed:
            return
        if self.cached(endpoint) is not None:
            return
        coro = self._warm(endpoint)
        try:
            if self._schedule is not None:
                self._schedule(coro)
                return
            task = asyncio.get_running_loop().create_task(coro, name="model-catalog")
        except RuntimeError:
            coro.close()  # no event loop (a synchronous caller): static catalogue only
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _warm(self, endpoint: str) -> None:
        try:
            await self.ensure(endpoint)
        except ModelCatalogError:
            pass  # already noted, and remembered so typing does not retry
        finally:
            self._updated()

    async def ensure(self, endpoint: str, *, force: bool = False) -> tuple[str, ...]:
        """The ids for *endpoint*, fetching when nothing usable is cached (or *force*).

        Concurrent callers share one request. Raises :class:`ModelCatalogError`; the
        failure is noted once per endpoint and remembered until :meth:`refresh`.
        """
        if not force:
            known = self.cached(endpoint)
            if known is not None:
                return known
            failure = self._failed.get(endpoint)
            if failure is not None:
                raise failure
        shared = self._inflight.get(endpoint)
        if shared is None:
            shared = asyncio.ensure_future(self._fetch(endpoint))
            self._inflight[endpoint] = shared

            def _finished(done: asyncio.Future[tuple[str, ...]]) -> None:
                self._inflight.pop(endpoint, None)
                if not done.cancelled():
                    done.exception()  # a waiter that was cancelled must not leave this unread

            shared.add_done_callback(_finished)
        return await asyncio.shield(shared)

    async def refresh(self, endpoint: str) -> tuple[str, ...]:
        """Fetch *endpoint* now whatever is cached; a failure keeps the last good list."""
        self._failed.pop(endpoint, None)
        return await self.ensure(endpoint, force=True)

    async def _fetch(self, endpoint: str) -> tuple[str, ...]:
        try:
            identity, request = resolve_endpoint(self._config, endpoint)
            if self._cache.take_unreadable():
                self._say(
                    f"Models for {identity.label}: the model cache could not be read; fetching."
                )
            if identity.provider == "chatgpt":
                listed = await fetch_chatgpt_models(
                    request, identity.account, client_factory=self._client_factory
                )
                models = tuple(model.slug for model in listed)
                details = listed
            else:
                models = await fetch_models(request, client_factory=self._client_factory)
                details = ()
        except ModelCatalogError as error:
            self._failed[endpoint] = error
            self._note(endpoint, error)
            raise
        self._failed.pop(endpoint, None)
        self._cache.store(identity, models, details)
        return models

    def details(self, endpoint: str) -> tuple[ChatGPTModel, ...]:
        """The cached display names and reasoning levels of *endpoint* (ChatGPT only)."""
        try:
            identity, _request = resolve_endpoint(self._config, endpoint)
        except ModelCatalogError:
            return ()
        entry = self._cache.lookup(identity)
        return () if entry is None else entry.details

    async def resolve_serving(self, model_id: str) -> list[str]:
        """Endpoints that serve *model_id*, discovering the ones not yet known.

        Concurrent, one request per cold endpoint; an endpoint that fails is noted and
        simply does not serve the id.
        """
        await asyncio.gather(
            *(self.ensure(name) for name in self.endpoints()), return_exceptions=True
        )
        return self.serving(model_id)

    # -- notes and reports -------------------------------------------------------

    def _say(self, text: str) -> None:
        if self._notify is not None:
            self._notify(text[:MAX_NOTE_CHARS])

    def _note(self, endpoint: str, error: ModelCatalogError) -> None:
        """The one degradation note per endpoint per session (PRD-266 FR-9)."""
        if endpoint in self._noted:
            return
        self._noted.add(endpoint)
        name = self.label(endpoint)
        self._say(f"Models for {name}: {error.text}; using the built-in list.")

    def mark_noted(self, endpoint: str) -> None:
        """Count a failure the operator was told about directly (``/model refresh``)."""
        self._noted.add(endpoint)

    def _updated(self) -> None:
        if self._on_updated is not None:
            try:
                self._on_updated()
            except Exception:  # noqa: BLE001 - a picker refresh must not fail a fetch
                pass

    def report(self) -> list[str]:
        """Lines for ``/model cache``: endpoint, provider, host, count and age."""
        rows = self._cache.rows()
        if not rows:
            return ["No model lists cached yet."]
        return [
            f"{row.label}  {row.provider}  {row.host or '-'}  {row.count} models  "
            f"fetched {_age_text(row.age_s)} ago"
            for row in rows
        ]

    def close(self) -> None:
        """Cancel the fetches this catalog started itself."""
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
