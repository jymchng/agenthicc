"""A local Anthropic-compatible provider that fails on a script, for the UXR-06 tests.

``ScriptedProvider`` is a real HTTP server on a free loopback port. lauren-ai's real
``AnthropicTransport`` (and the SDK under it) talks to it, so a failure reaches agenthicc as it
does from a provider: an HTTP status, a ``Retry-After`` header, a refused connection. Each request
takes the next ``Reply`` of the script; the last reply repeats.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import MagicMock

from aiohttp import web
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._config import LLMConfig
from lauren_ai._signals import SignalBus
from lauren_ai._transport._anthropic import AnthropicTransport

from agenthicc.config import AgenthiccConfig, ExecutionSettings
from agenthicc.kernel import EventProcessor
from agenthicc.memory.journal import ConversationJournal
from agenthicc.memory.journaled import JournaledShortTermMemory
from agenthicc.runners.agent_turn import _run_agent_turn
from agenthicc.tui.conversation_store import AppState as TUIAppState

__all__ = ["Reply", "ScriptedProvider", "anthropic_runner", "run_provider_turn", "served"]

_ANSWER = "Here is the answer."


@dataclass(frozen=True)
class Reply:
    """One response: an error status with a body, or (status 200) a streamed answer."""

    status: int = 200
    message: str = ""
    headers: dict[str, str] = field(default_factory=dict)


class ScriptedProvider:
    """The server's script and the requests it has seen."""

    def __init__(self, replies: list[Reply]) -> None:
        self.replies = replies
        self.requests = 0
        self.base_url = ""

    async def handle(self, request: web.Request) -> web.StreamResponse:
        await request.read()
        reply = self.replies[min(self.requests, len(self.replies) - 1)]
        self.requests += 1
        if reply.status != 200:
            body = {
                "type": "error",
                "error": {"type": _error_type(reply.status), "message": reply.message or "failed"},
            }
            return web.json_response(body, status=reply.status, headers=reply.headers)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        for name, data in _answer_events():
            await response.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
        await response.write_eof()
        return response


def _error_type(status: int) -> str:
    return {
        401: "authentication_error",
        403: "permission_error",
        429: "rate_limit_error",
        529: "overloaded_error",
    }.get(status, "api_error" if status >= 500 else "invalid_request_error")


def _answer_events() -> list[tuple[str, dict[str, object]]]:
    usage = {"input_tokens": 3, "output_tokens": 1}
    return [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "model": "m",
                    "content": [],
                    "stop_reason": None,
                    "usage": usage,
                },
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": _ANSWER},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 1},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]


@asynccontextmanager
async def served(replies: list[Reply], *, userinfo: str = "") -> AsyncIterator[ScriptedProvider]:
    """Serve *replies* on a free loopback port; ``base_url`` may carry ``user:secret@``."""
    provider = ScriptedProvider(replies)
    app = web.Application()
    app.router.add_post("/v1/messages", provider.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]  # aiohttp keeps no public port
    provider.base_url = (
        f"http://{userinfo}@127.0.0.1:{port}" if userinfo else f"http://127.0.0.1:{port}"
    )
    try:
        yield provider
    finally:
        await runner.cleanup()


def anthropic_runner(base_url: str) -> AgentRunnerBase:
    """The real runner over lauren-ai's real Anthropic transport, with no SDK-level retries."""
    config = LLMConfig.for_anthropic(
        model="m", api_key="sk-ant-test", base_url=base_url, max_retries=0
    )
    return AgentRunnerBase(transport=AnthropicTransport(config), signals=SignalBus())


async def run_provider_turn(
    state: TUIAppState,
    processor: EventProcessor,
    runner: AgentRunnerBase,
    tmp_path: Path,
    execution: ExecutionSettings,
) -> None:
    """One agent turn into ``state.conversation``, with a journal so provider-step retries are seen."""
    cfg = AgenthiccConfig()
    memory = JournaledShortTermMemory(ConversationJournal(tmp_path / "conversation.jsonl"))
    await _run_agent_turn(
        "explain the parser",
        runner=runner,
        processor=processor,
        session_memory=memory,
        max_agent_turns=8,
        conv_store=state.conversation,
        app_state=state,
        exec_cfg=execution,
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
    )
