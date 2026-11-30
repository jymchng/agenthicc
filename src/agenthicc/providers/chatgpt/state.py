"""What the local ChatGPT record says about this machine's sign-in (PRD-268 section 6.5).

A pure read of the credential store: no request is sent and no token leaves the record.
Pre-flight, ``/model`` and ``provider status`` ask this one function, so they cannot
disagree. The four states are the PRD's: ``signed_out``, ``signed_in``,
``plan_usage_disabled`` and ``reauthentication_required``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from agenthicc.providers.chatgpt.errors import ChatGPTStoreError
from agenthicc.providers.chatgpt.store import ChatGPTStore, default_root

__all__ = [
    "LOGIN_COMMAND",
    "ChatGPTSignIn",
    "ChatGPTStatus",
    "background_consent_granted",
    "chatgpt_status",
    "store_for_home",
]

#: The command that signs in, grants background consent and clears every non-signed-in state.
LOGIN_COMMAND = "agenthicc provider login chatgpt"


class ChatGPTSignIn(StrEnum):
    SIGNED_OUT = "signed_out"
    SIGNED_IN = "signed_in"
    PLAN_USAGE_DISABLED = "plan_usage_disabled"
    REAUTHENTICATION_REQUIRED = "reauthentication_required"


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
    return ChatGPTStatus(ChatGPTSignIn.SIGNED_IN, client_id, email, consent)


def background_consent_granted(store: ChatGPTStore) -> bool:
    """Whether the user allowed background use of the plan at sign-in (PRD-268 D-7).

    Defaults to ``False``: no record, a signed-out record and an unreadable record all
    answer no.
    """
    status = chatgpt_status(store)
    return status.usable and status.background_consent
