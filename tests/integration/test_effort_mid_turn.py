"""``/effort`` while a turn runs: the running turn reads the effort before each provider request.

Everything runs through the real ``_run_agent_turn`` with a ``MockTransport``. A tool
call between two provider requests changes the live effort source the way an
immediate ``/effort`` does, and each request's ``reasoning_effort`` is read off the
transport.

No ``from __future__ import annotations``: ``@tool()`` inspects real annotations.
"""

from collections.abc import Callable
from pathlib import Path

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._exceptions import TransientTransportError
from lauren_ai._memory import ShortTermMemory
from lauren_ai._tools import tool
from lauren_ai._transport import RequestOptions
from lauren_ai._transport._mock import CompletionCall, MockTransport

from agenthicc.config import AgenthiccConfig, ExecutionSettings, RequestOptionSettings
from agenthicc.kernel.processor import EventProcessor
from agenthicc.runners.agent_turn import _run_agent_turn
from tests.e2e.self_extension.harness import reply

pytestmark = pytest.mark.integration


class _Live:
    """A mutable effort source standing in for the session's ``EffortState``."""

    def __init__(self, value: str) -> None:
        self.value = value

    def __call__(self) -> str:
        return self.value


def _effort_of(call: CompletionCall) -> str | None:
    """The ``reasoning_effort`` a request carried, or ``None`` when it carried no key."""
    options = call.request_options
    if options is None:
        return None
    value = options.provider.get("reasoning_effort")
    return None if value is None else str(value)


def _setter(live: _Live, new_value: str):
    @tool()
    async def change_effort() -> dict:
        """Change the live effort, as an immediate /effort does."""
        live.value = new_value
        return {"changed": True}

    return change_effort


async def _turn(
    processor: EventProcessor,
    transport: MockTransport,
    execution: ExecutionSettings,
    *,
    live_effort: Callable[[], str] | None,
    tools: list,
) -> None:
    await _run_agent_turn(
        "Do the work.",
        runner=AgentRunnerBase(transport=transport),
        processor=processor,
        session_memory=ShortTermMemory(),
        exec_cfg=execution,
        extra_tools=tools,
        live_effort=live_effort,
    )


def _execution(effort: str, **kwargs: object) -> ExecutionSettings:
    config = AgenthiccConfig()
    config.execution.effort = effort
    for name, value in kwargs.items():
        setattr(config.execution, name, value)
    return config.execution


async def test_a_change_during_a_tool_call_applies_from_the_next_request_on(
    running_processor: EventProcessor,
) -> None:
    live = _Live("low")
    transport = MockTransport()
    transport.queue_tool_use("change_effort", {})
    transport.queue_tool_use("change_effort", {})
    transport.queue_response(reply("Done."))

    await _turn(
        running_processor,
        transport,
        _execution("low"),
        live_effort=live,
        tools=[_setter(live, "max")],
    )

    # Request 1 was built before the tool ran; every later request carries the new value.
    assert [_effort_of(call) for call in transport.calls] == ["low", "max", "max"]


async def test_each_change_is_read_on_its_own_next_request(
    running_processor: EventProcessor,
) -> None:
    live = _Live("low")
    transport = MockTransport()
    transport.queue_tool_use("to_high", {})
    transport.queue_tool_use("to_custom", {})
    transport.queue_response(reply("Done."))

    @tool()
    async def to_high() -> dict:
        """Raise the effort."""
        live.value = "high"
        return {}

    @tool()
    async def to_custom() -> dict:
        """Set a custom effort."""
        live.value = "custom:Ultra.2"
        return {}

    await _turn(
        running_processor,
        transport,
        _execution("low"),
        live_effort=live,
        tools=[to_high, to_custom],
    )

    # A custom value is forwarded verbatim, without its ``custom:`` marker.
    assert [_effort_of(call) for call in transport.calls] == ["low", "high", "Ultra.2"]


async def test_without_a_live_source_the_turn_keeps_the_effort_it_started_with(
    running_processor: EventProcessor,
) -> None:
    live = _Live("low")
    transport = MockTransport()
    transport.queue_tool_use("change_effort", {})
    transport.queue_response(reply("Done."))

    await _turn(
        running_processor,
        transport,
        _execution("low"),
        live_effort=None,  # headless, background and scheduled runs
        tools=[_setter(live, "max")],
    )

    assert live.value == "max"  # the change happened, and this turn never looked at it
    assert [_effort_of(call) for call in transport.calls] == ["low", "low"]


