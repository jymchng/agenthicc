"""SUBAGENT-33: forks inside a pool, below the spawn tool."""

from __future__ import annotations

import asyncio

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._tools import tool
from lauren_ai._transport import Message
from lauren_ai._transport._mock import MockTransport

from agenthicc.subagents.fork import ForkBase, RecordedRequest
from agenthicc.subagents.pool import SubagentAdmissionError, SubagentPool, SubagentTask
from agenthicc.tools.capabilities import tool_read
from agenthicc.tools.surface import ToolSurface
from tests.e2e.self_extension.harness import reply

pytestmark = pytest.mark.integration

_SYSTEM = "PARENT SYSTEM TEXT"


@tool_read
@tool()
async def read_note(path: str) -> dict[str, object]:
    """Read a note."""
    return {"ok": True, "path": path, "text": "note"}


def _base() -> ForkBase:
    messages: tuple[object, ...] = (
        Message.user("Study the retry loop."),
        Message.assistant("I read retry.py; it retries twice."),
    )
    request = RecordedRequest(
        messages=messages,
        system=_SYSTEM,
        tool_names=("read_note",),
        model="mock-model",
        options={"max_tokens": 512},
    )
    return ForkBase(request, (read_note,))


def _pool(transport: MockTransport, *tasks: SubagentTask, max_concurrent: int = 4) -> SubagentPool:
    return SubagentPool(
        list(tasks),
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, (read_note,)),
        max_concurrent=max_concurrent,
        fork_base=_base(),
    )


async def test_a_fork_task_sends_the_recorded_system_tools_and_messages() -> None:
    transport = MockTransport()
    transport.queue_response(reply("The 429 path retries twice."))
    pool = _pool(transport, SubagentTask("a", "fork", "Check the 429 path."))

    result = await pool.run()

    assert (result.succeeded, result.failed) == (1, 0)
    (call,) = transport.calls
    assert str(call.system) == _SYSTEM
    assert [schema["name"] for schema in call.tools or []] == ["read_note"]
    assert call.model == "mock-model"
    texts = [str(message) for message in call.messages]
    assert "Study the retry loop." in texts[0]
    assert "it retries twice" in texts[1]
    assert len(texts) == 3 and "Check the 429 path." in texts[2]


async def test_a_finished_fork_can_be_continued_on_its_own_conversation() -> None:
    transport = MockTransport()
    transport.queue_response(reply("Retries twice."))
    transport.queue_response(reply("It also logs."))
    pool = _pool(transport, SubagentTask("a", "fork", "Check the 429 path."))
    await pool.run()

    followed = await pool.continue_worker("a", "And what does it log?")

    assert followed is not None and followed.ok
    first, second = transport.calls
    assert str(second.system) == _SYSTEM
    assert second.tools == first.tools
    joined = " ".join(str(message) for message in second.messages)
    assert "Check the 429 path." in joined and "Retries twice." in joined
    # The follow-up is the next user turn; the directive is not repeated.
    assert str(second.messages[-1]).count("[FORK]") == 0
    assert "And what does it log?" in str(second.messages[-1])


async def test_a_pool_of_forks_without_a_conversation_is_refused() -> None:
    with pytest.raises(SubagentAdmissionError, match="fork_unavailable"):
        SubagentPool(
            [SubagentTask("a", "fork", "Check.")],
            parent_runner=AgentRunnerBase(transport=MockTransport()),
            parent_model="mock-model",
            tool_surface=ToolSurface(0, (read_note,)),
        )


class _SlowFirst(MockTransport):
    """Answers its first request only when told to, so a sibling's timing is visible."""

    def __init__(self) -> None:
        super().__init__()
        self.first_started = asyncio.Event()
        self.let_first_answer = asyncio.Event()
        self._seen = 0

    async def complete(self, messages: list[Message], **kwargs: object) -> object:
        self._seen += 1
        if self._seen == 1:
            self.first_started.set()
            await self.let_first_answer.wait()
        return await super().complete(messages, **kwargs)  # type: ignore[arg-type]


async def test_the_second_fork_waits_for_the_first_forks_answer() -> None:
    transport = _SlowFirst()
    transport.queue_response(reply("One."))
    transport.queue_response(reply("Two."))
    pool = _pool(
        transport,
        SubagentTask("a", "fork", "Check one."),
        SubagentTask("b", "fork", "Check two, which is another matter."),
    )

    running = asyncio.create_task(pool.run())
    await asyncio.wait_for(transport.first_started.wait(), 5)
    await asyncio.sleep(0.2)
    # The first request is unanswered: nobody else has asked the provider anything.
    assert len(transport.calls) == 0
    transport.let_first_answer.set()
    result = await asyncio.wait_for(running, 10)

    assert (result.succeeded, result.failed) == (2, 0)
    assert len(transport.calls) == 2


async def test_a_failing_first_fork_does_not_hold_the_others() -> None:
    transport = _SlowFirst()
    transport.queue_response(reply("Two."))
    pool = _pool(
        transport,
        SubagentTask("a", "fork", "Check one."),
        SubagentTask("b", "fork", "Check two, which is another matter."),
    )

    running = asyncio.create_task(pool.run())
    await asyncio.wait_for(transport.first_started.wait(), 5)
    # Cancel the first fork's request; the second must still be released.
    first = pool._worker_tasks.get("a")
    assert first is not None
    first.cancel()
    result = await asyncio.wait_for(running, 10)

    assert result.failed >= 1
    assert len(transport.calls) >= 1
