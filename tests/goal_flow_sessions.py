"""Shared steps for goal_flow tests that run on a real ``TUISession``."""

from __future__ import annotations

import asyncio
import json

from agenthicc.runners.tui_session import TUISession
from agenthicc.tools.approval import InteractiveApprovals

__all__ = ["answer_exhaustion", "attach_with_signals"]


async def answer_exhaustion(session: TUISession, choice: str) -> str:
    """Answer the "phase gave up" question (PRD-275) with *choice*; return its text.

    Returns once the question has left the screen, so a second call answers
    the next question and never the same one twice.
    """
    app = session._ctx.app_state
    approvals = session._ctx.approval_svc
    assert isinstance(approvals, InteractiveApprovals)
    async with asyncio.timeout(30):
        while True:
            pending = app.pending_approval()
            if pending is not None and pending.kind == "questions":
                break
            await asyncio.sleep(0.005)
        (question,) = pending.tool_input["questions"]
        assert question["id"] == "exhausted"
        assert approvals.respond(True, message=json.dumps({"exhausted": choice}))
        while app.pending_approval() is pending:
            await asyncio.sleep(0.005)
    return str(question["text"])


def attach_with_signals(session: TUISession, transport: object) -> None:
    """Attach a scripted provider on a runner with a signal bus, as production builds it.

    Tool completions reach the conversation through that bus; the plain
    ``attach_phase`` helper has none, so its turns show no tool rows.
    """
    from dataclasses import replace

    from lauren_ai._signals import SignalBus

    from lauren_ai._agents._runner import AgentRunnerBase

    session._ctx.agent_runner = AgentRunnerBase(transport=transport, signals=SignalBus())
    session._wf_config_base = replace(
        session._wf_config_base, agent_runner=session._ctx.agent_runner
    )
