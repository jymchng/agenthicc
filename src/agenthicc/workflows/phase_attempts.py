"""How many times a phase is tried before its workflow gives up (PRD-275).

A phase turn that ends without its transition tool is one of two things:

- the agent only talked (no tool ran): it forgot the tool, and repeating the
  reminder a few times is the right response;
- the agent was working (tools ran) and the turn ended, usually at its turn
  limit: it should simply continue, and that must not use up the small budget
  that guards against the first case.

:class:`PhaseAttempts` keeps the two counts apart.  It observes the attempt
through the conversation events the runtime writes, never through the model's
own account of what it did.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal, Protocol, cast

from agenthicc.workflows.phase_lifecycle import announce_phase_retry, phase_exhausted_reason

if TYPE_CHECKING:
    from agenthicc.tools.approval import ApprovalBroker
    from agenthicc.tui.conversation_store import ConversationEvent

__all__ = [
    "DEFAULT_PHASE_ATTEMPTS",
    "MAX_PHASE_ATTEMPTS",
    "ExhaustionChoice",
    "PhaseAttempts",
    "ask_before_giving_up",
    "bounded_phase_attempts",
]

DEFAULT_PHASE_ATTEMPTS: Final[int] = 5
"""Attempts in which the agent ran no tool before a phase gives up."""

MAX_PHASE_ATTEMPTS: Final[int] = 20
"""The most a configuration may raise :data:`DEFAULT_PHASE_ATTEMPTS` to."""

_PROGRESS_FACTOR: Final[int] = 3
"""Working attempts allowed per idle attempt: 15 for the default budget."""

_WORK_EVENTS: Final[frozenset[str]] = frozenset({"tool_complete", "file_modified"})

ExhaustionChoice = Literal["continue", "skip", "stop"]


class _AttemptProgress(Protocol):
    """Where the attempt in progress is reported, for the status line and the pause row."""

    def note_attempt(self, attempt: int, limit: int) -> None: ...


class _Conversation(Protocol):
    """The part of the TUI conversation store an attempt is observed through."""

    def append_event(
        self, kind: str, payload: dict[str, object], *, event_id: str | None = None
    ) -> object: ...

    def on_event(self, fn: Callable[[ConversationEvent], None]) -> Callable[[], None]: ...


def bounded_phase_attempts(value: object) -> int:
    """A configured budget as a usable number; anything invalid is the default."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        return DEFAULT_PHASE_ATTEMPTS
    return min(value, MAX_PHASE_ATTEMPTS)


