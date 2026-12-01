"""PRD-274: a workflow that gives up says why, in the transcript.

A real ``TUISession`` runs ``goal_flow`` with a scripted model that answers in
prose and never calls the phase's transition tool.
"""

from __future__ import annotations

import pytest
from lauren_ai._transport import Completion

from agenthicc.runners.tui_session import TUISession
from agenthicc.runners.workflow_recovery import run_id_ref
from agenthicc.workflows.phase_lifecycle import announce_phase_retry, phase_exhausted_reason
from tests.e2e.self_extension.harness import ModelRequest, reply
from tests.integration.test_workflow_phase_subagents import attach_phase
from tests.goal_flow_sessions import answer_exhaustion
from tests.subagent_sessions import ScenarioTransport, send
from tests.subagent_sessions import session as session

pytestmark = pytest.mark.integration


async def _no_worker(request: ModelRequest) -> Completion:
    pytest.fail(f"Unexpected worker request for {request.model}")


async def _only_talks(request: ModelRequest, number: int) -> Completion:
    return reply("I have finished everything, all done.")


async def test_a_phase_that_runs_out_of_attempts_says_so_in_the_transcript(
    session: TUISession,
) -> None:
    conv = session._ctx.app_state.conversation
    events: list[tuple[str, dict[str, object]]] = []
    append = conv.append_event

    def spy(kind: str, payload: dict[str, object] | None = None, **kwargs: object) -> object:
        events.append((kind, dict(payload or {})))
        return append(kind, payload, **kwargs)  # type: ignore[arg-type]

    conv.append_event = spy  # type: ignore[method-assign]
    notices: list[str] = []
    conv.notification.subscribe(lambda: notices.append(str(conv.notification())))

    transport = ScenarioTransport(_only_talks, _no_worker)
    attach_phase(session, transport)
    assert session.route("/workflow goal_flow")
    turn = await send(session, "make the thing")
    # PRD-275: an interactive session is asked before the run gives up.
    await answer_exhaustion(session, "Stop and save the run")
    await turn

    assert len(transport.main_requests) == 5
    handle = session._workflow_handle
    assert handle is not None and handle.lifecycle == "paused"

    # One durable error event names the phase, the missing call, the count and the way back.
    errors = [str(payload.get("message", "")) for kind, payload in events if kind == "error"]
    assert len(errors) == 1
    (message,) = errors
    assert message.startswith("goal_flow stopped in phase 'clarify': ")
    assert "never called complete_clarification() in 5 attempts" in message
    # One id, the same text in the sentence and in the command (UXR-04).
    ref = run_id_ref(handle.run_id)
    assert f"Run {ref} is saved. /workflow resume {ref} to try again." in message

    # Attempts two to five are each visible; the first is not.
    retries = [
        str(payload.get("text", ""))
        for kind, payload in events
        if kind == "system" and "attempt" in str(payload.get("text", ""))
    ]
    assert retries == [
        f"⟳ clarify: attempt {n} of 5; complete_clarification() was not called"
        for n in (2, 3, 4, 5)
    ]

    # The notice no longer blames a provider that did nothing wrong.
    paused = [text for text in notices if "stopped at" in text]
    assert paused and all("provider" not in text for text in paused)
    assert all(f"/workflow resume {ref}" in text for text in paused)


def test_the_first_attempt_is_not_announced_and_no_sink_is_harmless() -> None:
    seen: list[dict[str, object]] = []

    class Sink:
        def append_event(
            self, kind: str, payload: dict[str, object], *, event_id: str | None = None
        ) -> object:
            seen.append({"kind": kind, **payload})
            return None

    announce_phase_retry(Sink(), phase="plan", attempt=1, max_attempts=3, expected_tool="submit")
    announce_phase_retry(None, phase="plan", attempt=2, max_attempts=3, expected_tool="submit")
    assert seen == []
    announce_phase_retry(Sink(), phase="plan", attempt=3, max_attempts=3, expected_tool="submit")
    assert seen == [{"kind": "system", "text": "⟳ plan: attempt 3 of 3; submit() was not called"}]


def test_the_exhaustion_reason_has_one_wording() -> None:
    assert (
        phase_exhausted_reason("implement", "goal_implemented", 5)
        == "implement phase never called goal_implemented() in 5 attempts"
    )


def test_a_provider_failure_is_still_described_as_one() -> None:
    from types import SimpleNamespace

    handle = SimpleNamespace(
        workflow_name="goal_flow",
        current_phase="implement_goal",
        run_id="run-1",
        failure_model="some-model",
        failure_provider="openai",
        failure_status_code=401,
        failure_retryable=False,
    )
    text = TUISession._workflow_pause_notice(handle)  # type: ignore[arg-type]
    assert "non-retryable provider error" in text and "HTTP 401" in text

    plain = SimpleNamespace(
        workflow_name="goal_flow",
        current_phase="clarify",
        run_id="run-2",
        failure_model=None,
        failure_provider=None,
        failure_status_code=None,
        failure_retryable=False,
    )
    assert "provider" not in TUISession._workflow_pause_notice(plain)  # type: ignore[arg-type]
