"""Fixtures for the UXR-03 tests: a transport that writes an answer slowly, and a turn to run it.

``ScriptedStreamTransport`` is a ``MockTransport`` whose streamed completion
yields its text deltas with a pause before each one, then (unless told to fail)
ends the message. ``run_streaming_turn`` runs the real agent-turn runner on it
into a real :class:`ConversationStore`, so the tests see what the user's
session would: the store's signals, its events, and what the appender prints.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from collections.abc import Callable, AsyncIterator
from unittest.mock import MagicMock

from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._memory import ShortTermMemory
from lauren_ai._signals import SignalBus
from lauren_ai._transport import CompletionChunk, TokenUsage
from lauren_ai._transport._mock import MockTransport

from agenthicc.config import AgenthiccConfig
from agenthicc.kernel import EventProcessor
from agenthicc.runners.agent_turn import _run_agent_turn
from agenthicc.tui.conversation_store import AppState as TUIAppState

__all__ = [
    "ScriptedStreamTransport",
    "paragraph",
    "paragraphs",
    "run_streaming_turn",
]


def paragraph(index: int) -> str:
    """A paragraph of about 400 characters that names its own number, once, first."""
    return (
        f"Paragraph {index:02d} begins here. " + "The parser reads tokens and builds a tree. " * 8
    ).strip()


def paragraphs(count: int) -> list[str]:
    return [paragraph(index) for index in range(1, count + 1)]


class ScriptedStreamTransport(MockTransport):
    """Streams *deltas*, sleeping *pause_s* before each; then ends the message or raises *error*.

    With *failures*, the first that many requests stop after *fail_after* deltas and
    raise *error*; the requests after them stream everything (a retried step).
    """

    def __init__(
        self,
        deltas: list[str],
        *,
        pause_s: float = 0.0,
        error: BaseException | None = None,
        failures: int | None = None,
        fail_after: int | None = None,
        hold_open: bool = False,
    ) -> None:
        super().__init__()
        self._deltas = deltas
        self._pause_s = pause_s
        self._error = error
        self._failures = failures
        self._fail_after = fail_after
        self._hold_open = hold_open
        self.requests = 0

    async def complete(self, *args: object, **kwargs: object) -> AsyncIterator[CompletionChunk]:
        self.requests += 1
        return self._chunks(failing=self._failures is None or self.requests <= self._failures)

    async def _chunks(self, *, failing: bool) -> AsyncIterator[CompletionChunk]:
        deltas = self._deltas
        if failing and self._fail_after is not None:
            deltas = deltas[: self._fail_after]
        for delta in deltas:
            await asyncio.sleep(self._pause_s)
            yield CompletionChunk(delta=delta)
        if self._hold_open:
            await asyncio.sleep(3_600)
        if failing and self._error is not None:
            raise self._error
        yield CompletionChunk(
            delta="",
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=10, output_tokens=5),
        )


async def run_streaming_turn(
    state: TUIAppState,
    processor: EventProcessor,
    transport: MockTransport,
    *,
    text: str = "explain the parser",
    retry_delay_s: float | None = None,
    live_effort: Callable[[], str] | None = None,
) -> None:
    """Run one agent turn on *transport* into ``state.conversation``.

    *live_effort* is the session's live effort source (what ``/effort`` changes mid-turn).
    """
    cfg = AgenthiccConfig()
    if retry_delay_s is not None:
        cfg = replace(
            cfg,
            execution=replace(cfg.execution, transport_retry_base_delay_s=retry_delay_s),
        )
    await _run_agent_turn(
        text,
        runner=AgentRunnerBase(transport=transport, signals=SignalBus()),
        processor=processor,
        session_memory=ShortTermMemory(max_tokens=cfg.execution.effective_usable_budget()),
        max_agent_turns=8,
        conv_store=state.conversation,
        app_state=state,
        exec_cfg=cfg.execution,
        skills=None,
        skill_permissions=cfg.agents.skill_permissions_for("auto"),
        mention_cache=MagicMock(),
        extra_tools=[],
        mcp_registry=None,
        active_agent="auto",
        completed_turns=0,
        approval_svc=None,
        output_collector=[],
        system_prompt_suffix="",
        live_effort=live_effort,
    )
