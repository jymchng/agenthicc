"""PRD-275: an attempt in which the agent worked does not use up the retry budget."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

from agenthicc.tools.approval import ApprovalRequest, ApprovalResponse
from agenthicc.tui.conversation_store import ConversationEvent
from agenthicc.workflows.phase_attempts import (
    DEFAULT_PHASE_ATTEMPTS,
    MAX_PHASE_ATTEMPTS,
    PhaseAttempts,
    ask_before_giving_up,
    bounded_phase_attempts,
)

pytestmark = pytest.mark.unit


@dataclass
class _Conversation:
    """Records appended events and delivers them to subscribers, as the store does."""

    texts: list[str] = field(default_factory=list)
    subscribers: list[Callable[[ConversationEvent], None]] = field(default_factory=list)

    def append_event(
        self, kind: str, payload: dict[str, object], *, event_id: str | None = None
    ) -> object:
        if kind == "system":
            self.texts.append(str(payload["text"]))
        return None

    def on_event(self, fn: Callable[[ConversationEvent], None]) -> Callable[[], None]:
        self.subscribers.append(fn)
        return lambda: self.subscribers.remove(fn) if fn in self.subscribers else None

    def emit(self, kind: str) -> None:
        for fn in list(self.subscribers):
            fn(ConversationEvent(kind=kind, payload={}, event_id=f"e{id(fn)}-{kind}"))


def _attempt(attempts: PhaseAttempts, conversation: _Conversation, *, work: bool) -> bool:
    """Run one attempt the way a phase turn would; return what ``begin`` said."""
    first = attempts.begin()
    if work:
        conversation.emit("tool_complete")
    conversation.emit("turn_complete")
    return first


def test_attempts_that_only_talk_stop_at_the_budget() -> None:
    conversation = _Conversation()
    attempts = PhaseAttempts("implement", "goal_implemented", conversation)
    count = 0
    while attempts.open:
        assert _attempt(attempts, conversation, work=False) is (count == 0)
        count += 1
    assert count == DEFAULT_PHASE_ATTEMPTS
    assert attempts.reason() == "implement phase never called goal_implemented() in 5 attempts"
    assert conversation.texts == [
        f"⟳ implement: attempt {n} of 5; goal_implemented() was not called" for n in (2, 3, 4, 5)
    ]


def test_attempts_that_worked_do_not_use_the_idle_budget() -> None:
    conversation = _Conversation()
    attempts = PhaseAttempts("implement", "goal_implemented", conversation)
    for _ in range(8):  # more than the idle budget of five
        assert attempts.open
        _attempt(attempts, conversation, work=True)
    assert attempts.open
    assert (attempts.idle, attempts.working) == (0, 8)
    assert conversation.texts[0] == (
        "⟳ implement: continuing (1 of 15); the turn ended before goal_implemented() was called"
    )


def test_working_attempts_have_their_own_ceiling() -> None:
    conversation = _Conversation()
    attempts = PhaseAttempts("verify", "verify_goal", conversation, idle_limit=2)
    count = 0
    while attempts.open:
        _attempt(attempts, conversation, work=True)
        count += 1
    assert count == attempts.working_limit == 6
    assert (
        attempts.reason()
        == "verify phase kept working for 6 attempts without calling verify_goal()"
    )


def test_a_mixed_run_is_bounded_by_both_budgets() -> None:
    conversation = _Conversation()
    attempts = PhaseAttempts("implement", "goal_implemented", conversation, idle_limit=3)
    pattern = [True, False, True, True, False, True, False]
    ran = 0
    for work in pattern:
        if not attempts.open:
            break
        _attempt(attempts, conversation, work=work)
        ran += 1
    assert not attempts.open
    assert ran == len(pattern) and (attempts.idle, attempts.working) == (3, 4)
    assert attempts.reason() == "implement phase never called goal_implemented() in 3 attempts"


def test_the_reminder_depends_on_what_the_last_attempt_did() -> None:
    conversation = _Conversation()
    attempts = PhaseAttempts("implement", "goal_implemented", conversation)
    _attempt(attempts, conversation, work=True)
    attempts.begin()
    assert attempts.reminder("goal_implemented(summary, files)") == (
        "Continue the work. Call goal_implemented(summary, files) when this phase is complete."
    )
    conversation.emit("turn_complete")
    attempts.begin()
    assert attempts.reminder("goal_implemented(summary, files)").startswith(
        "You have not called goal_implemented(summary, files). If the work is done, call it now;"
    )


def test_a_file_change_counts_as_work_and_the_watcher_leaves_with_the_turn() -> None:
    conversation = _Conversation()
    attempts = PhaseAttempts("implement", "goal_implemented", conversation)
    attempts.begin()
    assert len(conversation.subscribers) == 1
    conversation.emit("file_modified")
    conversation.emit("turn_complete")
    # A phase method that returns after its transition never calls ``open`` again.
    assert conversation.subscribers == []
    assert attempts.open and attempts.working == 1


def test_without_a_conversation_every_attempt_is_idle() -> None:
    attempts = PhaseAttempts("clarify", "complete_clarification", None, idle_limit=2)
    count = 0
    while attempts.open:
        attempts.begin()
        count += 1
    assert count == 2


@pytest.mark.parametrize(
    ("configured", "used"),
    [
        (5, 5),
        (1, 1),
        (9, 9),
        (500, MAX_PHASE_ATTEMPTS),
        (0, 5),
        (-3, 5),
        (True, 5),
        ("7", 5),
        (None, 5),
    ],
)
def test_a_configured_budget_is_bounded_and_falls_back(configured: object, used: int) -> None:
    assert bounded_phase_attempts(configured) == used


class _Interactive:
    """An interactive broker that answers the next question as scripted."""

    def __init__(self, response: ApprovalResponse) -> None:
        self.response = response
        self.asked: list[ApprovalRequest] = []

    async def request_approval(self, req: ApprovalRequest) -> ApprovalResponse:
        self.asked.append(req)
        return self.response

    def reset_turn_memory(self) -> None: ...

    def respond(self, allowed: bool, **_kwargs: object) -> bool:
        return False

    def respond_for_request(self, request_id: str, allowed: bool, **_kwargs: object) -> bool:
        return False


class _Unattended:
    """A broker with no way for a person to answer (headless, background, replay)."""

    def __init__(self) -> None:
        self.asked = 0

    async def request_approval(self, req: ApprovalRequest) -> ApprovalResponse:
        self.asked += 1
        return ApprovalResponse(allowed=False)

    def reset_turn_memory(self) -> None: ...


def _answered(choice: str) -> ApprovalResponse:
    return ApprovalResponse(allowed=True, message=json.dumps({"exhausted": choice}))


@pytest.mark.parametrize(
    ("answer", "choice"),
    [
        ("Keep trying", "continue"),
        ("Skip this goal", "skip"),
        ("Stop and save the run", "stop"),
        ("something the person typed", "stop"),
    ],
)
async def test_each_answer_means_what_it_says(answer: str, choice: str) -> None:
    broker = _Interactive(_answered(answer))
    got = await ask_before_giving_up(
        broker, workflow="goal_flow", reason="implement phase gave up", can_skip=True
    )
    assert got == choice
    (request,) = broker.asked
    (question,) = request.tool_input["questions"]
    assert question["text"] == "goal_flow: implement phase gave up. What should it do?"
    assert question["options"] == ["Keep trying", "Skip this goal", "Stop and save the run"]


async def test_skip_is_offered_only_where_a_goal_can_be_skipped() -> None:
    broker = _Interactive(_answered("Skip this goal"))
    got = await ask_before_giving_up(broker, workflow="goal_flow", reason="r", can_skip=False)
    assert got == "stop"
    (question,) = broker.asked[0].tool_input["questions"]
    assert question["options"] == ["Keep trying", "Stop and save the run"]


@pytest.mark.parametrize(
    "response",
    [
        ApprovalResponse(allowed=False),
        ApprovalResponse(allowed=False, timed_out=True),
    ],
    ids=["cancelled", "timed out"],
)
async def test_no_answer_means_stop(response: ApprovalResponse) -> None:
    got = await ask_before_giving_up(
        _Interactive(response), workflow="goal_flow", reason="r", can_skip=True
    )
    assert got == "stop"


async def test_an_unattended_session_is_not_asked() -> None:
    broker = _Unattended()
    assert await ask_before_giving_up(broker, workflow="w", reason="r", can_skip=True) == "stop"
    assert await ask_before_giving_up(None, workflow="w", reason="r", can_skip=True) == "stop"
    assert broker.asked == 0
