"""What the local ChatGPT record says about this machine's sign-in (PRD-268 section 6.5).

A pure read of the credential store: no request is sent and no token leaves the record.
Pre-flight, ``/model`` and ``provider status`` ask this one function, so they cannot
disagree. The four states are the PRD's: ``signed_out``, ``signed_in``,
``plan_usage_disabled`` and ``reauthentication_required``; a fifth,
``inference_not_wired``, is a device-code sign-in (Codex's client) while no inference route
exists for its token (:mod:`agenthicc.providers.chatgpt.gate`). It is never usable.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from agenthicc.providers.chatgpt import gate
from agenthicc.providers.chatgpt.errors import ChatGPTStoreError
from agenthicc.providers.chatgpt.oauth import is_device_client
from agenthicc.providers.chatgpt.store import ChatGPTStore, default_root

__all__ = [
    "DEVICE_LOGIN_COMMAND",
    "LOGIN_COMMAND",
    "ChatGPTSignIn",
    "ChatGPTStatus",
    "background_consent_granted",
    "chatgpt_status",
    "login_command",
    "store_for_home",
]

#: The command that signs in, grants background consent and clears every non-signed-in state.
LOGIN_COMMAND = "agenthicc provider login chatgpt"
#: The same for an account that signed in with the device-code flow (no browser needed).
DEVICE_LOGIN_COMMAND = "agenthicc provider login chatgpt --device-code"


def login_command(client_id: str) -> str:
    """The command that signs in again to the account *client_id* (device-code or loopback)."""
    return DEVICE_LOGIN_COMMAND if is_device_client(client_id) else LOGIN_COMMAND


class ChatGPTSignIn(StrEnum):
    SIGNED_OUT = "signed_out"
    SIGNED_IN = "signed_in"
    PLAN_USAGE_DISABLED = "plan_usage_disabled"
    REAUTHENTICATION_REQUIRED = "reauthentication_required"
    #: A device-code sign-in whose token has no inference route yet (fail closed).
    INFERENCE_NOT_WIRED = "inference_not_wired"


@dataclass(frozen=True, slots=True)
class ChatGPTStatus:
    """The sign-in state and the non-secret facts of the active account."""

    state: ChatGPTSignIn
    #: The account's issued client id; empty when signed out.
    client_id: str = ""
    email: str = ""
    background_consent: bool = False
    #: Why re-authentication is needed (an OpenAI error code, or ``unreadable``).
    reason: str = ""

    @property
    def usable(self) -> bool:
        return self.state is ChatGPTSignIn.SIGNED_IN

    @property
    def login_command(self) -> str:
        """The command that fixes a state other than signed in (for this account's flow)."""
        return login_command(self.client_id)

    @property
    def device_code(self) -> bool:
        """Whether the active account signed in with the device-code flow."""
        return is_device_client(self.client_id)

    @property
    def account_label(self) -> str:
        """The email, else the client id's tail; never a token."""
        return self.email or (f"...{self.client_id[-6:]}" if self.client_id else "")


def store_for_home(home: Path | None) -> ChatGPTStore:
    """The store under *home* (``~`` when ``None``)."""
    if home is None:
        return ChatGPTStore(default_root())
    return ChatGPTStore(home / ".agenthicc" / "providers" / "chatgpt")


def chatgpt_status(store: ChatGPTStore) -> ChatGPTStatus:
    """The active account's state. An unreadable record is never read as "signed out"."""
    try:
        record = store.load_active()
    except ChatGPTStoreError:
        return ChatGPTStatus(ChatGPTSignIn.REAUTHENTICATION_REQUIRED, reason="unreadable")
    if record is None:
        return ChatGPTStatus(ChatGPTSignIn.SIGNED_OUT)
    client_id, email, consent = record.client_id, record.email, record.background_consent
    if not record.has_tokens:
        if record.reauthentication_reason:
            return ChatGPTStatus(
                ChatGPTSignIn.REAUTHENTICATION_REQUIRED,
                client_id,
                email,
                consent,
                record.reauthentication_reason,
            )
        return ChatGPTStatus(ChatGPTSignIn.SIGNED_OUT, client_id, email, consent)
    if not record.plan_usage_enabled:
        return ChatGPTStatus(ChatGPTSignIn.PLAN_USAGE_DISABLED, client_id, email, consent)
    if record.is_device_code and not gate.DEVICE_CODE_INFERENCE_WIRED:
        return ChatGPTStatus(
            ChatGPTSignIn.INFERENCE_NOT_WIRED,
            client_id,
            email,
            consent,
            gate.DEVICE_CODE_INFERENCE_REFUSAL,
        )
    return ChatGPTStatus(ChatGPTSignIn.SIGNED_IN, client_id, email, consent)


def background_consent_granted(store: ChatGPTStore) -> bool:
    """Whether the user allowed background use of the plan at sign-in (PRD-268 D-7).

    Defaults to ``False``: no record, a signed-out record and an unreadable record all
    answer no.
    """
    status = chatgpt_status(store)
    return status.usable and status.background_consent
