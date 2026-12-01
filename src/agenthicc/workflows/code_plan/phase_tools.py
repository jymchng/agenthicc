"""Phase-specific workflow tools injected into agent turns (PRD-88).

Tools created here are closures over shared asyncio state so the workflow
runner can observe their side-effects after _run_agent_turn returns.

Usage (inside WorkflowRunner._run_phase for planner phases)::

    plan_event = asyncio.Event()
    plan_data  = {}
    extra = make_planner_tools(approval_svc, plan_event, plan_data)
    filtered   = filtered + extra          # inject into this phase only
    await _run_agent_turn(..., extra_tools=filtered, ...)
    if plan_event.is_set():
        final_plan = plan_data["plan"]     # written by finalize_plan()
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agenthicc.tools.approval import ApprovalBroker


_QuestionInput = dict[str, str | list[str]]


def _normalize_execute_mode(value: object) -> str:
    """Return the only two modes permitted by the plan approval handoff."""
    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized == "yolo":
            return "Yolo"
        if normalized == "safe":
            return "Safe"
    return "Safe"


def _transition_failure(
    error: str,
    fix: str,
    **extra: object,
) -> dict[str, object]:
    """Return an actionable failure result for a rejected phase handoff."""

    return {
        "ok": False,
        "error": error,
        "fix": fix,
        "message": f"{error} Fix: {fix}",
        **extra,
    }


def make_planner_tools(
    approval_svc: ApprovalBroker | None,
    plan_event: asyncio.Event,
    plan_data: dict[str, object],
    exit_event: asyncio.Event | None = None,
) -> list[Callable[..., object]]:
    """Return [request_plan_approval, finalize_plan] as @tool()-decorated callables.

    All three objects close over shared state so the workflow runner can
    observe the outcome without parsing LLM text:

      approval_state  — tracks whether the most recent request_plan_approval
                        call returned approved=True.  finalize_plan refuses
                        to proceed when this is False, forcing the model to
                        seek (and receive) approval before handing off.
      plan_data       — written by finalize_plan when approval is confirmed.
      plan_event      — set by finalize_plan; observed by _run_phase.

    approval_svc=None → request_plan_approval auto-approves (headless/tests).
    """
    # NOTE: no ``from __future__ import annotations`` in this scope —
    # @tool() reads real annotations at decoration time.
    from lauren_ai._tools import tool as _tool
    from agenthicc.tools.capabilities import tool_control

    # Shared approval gate — updated by request_plan_approval, read by finalize_plan.
    approval_state: dict[str, object] = {"granted": False, "execute_mode": "Safe"}

    @tool_control
    @_tool()
    async def request_plan_approval(plan: str) -> dict[str, object]:
        """Request human review of the proposed plan via the Plan Approval overlay.

        Show the plan to the user and wait for their decision.
        Returns whether the plan was approved and any written feedback.

        If the response is not approved, revise the plan and call this tool
        again.  Only call finalize_plan() after receiving approved=True.

        Args:
            plan: The complete plan text to present to the user.
        """
        if not isinstance(plan, str) or not plan.strip():
            return _transition_failure(
                "The planning transition was rejected: plan must be a non-empty string.",
                "Provide the complete implementation plan, then call request_plan_approval(plan) again.",
                approved=False,
            )

        if approval_svc is None:
            approval_state["granted"] = True
            approval_state["execute_mode"] = "Safe"
            return {
                "ok": True,
                "approved": True,
                "execute_mode": "Safe",
                "feedback": "The plan is approved. Call finalize_plan() now to hand off to the execution phase.",
            }

        from agenthicc.tools.approval import ApprovalRequest

        req = ApprovalRequest(
            tool_name="Plan Review",
            tool_use_id=uuid.uuid4().hex,
            tool_input={"plan": plan},
            capabilities=frozenset(),  # human approval request; no tool side effect
            event=asyncio.Event(),
            kind="plan_review",  # → PlanApprovalOverlay in tui_session.py
            mode_options=("Safe", "Yolo"),
        )
        try:
            response = await approval_svc.request_approval(req)
        except Exception as exc:  # noqa: BLE001
            approval_state["granted"] = False
            return _transition_failure(
                f"Plan approval could not be requested: {type(exc).__name__}: {exc}",
                "Resolve the approval-service error, then call request_plan_approval(plan) again.",
                approved=False,
            )
        # Always update the gate so each rejection correctly resets it. Older
        # approval adapters do not return a mode; Safe is the fail-closed
        # default for those responses and for headless approval.
        selected_mode = _normalize_execute_mode(getattr(response, "mode", None))
        approval_state["granted"] = response.allowed
        approval_state["execute_mode"] = selected_mode if response.allowed else "Safe"
        feedback = response.message or ""
        if response.allowed:
            suffix = (
                "The plan is approved. Call finalize_plan() now to hand off to the execution phase."
            )
            feedback = f"{feedback}\n\n{suffix}" if feedback else suffix
        if response.allowed:
            return {
                "ok": True,
                "approved": True,
                "execute_mode": selected_mode,
                "feedback": feedback,
            }
        return _transition_failure(
            "The plan approval request was rejected; the plan cannot advance yet.",
            "Revise the plan using the review feedback, then call request_plan_approval(plan) again. "
            "Call finalize_plan() only after approved=True.",
            approved=False,
            feedback=feedback,
        )

    @tool_control
    @_tool()
    async def finalize_plan(plan: str) -> dict[str, object]:
        """Finalize the approved plan and signal transition to execution.

        Call this ONLY after request_plan_approval has returned approved=True.
        Writes the plan to the workflow context and exits the planning phase.

        This tool will refuse with an error if the plan has not been approved —
        call request_plan_approval() first and ensure it returns approved=True.

        Args:
            plan: The final, approved plan text.
        """
        if not isinstance(plan, str) or not plan.strip():
            return _transition_failure(
                "The planning transition was rejected: finalized plan must be non-empty.",
                "Provide the complete approved plan, then call finalize_plan(plan) again.",
            )
        if approval_state.get("granted") is not True:
            return _transition_failure(
                "The plan has not been approved, so the phase cannot advance.",
                "Call request_plan_approval(plan) first and call finalize_plan(plan) only after it returns approved=True.",
            )
        plan_data["plan"] = plan.strip()
        plan_data["execute_mode"] = approval_state.get("execute_mode", "Safe")
        plan_event.set()
        return {
            "ok": True,
            "message": (
                "Plan finalized and handed to the execution phase. "
                "Your role in the planning phase is now complete — do not call any more tools "
                "and do not begin implementing. "
                "Write a single short acknowledgment (one or two sentences) confirming the plan "
                "is ready, then stop. The system will automatically start the execution phase."
            ),
        }

    tools: list[Callable[..., object]] = [request_plan_approval, finalize_plan]

    if exit_event is not None:
        _exit_event = exit_event

        @tool_control
        @_tool()
        async def exit_code_plan() -> dict[str, object]:
            """Exit the code_plan workflow immediately without producing a plan.

            Call this when the user's request does not require planning,
            execution, or review — for example: a question, an explanation
            request, a read-only query, or an intent too vague to turn into
            concrete implementation steps.

            After calling this tool, write a short conversational reply to the
            user explaining what you can help with instead.

            Do NOT call this if the task is executable but complex or
            unfamiliar — that is exactly what planning is for.
            """
            _exit_event.set()
            return {"accepted": True}

        tools.append(exit_code_plan)

    return tools


def make_executor_tools(
    execute_event: asyncio.Event,
    execute_data: dict[str, object],
) -> list[Callable[..., object]]:
    """Return [mark_execute_complete] as a @tool()-decorated callable.

    Closes over shared asyncio state so WorkflowRunner._run_phase can detect
    whether the agent explicitly finished execution:

      execute_event — set by mark_execute_complete; checked by _run_phase.
      execute_data  — {"summary": str} written by mark_execute_complete.

    If the agent turn ends without calling mark_execute_complete (abrupt end,
    max_turns exhausted, tool error), execute_event remains unset and _run_phase
    returns approved=False, which retries the execute phase via on_reject="execute".
    """
    from lauren_ai._tools import tool as _tool
    from agenthicc.tools.capabilities import tool_control

    @tool_control
    @_tool()
    async def mark_execute_complete(summary: str) -> dict[str, object]:
        """Signal that all implementation tasks are finished.

        Call this ONLY when every file has been written, every function
        implemented, and the code is ready for the review phase.

        Do NOT call this if you still have outstanding implementation tasks.
        The system will automatically start the review phase after you call
        this tool.  Do NOT call it more than once.

        Args:
            summary: One or two sentences describing what was implemented.
        """
        if not isinstance(summary, str) or not summary.strip():
            return _transition_failure(
                "The execution transition was rejected: completion summary must be non-empty.",
                "Finish all implementation work and call mark_execute_complete(summary) with a concise summary of what changed.",
            )
        execute_data["summary"] = summary.strip()
        execute_event.set()
        return {
            "ok": True,
            "message": (
                "Implementation marked complete and handed to the review phase. "
                "Write a single short confirmation (one sentence) and stop — "
                "do not continue implementing. The review phase will start automatically."
            ),
        }

    return [mark_execute_complete]


def make_reviewer_tools(
    review_event: asyncio.Event,
    review_data: dict[str, object],
) -> list[Callable[..., object]]:
    """Return [approve_review, reject_review] as @tool()-decorated callables.

    Replaces XML-tag output parsing for the review phase.  The agent calls
    one of these tools to signal its decision; the transition is unambiguous
    regardless of how the agent phrases its reasoning.

      review_event — set by either tool; checked by _run_phase after the turn.
      review_data  — {"action": "approve"|"reject", "summary": str, "reason": str}.
    """
    from lauren_ai._tools import tool as _tool
    from agenthicc.tools.capabilities import tool_control

    @tool_control
    @_tool()
    async def approve_review(summary: str) -> dict[str, object]:
        """Signal that the implementation passes review and is ready to summarize.

        Call this when all tests pass and the code is correct.  The workflow
        will move to the summary phase automatically.

        Do NOT call this if you found any issues — call reject_review instead.

        Args:
            summary: One or two sentences describing what was verified.
        """
        if not isinstance(summary, str) or not summary.strip():
            return _transition_failure(
                "The review transition was rejected: approval summary must be non-empty.",
                "Describe the verification evidence and call approve_review(summary) again.",
            )
        review_data["action"] = "approve"
        review_data["summary"] = summary.strip()
        review_event.set()
        return {
            "ok": True,
            "message": (
                "Review approved.  Transitioning to the summary phase.  "
                "Write one sentence confirming the approval and stop."
            ),
        }

    @tool_control
    @_tool()
    async def reject_review(reason: str) -> dict[str, object]:
        """Signal that the implementation has issues that must be fixed.

        Call this when tests fail or the code is incorrect.  The workflow
        will return to the execution phase automatically.

        Do NOT call this if the implementation is correct — call approve_review instead.

        Args:
            reason: One or two sentences describing exactly what needs to be fixed.
        """
        if not isinstance(reason, str) or not reason.strip():
            return _transition_failure(
                "The review rejection was rejected: a non-empty reason is required.",
                "Describe the concrete issue that must be fixed and call reject_review(reason) again.",
            )
        review_data["action"] = "reject"
        review_data["reason"] = reason.strip()
        review_event.set()
        return {
            "ok": True,
            "message": (
                "Review rejected.  Transitioning back to the execution phase.  "
                "Write one sentence summarising the issue and stop."
            ),
        }

    return [approve_review, reject_review]


def _validate_questions(questions: object) -> list[str]:
    """Return a list of human-readable problem strings, empty when valid."""
    if not isinstance(questions, list) or not questions:
        return ["questions must be a non-empty list"]
    problems: list[str] = []
    for i, q in enumerate(questions):
        if not isinstance(q, dict):
            problems.append(f"question[{i}] must be a dict, got {type(q).__name__}")
            continue
        if not q.get("id"):
            problems.append(f"question[{i}] missing required key 'id'")
        if not q.get("text"):
            problems.append(f"question[{i}] missing required key 'text'")
        opts = q.get("options")
        if not opts:
            problems.append(f"question[{i}] missing required key 'options'")
        elif not isinstance(opts, list) or len(opts) == 0:
            problems.append(f"question[{i}].options must be a non-empty list of strings")
        if "recommended" in q and (
            not isinstance(q["recommended"], str)
            or not isinstance(opts, list)
            or q["recommended"] not in opts
        ):
            problems.append(
                f"question[{i}].recommended must be exactly one of that question's options"
            )
    return problems


def _recommended_answers(questions: list[_QuestionInput]) -> dict[str, str]:
    """The recommended option of each question that names one, keyed by question id.

    Only called on validated questions, so a recommendation is one of the options.
    """
    answers: dict[str, str] = {}
    for item in questions:
        recommended = item.get("recommended")
        if isinstance(recommended, str):
            answers[str(item.get("id", ""))] = recommended
    return answers


def _timeout_message(recommended: dict[str, str], unanswered: list[str]) -> str:
    """What the agent is told to do when the user did not answer in time."""
    closing = (
        "Tell the user which answers you assumed, and do not ask the same question "
        "again solely because it timed out."
    )
    if recommended and not unanswered:
        return (
            "The user did not answer before the configured deadline. Continue with "
            "your recommended answers, given in `recommended_answers`. " + closing
        )
    return (
        "The user did not answer before the configured deadline. Continue with your "
        "recommended answers, given in `recommended_answers`; for the questions in "
        "`unanswered`, which had no recommendation, choose the safest reasonable "
        "option from the available context. " + closing
    )


def _question_fingerprint(questions: list[_QuestionInput]) -> str:
    """Hash only bounded question structure, never question text or answers."""
    identity = [
        {
            "id": str(item.get("id", "")),
            "option_count": len(item.get("options", []))
            if isinstance(item.get("options"), list)
            else 0,
        }
        for item in questions
        if isinstance(item, dict)
    ][:32]
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def _response_field(response: object, name: str, default: object = None) -> object:
    """Read additive response fields from current and legacy adapters."""
    try:
        return object.__getattribute__(response, name)
    except AttributeError:
        return default


def make_questions_tool(
    approval_svc: ApprovalBroker | None,
    metadata: dict[str, object] | None = None,
) -> list[Callable[..., object]]:
    """Return [ask_user] as a @tool()-decorated callable.

    ask_user() presents a QuestionsOverlay to the user and blocks until all
    questions are answered.  Returns a dict mapping question id → answer string.

    approval_svc=None → returns a structured cancellation immediately (headless/tests).
    """
    from lauren_ai._tools import tool as _tool
    from agenthicc.tools.capabilities import tool_control

    @tool_control
    @_tool()
    async def ask_user(questions: list[_QuestionInput]) -> dict[str, object]:
        """Present the user with a set of questions and collect their answers.

        Each question must be a dict with:
          - "id"      (str)  — key in the returned answer dict
          - "text"    (str)  — question shown to the user
          - "options" (list) — selectable choices as plain strings
          - "recommended" (str, optional) — the option you recommend, copied
            exactly from "options". Give one whenever you have a preference:
            the user sees it marked, and it is what you continue with if they
            do not answer in time.

        A free-text fallback ("Other — type your answer") is always added
        automatically — do not include it in options.

        Returns a dict mapping each question id to the answer string, or
        {"cancelled": True} if the user cancels. The wait is bounded, five
        minutes by default, in the foreground and in a background session. If
        it returns timed_out, continue with "recommended_answers" (question id
        → your recommended option); for the ids in "unanswered", which had no
        recommendation, choose the safest reasonable option. State what you
        assumed. A timeout is not the user's answer and approves nothing. In a
        background session a later message may bring the operator's late
        answers.

        On invalid input returns {"error": ..., "problems": [...]} so you
        can correct the format and retry.

        Example:
            ask_user([
                {
                    "id": "language",
                    "text": "Which language should we use?",
                    "options": ["Python", "TypeScript", "Go"],
                    "recommended": "Python"
                },
                {
                    "id": "framework",
                    "text": "Which framework?",
                    "options": ["FastAPI", "Django", "Flask"]
                }
            ])

        Args:
            questions: list of {id, text, options, recommended?} dicts.
        """
        if metadata is not None and isinstance(questions, list):
            previous_count = metadata.get("asked_count", 0)
            asked_count = previous_count if isinstance(previous_count, int) else 0
            metadata["asked_count"] = asked_count + 1
            metadata["question_ids"] = [
                str(item.get("id", ""))
                for item in questions
                if isinstance(item, dict) and isinstance(item.get("id"), str)
            ][:32]
            metadata["question_count"] = len(questions)

        if approval_svc is None:
            if metadata is not None:
                metadata["status"] = "unavailable"
            return {"cancelled": True}

        problems = _validate_questions(questions)
        if problems:
            if metadata is not None:
                metadata["status"] = "invalid"
            return {
                "error": "invalid questions format — fix the problems below and retry",
                "problems": problems,
                "expected_format": {
                    "id": "str",
                    "text": "str",
                    "options": ["str", "...at least one option"],
                    "recommended": "optional str, exactly one of options",
                },
            }

        import asyncio as _asyncio
        import uuid as _uuid
        import json as _json
        from agenthicc.tools.approval import ApprovalRequest

        req = ApprovalRequest(
            tool_name="Questions",
            tool_use_id=_uuid.uuid4().hex,
            tool_input={"questions": questions},
            capabilities=frozenset(),  # human question; no tool side effect
            event=_asyncio.Event(),
            kind="questions",
            question_fingerprint=_question_fingerprint(questions),
        )
        response = await approval_svc.request_approval(req)
        if _response_field(response, "timed_out", False) is True:
            recommended = _recommended_answers(questions)
            unanswered = [
                str(item.get("id", ""))
                for item in questions
                if str(item.get("id", "")) not in recommended
            ]
            if metadata is not None:
                metadata["status"] = "timed_out"
                metadata["fallback_required"] = True
                metadata["recommended_count"] = len(recommended)
            return {
                "timed_out": True,
                # A decision is still owed only for a question with no recommendation.
                "decision_required": bool(unanswered),
                "recommended_answers": recommended,
                "unanswered": unanswered,
                "request_id": _response_field(response, "request_id") or req.request_id,
                "timeout_s": _response_field(response, "timeout_s"),
                "repeated_timeout": _response_field(response, "repeated_timeout", False),
                "message": _timeout_message(recommended, unanswered)
                if recommended
                else _response_field(response, "message", "")
                or (
                    "The user did not answer before the configured deadline; "
                    "choose the safest reasonable option, state the assumption, "
                    "and do not ask the same question again solely because it timed out."
                ),
            }
        if not response.allowed:
            if metadata is not None:
                metadata["status"] = _response_field(response, "outcome", "") or "cancelled"
            return {"cancelled": True}
        try:
            decoded = _json.loads(response.message)
            if isinstance(decoded, dict) and all(isinstance(key, str) for key in decoded):
                if metadata is not None:
                    metadata["status"] = "answered"
                    metadata["answered_count"] = len(decoded)
                return {key: value for key, value in decoded.items()}
            if metadata is not None:
                metadata["status"] = "invalid_answer"
            return {"error": "answers must be a JSON object"}
        except Exception:  # noqa: BLE001
            if metadata is not None:
                metadata["status"] = "invalid_answer"
            return {"error": "failed to parse answers"}

    return [ask_user]
