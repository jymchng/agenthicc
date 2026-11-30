"""PRD-277 AC 10: a subagent worker's retries stay on its own panel row.

The worker runs against lauren-ai's mock transport through the real runner and
the real pool; the transport fails the worker's first request with a 429.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._exceptions import TransientTransportError
from lauren_ai._transport import Completion, TokenUsage
from lauren_ai._transport._mock import MockTransport

from agenthicc.runners.retry import RetryConfig
from agenthicc.subagents.pool import SubagentPool, SubagentTask
from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec
from agenthicc.tools.surface import ToolSurface
from agenthicc.tui.conversation_store import ConversationEvent, ConversationStore
from agenthicc.tui.retry_episode import RETRY_EPISODE_KIND, fold_retry_events, is_retry_event

pytestmark = pytest.mark.integration


class _RateLimitedOnce(MockTransport):
    """Fails the first request with a 429, then answers from the queue."""

    def __init__(self) -> None:
        super().__init__()
        self.requests = 0

    async def complete(self, *args: object, **kwargs: object) -> Completion:
        self.requests += 1
        if self.requests == 1:
            raise TransientTransportError("rate limited", status_code=429)
        return await super().complete(*args, **kwargs)  # type: ignore[arg-type]


async def test_a_workers_retry_shows_on_its_row_and_adds_nothing_to_the_parents_transcript(
    tmp_path: Path,
) -> None:
    transport = _RateLimitedOnce()
    transport.queue_response(
        Completion(
            id="final",
            model="mock-model",
            content="Read the file. It is fine.",
            tool_calls=[],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=30, output_tokens=12),
        )
    )
    registry = SubagentTypeRegistry()
    registry.register(
        SubagentTypeSpec(
            name="explorer",
            allowed_tools=frozenset(),
            system_prompt="Report what you found.",
            max_turn_time_s=20.0,
        )
    )
    conversation = ConversationStore()
    parent_events: list[ConversationEvent] = []
    conversation.on_event(parent_events.append)
    activities: list[str] = []

    def watch() -> None:
        state = conversation.subagent_pool_state()
        for worker in state.workers if state is not None else ():
            if not activities or activities[-1] != worker.activity:
                activities.append(worker.activity)

    conversation.subagent_pool_state.subscribe(watch)
    pool = SubagentPool(
        [SubagentTask("task-0", "explorer", "Read the file")],
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, ()),
        conv_store=conversation,
        registry=registry,
        transcript_root=tmp_path / "subagents",
        retry_config=RetryConfig(max_retries=2, base_delay_s=0.0, jitter=False),
    )
    result = await pool.run()
    assert result.succeeded == 1 and transport.requests == 2
    # The worker's own row said what was retried, and then moved on.
    assert "Rate limited (HTTP 429) · attempt 1 of 2" in activities
    assert activities[-1].startswith("Read the file.")
    # The parent's transcript holds no retry event, so it folds to no episode.
    assert not [event for event in parent_events if is_retry_event(event.kind, event.payload)]
    assert RETRY_EPISODE_KIND not in {event.kind for event in fold_retry_events(parent_events)}
    assert conversation.retry() is None
