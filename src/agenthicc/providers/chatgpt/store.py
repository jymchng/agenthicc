"""The local ChatGPT plan credential store (PRD-268 section 6.3, FR-2).

Layout, always under the user's own directory and never under a workspace root::

    ~/.agenthicc/providers/chatgpt/
        host.json                   {"ext_agent_host_id": "urn:uuid:..."}, one per installation
        accounts/<client_id>.json   the credential record, 0600, replaced atomically
        accounts/<client_id>.lock   the InterProcessLock target for refresh
        active                      the client_id this machine uses by default

A record is bound to the issued ``client_id`` that produced its tokens; one
registration's client id is never paired with another's tokens. Writes are
atomic and fsynced (``atomic_replace``), so a reader sees the old record or the
new one, never a torn file. No keyring is used (PRD-268 D-5).

Tokens are secrets: the record's ``repr`` omits them, and nothing in this module
logs a record.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from agenthicc.providers.chatgpt.errors import (
    ChatGPTPersistError,
    ChatGPTStoreError,
)
from agenthicc.providers.chatgpt.oauth import is_device_client

if TYPE_CHECKING:
    from agenthicc.runners.process_lease import InterProcessLock

__all__ = [
    "ChatGPTRecord",
    "ChatGPTStore",
    "default_root",
    "valid_client_id",
]

#: An issued client id becomes a file name, so it is validated before any path is built.
_CLIENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}")
#: Only a read at most this large is parsed.
_MAX_RECORD_BYTES = 256 * 1024
_HOST_ID_PREFIX: Final = "urn:uuid:"


def valid_client_id(value: str) -> bool:
    """Whether *value* is safe to use as an account file name."""
    return _CLIENT_ID.fullmatch(value) is not None and ".." not in value


def default_root() -> Path:
    """``~/.agenthicc/providers/chatgpt``, resolved when called."""
    return Path.home() / ".agenthicc" / "providers" / "chatgpt"


@dataclass(frozen=True, slots=True)
class ChatGPTRecord:
    """One account's credential record: OpenAI's flat fields plus agenthicc's.

    A device-code record (Codex's client; :attr:`is_device_code`) has the same fields: its
    ``subject`` and ``email`` are the verified ID token's, its ``scopes`` are whatever the
    token response named (often none), ``earliest_refresh_at`` is always ``None`` and
    ``plan_usage_enabled`` is true.

    ``saved_at`` and ``expires_in`` give the access token's expiry. ``earliest_refresh_at``
    is OpenAI's token field of that name (epoch seconds here); its semantics are an open
    question in the PRD (Q4). The last four fields belong to agenthicc:

    * ``background_consent`` - the user's answer at login (PRD-268 D-7), default no;
    * ``plan_usage_enabled`` - false when the grant lacked ``chatgpt.tokens.use.direct``;
    * ``reauthentication_reason`` - the OpenAI error code that cleared the tokens after a
      terminal refresh failure, empty otherwise. It tells ``reauthentication_required`` apart
      from ``signed_out`` (a logout, or a registration whose exchange never finished).
    """

    email: str
    issuer: str
    subject: str
    client_id: str
    ext_agent_host_id: str
    id_token: str = field(repr=False)
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    token_type: str
    expires_in: int
    scopes: tuple[str, ...]
    saved_at: float
    earliest_refresh_at: float | None = None
    background_consent: bool = False
    plan_usage_enabled: bool = True
    reauthentication_reason: str = ""

    @property
    def expires_at(self) -> float:
        """When the access token stops being valid, in epoch seconds."""
        return self.saved_at + self.expires_in

    @property
    def is_device_code(self) -> bool:
        """Whether this record came from the device-code sign-in (Codex's public client).

        Decided by ``client_id`` alone, deliberately not by a stored field: the record file
        is named by its client id and ``load`` checks the two agree, the refresh request must
        name the client anyway, and records written before this sign-in existed have no such
        field. A separate flag could contradict the client id (a device flag on a SIWC
        registration) and would need a migration; the client id cannot. A SIWC client id is
        issued by OpenAI at registration and is not Codex's.
        """
        return is_device_client(self.client_id)

    @property
    def has_tokens(self) -> bool:
        """Whether the record holds a usable refresh token."""
        return bool(self.refresh_token)

    def cleared(self, *, keep_id_token: bool, reason: str = "") -> ChatGPTRecord:
        """The same registration and identity with the tokens removed.

        ``keep_id_token`` keeps the ID token, which a later sign-in sends as
        ``id_token_hint``; a logout drops all three tokens.
        """
        return replace(
            self,
            id_token=self.id_token if keep_id_token else "",
            access_token="",
            refresh_token="",
            expires_in=0,
            earliest_refresh_at=None,
            reauthentication_reason=reason,
        )

    def to_json(self) -> dict[str, object]:
        """The flat JSON object written to disk."""
        return {
            "email": self.email,
            "issuer": self.issuer,
            "subject": self.subject,
            "client_id": self.client_id,
            "ext_agent_host_id": self.ext_agent_host_id,
            "id_token": self.id_token,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "token_type": self.token_type,
            "expires_in": self.expires_in,
            "scopes": list(self.scopes),
            "saved_at": self.saved_at,
            "earliest_refresh_at": self.earliest_refresh_at,
            "background_consent": self.background_consent,
            "plan_usage_enabled": self.plan_usage_enabled,
            "reauthentication_reason": self.reauthentication_reason,
        }

    @classmethod
    def from_json(cls, data: object) -> ChatGPTRecord:
        """Parse a record, raising :class:`ChatGPTStoreError` when it is malformed."""
        if not isinstance(data, dict):
            raise ChatGPTStoreError("The ChatGPT credential record is not a JSON object.")
        raw: dict[str, object] = {str(key): value for key, value in data.items()}

        def text(name: str) -> str:
            value = raw.get(name)
            if not isinstance(value, str):
                raise ChatGPTStoreError(f"The ChatGPT credential record has no valid {name}.")
            return value

        def number(name: str) -> float:
            value = raw.get(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ChatGPTStoreError(f"The ChatGPT credential record has no valid {name}.")
            return float(value)

        def flag(name: str, default: bool) -> bool:
            value = raw.get(name, default)
            if not isinstance(value, bool):
                raise ChatGPTStoreError(f"The ChatGPT credential record has no valid {name}.")
            return value

        scopes = raw.get("scopes")
        if not isinstance(scopes, list) or not all(isinstance(item, str) for item in scopes):
            raise ChatGPTStoreError("The ChatGPT credential record has no valid scopes.")
        earliest = raw.get("earliest_refresh_at")
        if earliest is not None and (
            isinstance(earliest, bool) or not isinstance(earliest, (int, float))
        ):
            raise ChatGPTStoreError(
                "The ChatGPT credential record has no valid earliest_refresh_at."
            )
        client_id = text("client_id")
        if not valid_client_id(client_id):
            raise ChatGPTStoreError("The ChatGPT credential record has an invalid client_id.")
        return cls(
            email=text("email"),
            issuer=text("issuer"),
            subject=text("subject"),
            client_id=client_id,
            ext_agent_host_id=text("ext_agent_host_id"),
            id_token=text("id_token"),
            access_token=text("access_token"),
            refresh_token=text("refresh_token"),
            token_type=text("token_type"),
            expires_in=int(number("expires_in")),
            scopes=tuple(str(item) for item in scopes),
            saved_at=number("saved_at"),
            earliest_refresh_at=None if earliest is None else float(earliest),
            background_consent=flag("background_consent", False),
            plan_usage_enabled=flag("plan_usage_enabled", True),
            reauthentication_reason=text("reauthentication_reason"),
        )


class ChatGPTStore:
    """Reads and writes the credential files under one root directory."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root if root is not None else default_root()

    # -- paths ---------------------------------------------------------------

    @property
    def host_path(self) -> Path:
        return self.root / "host.json"

    @property
    def accounts_dir(self) -> Path:
        return self.root / "accounts"

    @property
    def active_path(self) -> Path:
        return self.root / "active"

    def record_path(self, client_id: str) -> Path:
        """The record file of *client_id*; the id is validated before a path is built."""
        if not valid_client_id(client_id):
            raise ChatGPTStoreError("The ChatGPT client id is not valid.")
        return self.accounts_dir / f"{client_id}.json"

    def lock_path(self, client_id: str) -> Path:
        if not valid_client_id(client_id):
            raise ChatGPTStoreError("The ChatGPT client id is not valid.")
        return self.accounts_dir / f"{client_id}.lock"

    # -- directories ---------------------------------------------------------

    def _ensure_directories(self) -> None:
        for directory in (self.root, self.accounts_dir):
            directory.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass  # Windows: the user profile's access controls apply.

    # -- host id -------------------------------------------------------------

    def host_id(self) -> str:
        """The persistent ``ext_agent_host_id``, created once per installation."""
        from agenthicc.runners.process_lease import atomic_publish

        existing = self._read_host_id()
        if existing is not None:
            return existing
        self._ensure_directories()
        candidate = f"{_HOST_ID_PREFIX}{uuid.uuid4()}"
        payload = json.dumps({"ext_agent_host_id": candidate}).encode("utf-8")
        try:
            atomic_publish(self.host_path, payload, prefix=".host-")
        except FileExistsError:
            pass  # another process created it first; read theirs
        except OSError as exc:
            raise ChatGPTPersistError(f"Cannot write the ChatGPT host id: {exc.strerror}.") from exc
        stored = self._read_host_id()
        if stored is None:
            raise ChatGPTStoreError("The ChatGPT host id could not be read back.")
        return stored

    def _read_host_id(self) -> str | None:
        try:
            raw = self.host_path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ChatGPTStoreError(f"Cannot read the ChatGPT host id: {exc.strerror}.") from exc
        try:
            data = json.loads(raw)
            value = data["ext_agent_host_id"]
            if not isinstance(value, str) or not value.startswith(_HOST_ID_PREFIX):
                raise ValueError(value)
            uuid.UUID(value[len(_HOST_ID_PREFIX) :])
        except (ValueError, KeyError, TypeError) as exc:
            raise ChatGPTStoreError("The ChatGPT host id file is malformed.") from exc
        return value

    # -- records -------------------------------------------------------------

    def load(self, client_id: str) -> ChatGPTRecord | None:
        """The record of *client_id*, ``None`` when there is none.

        Raises :class:`ChatGPTStoreError` for a file that exists but cannot be
        read or parsed: an unreadable record never degrades to "signed out".
        """
        path = self.record_path(client_id)
        try:
            with path.open("rb") as handle:
                raw = handle.read(_MAX_RECORD_BYTES + 1)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ChatGPTStoreError(
                f"Cannot read the ChatGPT credential record: {exc.strerror}."
            ) from exc
        if len(raw) > _MAX_RECORD_BYTES:
            raise ChatGPTStoreError("The ChatGPT credential record is too large.")
        try:
            data: object = json.loads(raw)
        except ValueError as exc:
            raise ChatGPTStoreError("The ChatGPT credential record is not valid JSON.") from exc
        record = ChatGPTRecord.from_json(data)
        if record.client_id != client_id:
            raise ChatGPTStoreError("The ChatGPT credential record belongs to another client id.")
        return record

    def save(self, record: ChatGPTRecord) -> None:
        """Replace the record of ``record.client_id`` atomically, owner-only."""
        from agenthicc.runners.process_lease import atomic_replace

        path = self.record_path(record.client_id)
        self._ensure_directories()
        encoded = json.dumps(record.to_json(), indent=2, sort_keys=True).encode("utf-8")
        try:
            atomic_replace(path, encoded, prefix=f".{record.client_id}-")
        except OSError as exc:
            raise ChatGPTPersistError(
                f"Cannot write the ChatGPT credential record: {exc.strerror}."
            ) from exc

    def client_ids(self) -> tuple[str, ...]:
        """Every client id that has a record, sorted."""
        try:
            names = sorted(path.name for path in self.accounts_dir.glob("*.json"))
        except OSError:
            return ()
        return tuple(name[: -len(".json")] for name in names if valid_client_id(name[:-5]))

    # -- the active account --------------------------------------------------

    def active_client_id(self) -> str | None:
        """The client id this machine uses by default, ``None`` when none is set."""
        try:
            value = self.active_path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError) as exc:
            raise ChatGPTStoreError("Cannot read the active ChatGPT account.") from exc
        return value if valid_client_id(value) else None

    def set_active(self, client_id: str) -> None:
        from agenthicc.runners.process_lease import atomic_replace

        if not valid_client_id(client_id):
            raise ChatGPTStoreError("The ChatGPT client id is not valid.")
        self._ensure_directories()
        try:
            atomic_replace(self.active_path, client_id.encode("utf-8"), prefix=".active-")
        except OSError as exc:
            raise ChatGPTPersistError(
                f"Cannot write the active ChatGPT account: {exc.strerror}."
            ) from exc

    def load_active(self) -> ChatGPTRecord | None:
        """The active account's record, or ``None`` when there is no active account."""
        client_id = self.active_client_id()
        return None if client_id is None else self.load(client_id)

    # -- locking -------------------------------------------------------------

    def lock(self, client_id: str, *, blocking: bool = True) -> InterProcessLock:
        """The cross-process lock that serializes a refresh of *client_id*."""
        from agenthicc.runners.process_lease import InterProcessLock

        self._ensure_directories()
        return InterProcessLock(self.lock_path(client_id), blocking=blocking)
