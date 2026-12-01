"""Plain-sentence announcements for screen readers (AGX-13).

With ``[ui] screen_reader = true`` the live block does not animate, and every
change a sighted user would notice in it — the agent starting or finishing,
a tool running, a provider request being retried, a prompt waiting for
approval, a notification, a status-line notice ("Done: Copied", TUX-08), a
mode switch — is also printed once, as a sentence, in the scroll buffer, where
a screen reader reads it in order.
Announcements are presentation only: they are not written to the session's
event log.

Between turns the status line is announced as sentences too ("Idle. Opus 4.8.
Context 12 percent."), and again only when it changes (TUX-02). While a turn
runs the state sentences above say what is happening instead.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from agenthicc.tui.conversation_store import AgentState

if TYPE_CHECKING:
    from agenthicc.tui.conversation_store import AppState
    from agenthicc.tui.workspace.appender import ScrollBufferAppender

__all__ = ["Announcer"]

_STATE_SENTENCES = {
    AgentState.THINKING: "Thinking.",
    AgentState.RECOVERING: "Recovering from a tool error.",
    AgentState.COMPLETE: "Done.",
    AgentState.ERROR: "The turn failed.",
}


class Announcer:
    """Say each visible state change once in the scroll buffer."""

    def __init__(self, app_state: AppState, appender: ScrollBufferAppender) -> None:
        self._state = app_state
        self._appender = appender
        self._unsubscribe: list[Callable[[], None]] = []
        self._last: dict[str, str] = {}

    def start(self) -> None:
        conv = self._state.conversation
        for signal, handler in (
            (conv.agent_state, self._on_agent_state),
            (conv.active_tool, self._on_agent_state),
            (self._state.pending_approval, self._on_approval),
            (conv.notification, self._on_notification),
            (conv.compaction_active, self._on_compaction),
            (conv.retry, self._on_retry),
            (conv.handoff_pending, self._on_handoff_pending),
            (conv.transient_notice, self._on_transient_notice),
            (self._state.active_mode, self._on_mode),
            (conv.agent_state, self._on_status),
            (conv.model_name, self._on_status),
            (conv.context_tokens, self._on_status),
            (conv.context_window, self._on_status),
            (conv.background_needs_you, self._on_status),
            (self._state.pending_approval, self._on_status),
        ):
            self._unsubscribe.append(signal.subscribe(handler))
        self._on_status()

    def stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()

    def _say(self, topic: str, sentence: str) -> None:
        if self._last.get(topic) == sentence:
            return
        self._last[topic] = sentence
        if sentence:
            self._appender.announce(sentence)

    def _on_agent_state(self) -> None:
        conv = self._state.conversation
        state = conv.agent_state()
        if state is AgentState.RUNNING:
            tool = conv.active_tool()
            self._say("agent", f"Running {tool}." if tool else "Running a tool.")
            return
        self._say("agent", _STATE_SENTENCES.get(state, ""))

    def _on_approval(self) -> None:
        pending = self._state.pending_approval()
        if pending is None:
            self._say("approval", "")
            return
        # The dialog's own title, summary, reason and option count (TUX-07).
        from agenthicc.tui.workspace.overlays.approval_body import request_announcement

        self._say("approval", request_announcement(pending))

    def _on_compaction(self) -> None:
        # The result is a notice row, which a screen reader reads as "Done: ...".
        active = self._state.conversation.compaction_active()
        self._say("compaction", "Refreshing context." if active else "")

    def _on_retry(self) -> None:
        # Once per attempt: the countdown changes the notice, not the sentence.
        # The outcome is a notice row in the transcript ("Note: ... recovered").
        notice = self._state.conversation.retry()
        if notice is None:
            self._say("retry", "")
            return
        from agenthicc.tui.retry_episode import retry_announcement

        self._say("retry", retry_announcement(notice))

    def _on_handoff_pending(self) -> None:
        pending = self._state.conversation.handoff_pending()
        self._say("handoff", "Backgrounding after the tool call ends." if pending else "")

    def _on_notification(self) -> None:
        # A line drawn for a notify() notice is spoken by _on_transient_notice.
        self._say("notification", self._state.conversation.notification_to_announce())

    def _on_status(self) -> None:
        """Say the status line between turns, once per change (TUX-02)."""
        conv = self._state.conversation
        if conv.is_running() or self._state.pending_approval() is not None:
            return
        from agenthicc.tui.workspace.components import status_sentence

        self._say("status", status_sentence(self._state))

    def _on_transient_notice(self) -> None:
        # The severity is spoken as a word ("Error:"), never left to a glyph.
        notice = self._state.conversation.transient_notice()
        self._say("notice", replace(notice, words=True).plain() if notice is not None else "")

    def _on_mode(self) -> None:
        self._say("mode", f"{self._state.active_mode().name} mode.")
