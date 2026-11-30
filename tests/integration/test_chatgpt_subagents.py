"""PRD-268 acceptance 8: a subagent pool runs on the same ChatGPT account (fake server).

The pool is the real one, over lauren-ai's real Responses transport built by
``build_llm_config``; the fake ``/v1/responses`` records every request.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._module import _build_transport

from agenthicc.config import ExecutionSettings, build_llm_config
from agenthicc.subagents.pool import SubagentPool, SubagentTask
from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec
from agenthicc.tools.surface import ToolSurface
from tests.chatgpt_fake_server import fake_siwc, text_reply  # noqa: F401
from tests.chatgpt_session import SignedIn, signed_in  # noqa: F401

pytestmark = pytest.mark.integration

MODEL = "gpt-6.1-sol"


def _pool(tmp_path: Path, *tasks: SubagentTask, **options: object) -> SubagentPool:
    transport = _build_transport(
        build_llm_config(ExecutionSettings(provider="chatgpt", model=MODEL))
    )
    registry = SubagentTypeRegistry()
    registry.register(
        SubagentTypeSpec(
            name="explorer",
            allowed_tools=frozenset(),
            system_prompt="Report what you found.",
        )
    )
    return SubagentPool(
        list(tasks),
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model=MODEL,
        tool_surface=ToolSurface(0, ()),
        registry=registry,
        transcript_root=tmp_path / "subagents",
        provider="chatgpt",
        **options,  # type: ignore[arg-type]
    )


async def test_prd268_subagent_pool_uses_account(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
) -> None:
    signed_in.server.responses_script = [text_reply("looked, fine")]
    result = await _pool(
        tmp_path,
        SubagentTask("task-0", "explorer", "Read the file"),
        SubagentTask("task-1", "explorer", "Read the other file"),
    ).run()
    assert result.succeeded == 2
    server = signed_in.server
    assert len(server.response_requests) == 2
    token = signed_in.store.load(signed_in.client_id).access_token  # type: ignore[union-attr]
    assert set(server.response_bearers) == {f"Bearer {token}"}
    for body in server.response_requests:
        assert body["store"] is False and body["stream"] is True
        assert "temperature" not in body and "reasoning" not in body


@pytest.mark.parametrize("effort", ["none", "minimal"])
async def test_prd268_a_worker_asked_for_an_unsupported_effort_fails_at_once(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
    effort: str,
) -> None:
    result = await _pool(
        tmp_path, SubagentTask("task-0", "explorer", "Read the file", effort=effort)
    ).run()
    assert result.succeeded == 0 and result.failed == 1
    assert f"do not support reasoning effort {effort}" in result.text
    assert signed_in.server.response_requests == []  # nothing was sent, nothing retried


async def test_prd268_a_supported_worker_effort_is_sent(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
) -> None:
    result = await _pool(
        tmp_path, SubagentTask("task-0", "explorer", "Read the file", effort="high")
    ).run()
    assert result.succeeded == 1
    assert signed_in.server.response_requests[0]["reasoning"] == {"effort": "high"}
