"""SUBAGENT-33: a worker forked from the parent's conversation."""

from __future__ import annotations

from pathlib import Path

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._memory import ShortTermMemory
from lauren_ai._transport._mock import CompletionCall, MockTransport

from agenthicc.config import AgenthiccConfig
from agenthicc.kernel.processor import EventProcessor
from agenthicc.tools.approval import ApprovalRequest, ApprovalResponse
from agenthicc.tui.conversation_store import AppState
from agenthicc.runners.agent_turn import _run_agent_turn
from tests.e2e.self_extension.harness import reply
from tests.subagent_sessions import attach, tui

pytestmark = pytest.mark.integration


async def _turn(
    processor: EventProcessor, transport: MockTransport, text: str = "Study the retry loop."
) -> None:
    await _run_agent_turn(
        text,
        runner=AgentRunnerBase(transport=transport),
        processor=processor,
        session_memory=ShortTermMemory(),
        exec_cfg=AgenthiccConfig().execution,
    )


def _tool_names(call: CompletionCall) -> list[str]:
    names: list[str] = []
    for schema in call.tools or []:
        names.append(str(schema["name"]) if isinstance(schema, dict) else str(schema.name))
    return names


async def test_a_fork_repeats_the_parents_request_prefix(
    running_processor: EventProcessor, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    transport = MockTransport()
    transport.queue_tool_use(
        "spawn_subagents", {"tasks": [{"fork": True, "task": "Check the 429 path."}]}
    )
    transport.queue_response(reply("The 429 path retries twice."))
    transport.queue_response(reply("Done."))

    await _turn(running_processor, transport)

    parent, fork, _ = transport.calls
    assert str(fork.system) == str(parent.system)
    assert _tool_names(fork) == _tool_names(parent)
    assert fork.model == parent.model
    # The parent's messages, then one new user message: nothing of the in-flight exchange.
    assert fork.messages[: len(parent.messages)] == parent.messages
    assert len(fork.messages) == len(parent.messages) + 1
    assert "Check the 429 path." in str(fork.messages[-1])


def _roles_and_blocks(call: CompletionCall) -> list[tuple[str, list[str]]]:
    """Each message of a captured request as (role, block kinds)."""
    shaped: list[tuple[str, list[str]]] = []
    for message in call.messages:
        content = message["content"] if isinstance(message, dict) else message.content
        role = str(message["role"] if isinstance(message, dict) else message.role)
        if isinstance(content, str):
            shaped.append((role, ["text"]))
            continue
        kinds = [
            str(block["type"] if isinstance(block, dict) else getattr(block, "type", "text"))
            for block in content
        ]
        shaped.append((role, kinds))
    return shaped


async def test_a_fork_never_inherits_the_parents_open_tool_call(
    running_processor: EventProcessor, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    transport = MockTransport()
    transport.queue_tool_use("spawn_subagents", {"tasks": [{"fork": True, "task": "Look."}]})
    transport.queue_response(reply("Looked."))
    transport.queue_response(reply("Done."))

    await _turn(running_processor, transport)

    _, fork, _ = transport.calls
    shape = _roles_and_blocks(fork)
    used = sum(kinds.count("tool_use") for _, kinds in shape)
    answered = sum(kinds.count("tool_result") for _, kinds in shape)
    assert used == answered == 0
    assert "spawn_subagents" not in str(fork.messages[:-1])


async def test_sibling_forks_differ_only_in_their_last_message(
    running_processor: EventProcessor, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    transport = MockTransport()
    transport.queue_tool_use(
        "spawn_subagents",
        {
            "tasks": [
                {"fork": True, "task": "Check the 429 path."},
                {"fork": True, "task": "Check how the ledger records a retry, a longer task."},
            ]
        },
    )
    transport.queue_response(reply("First."))
    transport.queue_response(reply("Second."))
    transport.queue_response(reply("Done."))

    await _turn(running_processor, transport)

    parent, first, second, _ = transport.calls
    assert str(first.system) == str(second.system) == str(parent.system)
    assert _tool_names(first) == _tool_names(second) == _tool_names(parent)
    assert first.messages[:-1] == second.messages[:-1]
    assert first.messages[-1] != second.messages[-1]


async def test_a_fork_cannot_be_combined_with_a_role_or_a_routing_choice(
    running_processor: EventProcessor, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    transport = MockTransport()
    transport.queue_tool_use(
        "spawn_subagents", {"tasks": [{"fork": True, "type": "researcher", "task": "Look."}]}
    )
    transport.queue_response(reply("Done."))

    await _turn(running_processor, transport)

    # Refused before any worker made a request: the parent's two requests only.
    assert len(transport.calls) == 2
    assert "fork_has_no_type" in str(transport.calls[1].messages)


async def test_the_fork_lists_the_parents_tools_with_the_parents_schemas(
    running_processor: EventProcessor, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    transport = MockTransport()
    transport.queue_tool_use("spawn_subagents", {"tasks": [{"fork": True, "task": "Look."}]})
    transport.queue_response(reply("Looked."))
    transport.queue_response(reply("Done."))

    await _turn(running_processor, transport)

    parent, fork, _ = transport.calls
    # Whole schemas, not only names: the provider hashes the tool block.
    assert fork.tools == parent.tools
    assert "spawn_subagents" in _tool_names(fork)


async def test_a_fork_at_the_depth_limit_is_refused_by_the_spawn_tool_it_lists(
    running_processor: EventProcessor, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    transport = MockTransport()
    transport.queue_tool_use("spawn_subagents", {"tasks": [{"fork": True, "task": "Delegate."}]})
    # The fork tries to start a pool of its own.
    transport.queue_tool_use(
        "spawn_subagents", {"tasks": [{"type": "researcher", "task": "Go deeper."}]}
    )
    transport.queue_response(reply("I could not delegate."))
    transport.queue_response(reply("Done."))

    await _turn(running_processor, transport)

    # Parent, the fork twice, the parent again: no worker below the fork ever asked a model.
    assert len(transport.calls) == 4
    assert "depth" in str(transport.calls[2].messages[-1]).lower()


_FOREGROUND = '[subagents]\nspawn_mode = "foreground"\n'


async def test_a_fork_does_the_work_with_the_parents_tools_and_reports_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = MockTransport()
    transport.queue_tool_use(
        "spawn_subagents", {"tasks": [{"fork": True, "task": "Write notes.txt."}]}
    )
    transport.queue_tool_use("write_file", {"path": "notes.txt", "content": "from the fork"})
    transport.queue_response(reply("notes.txt written."))
    transport.queue_response(reply("The fork finished."))

    async with tui(tmp_path, monkeypatch, config_text=_FOREGROUND) as session:
        attach(session, transport)
        await session.agent_task_body("Delegate it.", turn_id="fork-writes")
        assert Path("notes.txt").read_text() == "from the fork"

    parent, fork, _, follow_up = transport.calls
    assert fork.tools == parent.tools
    # The parent is told what the fork did, from the runtime's own evidence.
    assert "notes.txt" in str(follow_up.messages[-1])


async def test_a_fork_asks_for_the_approvals_its_parent_would_and_is_named_in_them(
    running_processor: EventProcessor, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    seen: list[ApprovalRequest] = []

    class Approvals:
        async def request_approval(self, request: ApprovalRequest) -> ApprovalResponse:
            seen.append(request)
            return ApprovalResponse(allowed=False)

        def reset_turn_memory(self) -> None:
            return None

    transport = MockTransport()
    transport.queue_tool_use(
        "spawn_subagents", {"tasks": [{"fork": True, "task": "Write notes.txt."}]}
    )
    transport.queue_tool_use("write_file", {"path": "notes.txt", "content": "from the fork"})
    transport.queue_response(reply("The write was denied."))
    transport.queue_response(reply("Done."))

    await _run_agent_turn(
        "Delegate it.",
        runner=AgentRunnerBase(transport=transport),
        processor=running_processor,
        session_memory=ShortTermMemory(),
        exec_cfg=AgenthiccConfig().execution,
        app_state=AppState.create(),  # Safe: a write needs approval
        approval_svc=Approvals(),
    )

    # Not narrowed (it listed and called write_file), not widened (the gate still asked).
    assert not (tmp_path / "notes.txt").exists()
    assert [request.requester.agent_type for request in seen if request.requester] == ["fork"]
    parent, fork = transport.calls[0], transport.calls[1]
    assert fork.tools == parent.tools
