"""A question's recommended option: shown to the person, and used when nobody answers in time."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from rich.console import Console

from agenthicc.background import (
    BackgroundInteractionInbox,
    BackgroundSession,
    BackgroundStore,
    SessionStatus,
)
from agenthicc.background.settings import BackgroundSettings
from agenthicc.background.worker import BackgroundApprovalService
from agenthicc.tools.approval import ApprovalRequest, ApprovalService
from agenthicc.tui.cbreak_reader import Key
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.workspace.agents_hub.answer import AnswerView, form_for_item
from agenthicc.tui.workspace.overlays.questions import QuestionsOverlay
from agenthicc.tui.workspace.question_form import RECOMMENDED_MARK, Question, QuestionForm
from agenthicc.workflows.code_plan.phase_tools import make_questions_tool

pytestmark = pytest.mark.unit

LANGUAGE = {
    "id": "language",
    "text": "Which language?",
    "options": ["Go", "Python", "Rust"],
    "recommended": "Python",
}
FRAMEWORK = {"id": "framework", "text": "Which framework?", "options": ["FastAPI", "Flask"]}


def _foreground(timeout_s: float = 0.02) -> tuple[AppState, ApprovalService]:
    app = AppState.create()
    return app, ApprovalService(app, question_timeout_s=timeout_s)


# ── the tool ─────────────────────────────────────────────────────────────────


async def test_a_timed_out_question_returns_the_recommended_answers() -> None:
    _app, service = _foreground()
    metadata: dict[str, object] = {}
    ask = make_questions_tool(service, metadata)[0]

    result = await asyncio.wait_for(ask([LANGUAGE]), timeout=5)

    assert result["timed_out"] is True
    assert result["recommended_answers"] == {"language": "Python"}
    assert result["unanswered"] == []
    # Every question had a recommendation, so no further decision is owed.
    assert result["decision_required"] is False
    assert "recommended_answers" in str(result["message"])
    assert "unanswered" not in str(result["message"])
    # A timeout is never reported as the person's answer.
    assert "language" not in result
    assert metadata["status"] == "timed_out" and metadata["recommended_count"] == 1


async def test_a_question_without_a_recommendation_is_listed_as_unanswered() -> None:
    _app, service = _foreground()
    ask = make_questions_tool(service)[0]

    result = await asyncio.wait_for(ask([LANGUAGE, FRAMEWORK]), timeout=5)

    assert result["recommended_answers"] == {"language": "Python"}
    assert result["unanswered"] == ["framework"]
    assert result["decision_required"] is True
    assert "`unanswered`" in str(result["message"])


async def test_with_no_recommendation_at_all_the_agent_still_decides() -> None:
    _app, service = _foreground()
    ask = make_questions_tool(service)[0]

    result = await asyncio.wait_for(ask([FRAMEWORK]), timeout=5)

    assert result["recommended_answers"] == {}
    assert result["unanswered"] == ["framework"]
    assert result["decision_required"] is True
    assert "safest reasonable option" in str(result["message"])


async def test_an_answer_given_in_time_wins_over_the_recommendation() -> None:
    app, service = _foreground(timeout_s=30)
    ask = make_questions_tool(service)[0]
    task = asyncio.create_task(ask([LANGUAGE]))
    for _ in range(200):
        if app.pending_approval() is not None:
            break
        await asyncio.sleep(0.005)
    request = app.pending_approval()
    assert request is not None

    service.respond_for_request(request.request_id, True, message=json.dumps({"language": "Rust"}))

    assert await asyncio.wait_for(task, timeout=5) == {"language": "Rust"}


@pytest.mark.parametrize("recommended", ["Java", "python", "", 1, ["Python"], None])
async def test_a_recommendation_that_is_not_an_option_is_refused(recommended: object) -> None:
    app, service = _foreground()
    ask = make_questions_tool(service)[0]

    result = await ask([{**LANGUAGE, "recommended": recommended}])

    assert result["problems"] == [
        "question[0].recommended must be exactly one of that question's options"
    ]
    assert "recommended" in result["expected_format"]
    assert app.pending_approval() is None  # nothing was shown


def test_the_tool_tells_the_model_about_the_recommended_key() -> None:
    ask = make_questions_tool(None)[0]
    described = str(getattr(ask, "__doc__", ""))
    assert '"recommended"' in described and "recommended_answers" in described


# ── the form and the foreground dialog ───────────────────────────────────────


def test_the_form_starts_on_the_recommended_option() -> None:
    form = QuestionForm(Question.parse_all([LANGUAGE, FRAMEWORK]))

    assert form.questions[0].recommended == "Python"
    assert form.recommended_index(0) == 1 and form.states[0].cursor == 1
    assert form.questions[1].recommended == ""
    assert form.recommended_index(1) == -1 and form.states[1].cursor == 0
    assert form.has_recommendation is True


def test_a_recommendation_naming_no_option_is_not_shown() -> None:
    form = QuestionForm(Question.parse_all([{**LANGUAGE, "recommended": "Java"}]))

    assert form.questions[0].recommended == ""
    assert form.has_recommendation is False and form.states[0].cursor == 0


def _overlay(
    questions: list[dict[str, object]], timeout_s: float = 300.0
) -> tuple[QuestionsOverlay, list[dict[str, object]]]:
    responses: list[dict[str, object]] = []

    class _Service:
        def respond(self, **kwargs: object) -> None:
            responses.append(dict(kwargs))

    request = ApprovalRequest(
        tool_name="ask_user",
        tool_use_id="ask-1",
        tool_input={"questions": questions},
        capabilities=frozenset(),
        event=asyncio.Event(),
        kind="questions",
        timeout_s=timeout_s,
    )
    overlay = QuestionsOverlay(request, _Service(), lambda: None)  # type: ignore[arg-type]
    overlay.on_mount()
    overlay.set_viewport(100, 30)
    return overlay, responses


def _text(overlay: QuestionsOverlay) -> str:
    console = Console(record=True, width=100, height=30, file=open(os.devnull, "w"))
    console.print(overlay.render())
    return console.export_text()


def test_the_dialog_marks_the_recommended_option_and_says_what_the_deadline_does() -> None:
    overlay, _responses = _overlay([LANGUAGE])

    shown = _text(overlay)

    assert f"Python {RECOMMENDED_MARK}" in shown
    assert f"Go {RECOMMENDED_MARK}" not in shown and f"Rust {RECOMMENDED_MARK}" not in shown
    assert "Answer within 5 min, or the agent uses its recommended options." in shown


def test_without_a_recommendation_the_dialog_reads_as_before() -> None:
    overlay, _responses = _overlay([FRAMEWORK])

    shown = _text(overlay)

    assert RECOMMENDED_MARK not in shown
    assert "Answer within 5 min." in shown and "recommended options" not in shown


def test_enter_accepts_the_recommended_option_as_plain_text() -> None:
    overlay, responses = _overlay([LANGUAGE])

    overlay.handle_key(Key.ENTER, "")

    (response,) = responses
    # The mark is presentation only: the agent receives the option it wrote.
    assert json.loads(str(response["message"])) == {"language": "Python"}


# ── a background session ─────────────────────────────────────────────────────


def _store(tmp_path: Path) -> tuple[BackgroundStore, BackgroundSession]:
    store = BackgroundStore(tmp_path / "background")
    (tmp_path / "project").mkdir()
    session = BackgroundSession.create(
        "wait-session",
        title="waits",
        cwd=str(tmp_path / "project"),
        workflow_name="goal_flow",
        intent="build",
    ).evolve(status=SessionStatus.RUNNING, worker_pid=os.getpid(), lease_token="lease", attempt=3)
    store.create(session)
    return store, session


async def test_a_background_question_times_out_into_the_recommended_answers(
    tmp_path: Path,
) -> None:
    store, session = _store(tmp_path)
    service = BackgroundApprovalService(store, session.session_id, question_timeout_s=0.05)
    ask = make_questions_tool(service)[0]

    result = await asyncio.wait_for(ask([LANGUAGE, FRAMEWORK]), timeout=5)

    assert result["timed_out"] is True
    assert result["recommended_answers"] == {"language": "Python"}
    assert result["unanswered"] == ["framework"]
    # The operator's inbox keeps the recommendation, so a late answer sees it too.
    (item,) = BackgroundInteractionInbox(store).list_items(status="expired")
    assert item.target["questions"][0]["recommended"] == "Python"
    assert "recommended" not in item.target["questions"][1]


async def test_the_hub_answer_view_marks_the_recommended_option(tmp_path: Path) -> None:
    store, session = _store(tmp_path)
    service = BackgroundApprovalService(store, session.session_id, question_timeout_s=30)
    ask = make_questions_tool(service)[0]
    task = asyncio.create_task(ask([LANGUAGE]))
    try:
        for _ in range(300):
            if store.get(session.session_id).status is SessionStatus.WAITING_INPUT:
                break
            await asyncio.sleep(0.01)
        (item,) = BackgroundInteractionInbox(store).list_items(status="pending")

        view = AnswerView(item=item, form=form_for_item(item))
        console = Console(record=True, width=100, height=30, file=open(os.devnull, "w"))
        for line in view.render(100):
            console.print(line)
        shown = console.export_text()

        assert f"Python {RECOMMENDED_MARK}" in shown
        assert view.form.state.cursor == 1
        view.form.choose()
        assert view.response() == {"answers": {"language": "Python"}}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# ── the background deadline ──────────────────────────────────────────────────


def test_the_background_deadline_is_five_minutes_and_never_unbounded(tmp_path: Path) -> None:
    assert BackgroundSettings().question_timeout_s == 300.0
    assert BackgroundSettings.from_mapping({}).question_timeout_s == 300.0
    assert BackgroundSettings.from_mapping({"question_timeout_s": 60}).question_timeout_s == 60.0
    with pytest.raises(ValueError, match="cannot wait with no deadline"):
        BackgroundSettings.from_mapping({"question_timeout_s": 0})

    store = BackgroundStore(tmp_path / "background")
    assert BackgroundApprovalService(store, "session").question_timeout_s == 300.0
    with pytest.raises(ValueError, match="greater than zero"):
        BackgroundApprovalService(store, "session", question_timeout_s=0)
