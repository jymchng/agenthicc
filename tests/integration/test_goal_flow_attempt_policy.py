"""PRD-275: goal_flow's attempt policy on a real ``TUISession`` with a scripted model."""

from __future__ import annotations

import pytest
from lauren_ai._transport import Completion

from agenthicc.runners.tui_session import TUISession
from agenthicc.workflows.goal_flow.runner import GoalContext, GoalFlowParams, GoalFlowWorkflow
from tests.e2e.self_extension.harness import ModelRequest, reply, tool_call
from tests.goal_flow_sessions import answer_exhaustion, attach_with_signals
from tests.integration.test_workflow_phase_subagents import attach_phase
from tests.subagent_sessions import ScenarioTransport, send
from tests.subagent_sessions import session as session

pytestmark = pytest.mark.integration

_STOP = "Stop and save the run"


async def _no_worker(request: ModelRequest) -> Completion:
    pytest.fail(f"Unexpected worker request for {request.model}")


def _budget(session: TUISession, attempts: object) -> None:
    session._ctx.cfg.workflows["goal_flow"] = {"max_phase_attempts": attempts}


def _context(session: TUISession) -> GoalContext:
    handle = session._workflow_handle
    assert handle is not None and isinstance(handle.context, GoalContext)
    return handle.context


async def test_attempts_that_use_tools_do_not_consume_the_budget(session: TUISession) -> None:
    _budget(session, 2)

    async def works_but_never_finishes(request: ModelRequest, number: int) -> Completion:
        assert "read_file" in request.tools
        if number % 2:
            return tool_call("read_file", {"path": "notes.txt"}, use_id=f"read-{number}")
        return reply("Still looking into it.")

    transport = ScenarioTransport(works_but_never_finishes, _no_worker)
    attach_with_signals(session, transport)
    assert session.route("/workflow goal_flow")
    turn = await send(session, "make the thing")
    question = await answer_exhaustion(session, _STOP)
    await turn

    # A budget of two would have stopped after two turns; six working attempts ran.
    assert len(transport.main_requests) == 12
    assert "clarify phase kept working for 6 attempts without calling" in question
    assert _context(session).fail_reason.startswith(
        "clarify phase kept working for 6 attempts without calling complete_clarification()"
    )
    assert transport.main_requests[2].contains(
        "Continue the work. Call complete_clarification(notes) when this phase is complete."
    )


async def test_keep_trying_gives_the_phase_a_fresh_budget(session: TUISession) -> None:
    _budget(session, 2)

    async def only_talks(request: ModelRequest, number: int) -> Completion:
        return reply("All done.")

    transport = ScenarioTransport(only_talks, _no_worker)
    attach_phase(session, transport)
    assert session.route("/workflow goal_flow")
    turn = await send(session, "make the thing")

    question = await answer_exhaustion(session, "Keep trying")
    assert question == (
        "goal_flow: clarify phase never called complete_clarification() in 2 attempts "
        "(goals: none decided yet). What should it do?"
    )
    assert not turn.done()
    await answer_exhaustion(session, _STOP)
    await turn

    assert len(transport.main_requests) == 4
    assert transport.main_requests[1].contains("You have not called complete_clarification(notes).")
    handle = session._workflow_handle
    assert handle is not None and handle.lifecycle == "paused"


async def test_skip_moves_on_to_the_next_goal(session: TUISession) -> None:
    _budget(session, 1)
    done: set[str] = set()

    async def plans_then_only_talks(request: ModelRequest, number: int) -> Completion:
        if "complete_clarification" in request.tools and "clarify" not in done:
            done.add("clarify")
            return tool_call("complete_clarification", {"notes": "nothing to ask"}, use_id="c")
        if "finalize_goals" in request.tools and "decide" not in done:
            done.add("decide")
            return tool_call("finalize_goals", {"goals": ["first goal", "second goal"]}, use_id="g")
        return reply("I have done it.")

    transport = ScenarioTransport(plans_then_only_talks, _no_worker)
    attach_phase(session, transport)
    assert session.route("/workflow goal_flow")
    turn = await send(session, "make the thing")

    question = await answer_exhaustion(session, "Skip this goal")
    assert "implement phase never called goal_implemented() in 1 attempts" in question
    assert "1 active, 1 pending" in question
    await answer_exhaustion(session, _STOP)
    await turn

    context = _context(session)
    assert [record.status.value for record in context.goal_records] == ["skipped", "active"]
    assert context.fail_reason.endswith("goals: 1 skipped, 1 active")


@pytest.mark.parametrize(
    ("configured", "used"),
    [
        ({}, 5),
        ({"max_phase_attempts": 3}, 3),
        ({"max_phase_attempts": "many"}, 5),
        ({"max_phase_attempts": 0}, 5),
        ({"max_phase_attempts": 10_000}, 20),
    ],
)
def test_the_configured_budget_is_read_bounded_and_falls_back(
    configured: dict[str, object], used: int
) -> None:
    params = GoalFlowWorkflow.build_params(configured)
    assert isinstance(params, GoalFlowParams)
    assert params.max_phase_attempts == used