@dataclass
class PhaseAttempts:
    """The attempt budget of one visit to one phase.

    Use it as the loop of a phase::

        attempts = PhaseAttempts("implement", "goal_implemented", conversation)
        while attempts.open:
            first = attempts.begin()
            await run_phase(text=intent if first else attempts.reminder("goal_implemented(…)"))
            if transitioned:
                return next_state
        fail_reason = attempts.reason()

    ``conversation`` may be ``None`` (a runner built without a TUI store): no
    attempt can then be seen to work, and every attempt counts as idle.
    """

    phase: str
    expected_tool: str
    conversation: _Conversation | None = None
    idle_limit: int = DEFAULT_PHASE_ATTEMPTS
    #: The run's handle (UXR-04): told each attempt's number, so the status line
    #: says ``attempt 4 of 5`` and a pause names the attempt it paused in.
    progress: _AttemptProgress | None = None
    idle: int = 0
    working: int = 0
    _started: bool = field(default=False, repr=False)
    _worked: bool = field(default=False, repr=False)
    _last_worked: bool = field(default=False, repr=False)
    _stop_watching: Callable[[], None] | None = field(default=None, repr=False)

    @property
    def working_limit(self) -> int:
        """Attempts that ran tools allowed before the phase gives up anyway."""
        return self.idle_limit * _PROGRESS_FACTOR

    @property
    def open(self) -> bool:
        """Settle the attempt that just ended; True while another may start."""
        self._settle()
        return self.idle < self.idle_limit and self.working < self.working_limit

    def begin(self) -> bool:
        """Start an attempt and announce a retry.  True for the first attempt."""
        self._settle()
        first = self.idle == 0 and self.working == 0
        if not first:
            self._announce()
        if self.progress is not None:
            self.progress.note_attempt(self.idle + 1, self.idle_limit)
        self._started = True
        self._worked = False
        if self.conversation is not None:
            self._stop_watching = self.conversation.on_event(self._observe)
        return first

    def reminder(self, call: str) -> str:
        """The message that opens a retried attempt; *call* is the tool with its arguments."""
        if self._last_worked:
            return f"Continue the work. Call {call} when this phase is complete."
        return (
            f"You have not called {call}. If the work is done, call it now; "
            "if it is not, continue the work and call it when it is."
        )

    def reason(self) -> str:
        """Why the phase gave up, for the workflow's ``fail_reason``."""
        self._settle()
        if self.working >= self.working_limit:
            return (
                f"{self.phase} phase kept working for {self.working} attempts "
                f"without calling {self.expected_tool}()"
            )
        return phase_exhausted_reason(self.phase, self.expected_tool, self.idle)

    def _observe(self, event: ConversationEvent) -> None:
        if event.kind in _WORK_EVENTS:
            self._worked = True
        elif event.kind == "turn_complete":
            # The attempt's turn is over: stop listening so a returned phase
            # method leaves no subscriber behind.
            self._unwatch()

    def _unwatch(self) -> None:
        if self._stop_watching is not None:
            self._stop_watching()
            self._stop_watching = None

    def _settle(self) -> None:
        if not self._started:
            return
        self._started = False
        self._unwatch()
        self._last_worked = self._worked
        if self._worked:
            self.working += 1
        else:
            self.idle += 1

    def _announce(self) -> None:
        if self.conversation is None:
            return
        if self._last_worked:
            self.conversation.append_event(
                "system",
                {
                    "text": (
                        f"⟳ {self.phase}: continuing ({self.working} of {self.working_limit}); "
                        f"the turn ended before {self.expected_tool}() was called"
                    )
                },
            )
            return
        announce_phase_retry(
            self.conversation,
            phase=self.phase,
            attempt=self.idle + 1,
            max_attempts=self.idle_limit,
            expected_tool=self.expected_tool,
        )


async def ask_before_giving_up(
    approvals: ApprovalBroker | None,
    *,
    workflow: str,
    reason: str,
    can_skip: bool,
) -> ExhaustionChoice:
    """Ask the person what to do with a phase that gave up; ``stop`` when nobody answers.

    Only an interactive broker is asked.  Headless, background and replay
    sessions, a cancelled or timed-out question, and an answer that is not one
    of the offered choices all mean ``stop``: the run pauses with its reason.
    """
    from agenthicc.tools.approval import InteractiveApprovals

    if not isinstance(approvals, InteractiveApprovals):
        return "stop"
    from agenthicc.workflows.code_plan.phase_tools import make_questions_tool

    choices: dict[str, ExhaustionChoice] = {"Keep trying": "continue"}
    if can_skip:
        choices["Skip this goal"] = "skip"
    choices["Stop and save the run"] = "stop"
    # The factory is typed for the tool registry (``Callable[..., object]``); the
    # one tool it returns is the async ``ask_user(questions)`` defined beside it.
    ask_user = cast(
        "Callable[[list[dict[str, object]]], Awaitable[dict[str, object]]]",
        make_questions_tool(approvals)[0],
    )
    answers = await ask_user(
        [
            {
                "id": "exhausted",
                "text": f"{workflow}: {reason}. What should it do?",
                "options": list(choices),
            }
        ]
    )
    answer = answers.get("exhausted")
    return choices.get(answer, "stop") if isinstance(answer, str) else "stop"