async def test_clearing_the_effort_removes_the_key_from_later_requests(
    running_processor: EventProcessor,
) -> None:
    live = _Live("high")
    transport = MockTransport()
    transport.queue_tool_use("change_effort", {})
    transport.queue_response(reply("Done."))

    await _turn(
        running_processor,
        transport,
        _execution("high"),
        live_effort=live,
        tools=[_setter(live, "")],
    )

    first, second = transport.calls
    assert _effort_of(first) == "high"
    assert second.request_options is None  # no options at all, as when none was ever set


async def test_an_effort_set_during_a_turn_that_started_with_none_is_added(
    running_processor: EventProcessor,
) -> None:
    live = _Live("")
    transport = MockTransport()
    transport.queue_tool_use("change_effort", {})
    transport.queue_response(reply("Done."))

    await _turn(
        running_processor,
        transport,
        _execution(""),
        live_effort=live,
        tools=[_setter(live, "medium")],
    )

    first, second = transport.calls
    assert first.request_options is None
    assert _effort_of(second) == "medium"


async def test_the_configured_request_options_survive_every_change(
    running_processor: EventProcessor,
) -> None:
    live = _Live("low")
    transport = MockTransport()
    transport.queue_tool_use("change_effort", {})
    transport.queue_response(reply("Done."))
    execution = _execution(
        "low",
        request_options=RequestOptionSettings(
            provider={"vendor": "x", "reasoning_effort": "none"}, extra_body={"trace": True}
        ),
    )

    await _turn(
        running_processor,
        transport,
        execution,
        live_effort=live,
        tools=[_setter(live, "")],
    )

    first, second = transport.calls
    assert first.request_options.provider == {"vendor": "x", "reasoning_effort": "low"}
    # Clearing restores the configured options, including the configured provider effort.
    assert second.request_options.provider == {"vendor": "x", "reasoning_effort": "none"}
    assert second.request_options.extra_body == {"trace": True}
    assert isinstance(second.request_options, RequestOptions)


async def test_a_subagent_worker_started_by_the_turn_does_not_inherit_the_live_effort(
    running_processor: EventProcessor, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    live = _Live("low")
    transport = MockTransport()
    transport.queue_tool_use("change_effort", {})
    transport.queue_tool_use(
        "spawn_subagents", {"tasks": [{"type": "explorer", "task": "Look around."}]}
    )
    transport.queue_response(reply("Looked."))
    transport.queue_response(reply("Done."))

    await _turn(
        running_processor,
        transport,
        _execution("low"),
        live_effort=live,
        tools=[_setter(live, "max")],
    )

    # The parent's requests share its system prompt; a worker has its own.
    parent_system = str(transport.calls[0].system)
    parent = [call for call in transport.calls if str(call.system) == parent_system]
    worker = [call for call in transport.calls if str(call.system) != parent_system]
    assert worker, "the worker never made a request"
    # The parent's requests follow the live value; the worker's never carry it (PRD-267 D-4).
    assert [_effort_of(call) for call in parent] == ["low", "max", "max"]
    assert [_effort_of(call) for call in worker] == [None] * len(worker)


class _FailsOnceThenChangesEffort(MockTransport):
    """The first request fails transiently; ``/effort`` lands while that attempt is in flight."""

    def __init__(self, live: _Live) -> None:
        super().__init__()
        self._live = live
        self.attempts = 0

    async def complete(self, messages, **kwargs):  # type: ignore[no-untyped-def]
        self.attempts += 1
        if self.attempts == 1:
            self._live.value = "xhigh"
            raise TransientTransportError("overloaded", status_code=529)
        return await super().complete(messages, **kwargs)


async def test_a_retry_of_the_same_provider_step_resends_with_the_effort_then_in_force(
    running_processor: EventProcessor,
) -> None:
    live = _Live("low")
    transport = _FailsOnceThenChangesEffort(live)
    transport.queue_response(reply("Done."))

    await _turn(
        running_processor,
        transport,
        _execution("low", transport_retry_base_delay_s=0.0),
        live_effort=live,
        tools=[],
    )

    # The failed attempt carried "low" (it never reached the recording); the retry, the only
    # recorded request, carries what was in force when it was sent.
    assert transport.attempts == 2
    assert [_effort_of(call) for call in transport.calls] == ["xhigh"]
