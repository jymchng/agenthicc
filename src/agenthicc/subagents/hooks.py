"""Subagent start and stop hooks (SUBAGENT-34).

A :class:`SubagentHook` is user-written, trusted extension code that runs at
two points of a worker attempt:

* **start**, before the attempt's first provider turn, and may add context to
  that turn (:meth:`SubagentHook.on_subagent_start`);
* **stop**, when the worker is about to complete, with the evidence the runtime
  observed (never the model's prose); it allows, allows with a note, or refuses
  once (:meth:`SubagentHook.on_subagent_stop`).

lauren-ai's ``ToolHook`` is bound to one tool call and its runner callbacks are
observation only, so neither can carry these points; the pool owns the loop
that runs a worker, and :func:`run_start_hooks` / :func:`run_stop_hooks` are
called from it. This module holds the contract, the matcher and the bounded,
failure-isolated execution. It never touches a worker's policy: a hook receives
data and returns text.

Importing this module is deferred until a hook is registered or a worker runs
with hooks, so the first-prompt module budget does not see it.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from typing import Final, Literal, Protocol, TypeVar

__all__ = [
    "DEFAULT_HOOK_TIMEOUT_S",
    "MAX_HOOK_TIMEOUT_S",
    "START_CONTEXT_LIMIT",
    "START_CONTEXT_TOTAL_LIMIT",
    "STOP_TEXT_LIMIT",
    "HookDecisionKind",
    "HookFailure",
    "HookRecord",
    "StartDecision",
    "StartOutcome",
    "StopDecision",
    "StopEvidence",
    "StopOutcome",
    "StopRefusal",
    "SubagentHook",
    "SubagentHookContext",
    "WorkerHookRunner",
    "extra_run_message",
    "hook_matches",
    "matching_hooks",
    "run_start_hooks",
    "run_stop_hooks",
    "validate_hook",
]

#: One start hook's added context is cut to this many characters.
START_CONTEXT_LIMIT: Final = 4_000
#: All start hooks' added context together is cut to this many characters.
START_CONTEXT_TOTAL_LIMIT: Final = 8_000
#: A stop hook's note or refusal reason is cut to this many characters.
STOP_TEXT_LIMIT: Final = 2_000
#: A hook call may take this long unless the hook says otherwise.
DEFAULT_HOOK_TIMEOUT_S: Final = 30.0
#: The longest a hook may ask to run for.
MAX_HOOK_TIMEOUT_S: Final = 600.0
#: How much of an exception's message a failure record keeps.
_FAILURE_DETAIL_LIMIT: Final = 240

_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

HookEvent = Literal["start", "stop"]
#: What one hook call decided, as a record names it.
HookDecisionKind = Literal[
    "allow",
    "context",
    "note",
    "refuse",
    "refuse_not_honoured",
    "failed_open",
    "failed_closed",
]
StopAction = Literal["allow", "note", "refuse"]


# ── what a hook sees and answers ──────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class StopEvidence:
    """What the runtime observed a worker do. It carries no model text."""

    tool_calls: tuple[str, ...]
    changed_paths: tuple[str, ...]
    blocked_calls: tuple[str, ...]
    #: Provider turns the worker used so far, across every run it made.
    turns: int
    successful_mutations: int
    successful_executions: int
    #: The role's rule: ``mutation``, ``action`` or ``none``.
    completion_evidence: str
    #: Whether the observed work satisfies that rule.
    has_success_evidence: bool
    #: Whether a refusal already gave this attempt its one extra run.
    extra_run_used: bool


@dataclass(frozen=True, slots=True)
class SubagentHookContext:
    """The read-only facts a hook is called with.

    There is deliberately no policy, tool list, approval service or workspace
    policy here: a hook cannot widen what a worker may do.
    """

    event: HookEvent
    pool_id: str
    worker_id: str
    label: str
    agent_type: str
    attempt: int
    depth: int
    #: The task text the worker was given.
    task: str
    #: The pinned workflow's name, or ``""`` for an ordinary worker.
    workflow: str
    #: The directory the worker's tools act in (its own git worktree when it has
    #: one), which is where a hook that runs a command should run it.
    workspace: str
    #: ``None`` at start.
    evidence: StopEvidence | None = None


@dataclass(frozen=True, slots=True)
class StartDecision:
    """A start hook's answer: proceed unchanged, or add context to the first turn."""

    context: str = ""

    @classmethod
    def proceed(cls) -> StartDecision:
        """Add nothing."""
        return cls()

    @classmethod
    def add_context(cls, text: str) -> StartDecision:
        """Add *text* to the attempt's first message, marked as hook-authored."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("add_context needs non-empty text")
        return cls(context=text)


@dataclass(frozen=True, slots=True)
class StopDecision:
    """A stop hook's answer: allow, allow with a note, or refuse with a reason."""

    action: StopAction = "allow"
    text: str = ""

    def __post_init__(self) -> None:
        if self.action not in ("allow", "note", "refuse"):
            raise ValueError(f"unknown stop action {self.action!r}")
        if self.action != "allow" and (not isinstance(self.text, str) or not self.text.strip()):
            raise ValueError(f"a {self.action} needs non-empty text")

    @classmethod
    def allow(cls) -> StopDecision:
        """Let the worker complete."""
        return cls()

    @classmethod
    def note(cls, text: str) -> StopDecision:
        """Let the worker complete and put *text* in front of the parent."""
        return cls("note", text)

    @classmethod
    def refuse(cls, reason: str) -> StopDecision:
        """Send the worker back for one more run, with *reason*."""
        return cls("refuse", reason)


class SubagentHook:
    """Base class for a subagent start/stop hook.

    Subclass it, give it a unique ``name`` and export an instance from an
    extension file's ``SUBAGENT_HOOKS`` list (``~/.agenthicc/tools/*.py`` or the
    project's ``.agenthicc/tools/*.py``; a project file must be trusted).
    Override either method; the defaults do nothing. Hooks run one at a time in
    registration order, are stateless between calls by convention (one instance
    serves every worker), and run with the user's permissions.
    """

    #: Unique; names the hook in records, notes and failures.
    name: str = ""
    #: ``fnmatch`` patterns on the worker's role (``implementer``, ``review*``);
    #: empty matches every worker, nested and workflow workers included.
    agent_types: tuple[str, ...] = ()
    #: How long one call may take, in seconds (``0 < t <= 600``).
    timeout_s: float = DEFAULT_HOOK_TIMEOUT_S
    #: ``False`` (default): a crashing, timing-out or malformed hook is reported
    #: and the worker carries on. ``True``: the worker fails instead.
    fail_closed: bool = False

    async def on_subagent_start(self, ctx: SubagentHookContext) -> StartDecision:
        """Called before the attempt's first provider turn."""
        return StartDecision.proceed()

    async def on_subagent_stop(self, ctx: SubagentHookContext) -> StopDecision:
        """Called when the worker is about to complete."""
        return StopDecision.allow()


def validate_hook(hook: object) -> SubagentHook:
    """Return *hook* when it is a usable :class:`SubagentHook`, else raise ``ValueError``."""
    if not isinstance(hook, SubagentHook):
        raise ValueError(f"{type(hook).__name__!r} is not a SubagentHook")
    label = hook.name or type(hook).__name__
    if not isinstance(hook.name, str) or not _NAME.fullmatch(hook.name):
        raise ValueError(
            f"{label!r}: name must be 1-64 characters of letters, digits, '.', '_' or '-'"
        )
    if not asyncio.iscoroutinefunction(hook.on_subagent_start):
        raise ValueError(f"hook {hook.name!r}: on_subagent_start must be an async def")
    if not asyncio.iscoroutinefunction(hook.on_subagent_stop):
        raise ValueError(f"hook {hook.name!r}: on_subagent_stop must be an async def")
    patterns = hook.agent_types
    if not isinstance(patterns, tuple) or not all(
        isinstance(item, str) and item for item in patterns
    ):
        raise ValueError(f"hook {hook.name!r}: agent_types must be a tuple of non-empty strings")
    timeout = hook.timeout_s
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < timeout <= MAX_HOOK_TIMEOUT_S
    ):
        raise ValueError(
            f"hook {hook.name!r}: timeout_s must be greater than 0 and at most {MAX_HOOK_TIMEOUT_S:g}"
        )
    if not isinstance(hook.fail_closed, bool):
        raise ValueError(f"hook {hook.name!r}: fail_closed must be a boolean")
    return hook


def hook_matches(hook: SubagentHook, agent_type: str) -> bool:
    """Whether *hook*'s matcher selects a worker of role *agent_type*."""
    return not hook.agent_types or any(fnmatchcase(agent_type, item) for item in hook.agent_types)


def matching_hooks(hooks: Sequence[SubagentHook], agent_type: str) -> tuple[SubagentHook, ...]:
    """The hooks that apply to *agent_type*, in registration order."""
    return tuple(hook for hook in hooks if hook_matches(hook, agent_type))


# ── what running them produces ────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class HookRecord:
    """One hook call's outcome, as the transcript and the kernel record it."""

    hook: str
    hook_event: HookEvent
    decision: HookDecisionKind
    #: A display-safe sentence, redacted and bounded.
    text: str
    #: ``hook_timeout``, ``hook_error`` or ``hook_malformed`` for a failure.
    reason: str = ""

    @property
    def ok(self) -> bool:
        """Whether the call went the way the hook's author intended: not refused, not failed."""
        return self.decision in ("allow", "context", "note")


@dataclass(frozen=True, slots=True)
class HookFailure:
    """A ``fail_closed`` hook that failed: the worker fails with this."""

    hook: str
    hook_event: HookEvent
    reason: str
    detail: str

    @property
    def error_code(self) -> str:
        return f"{self.hook_event}_hook_failed"

    @property
    def message(self) -> str:
        return (
            f'{self.hook_event} hook "{self.hook}" failed ({self.reason}) and is fail_closed: '
            f"{self.detail}"
        )


@dataclass(frozen=True, slots=True)
class StopRefusal:
    """The refusal that ended a stop pass."""

    hook: str
    reason: str


@dataclass(frozen=True, slots=True)
class StartOutcome:
    """What the start hooks decided for one attempt."""

    #: The text appended to the first message, or ``""``.
    block: str
    records: tuple[HookRecord, ...]
    closed: HookFailure | None = None


@dataclass(frozen=True, slots=True)
class StopOutcome:
    """What the stop hooks decided for one completion."""

    records: tuple[HookRecord, ...]
    #: One line per note and per failed or unhonoured hook, for the result footer.
    notes: tuple[str, ...]
    #: Set when a hook refused and the refusal is to be honoured with an extra run.
    refusal: StopRefusal | None = None
    closed: HookFailure | None = None


_D = TypeVar("_D", StartDecision, StopDecision)


@dataclass(frozen=True, slots=True)
class _Failed:
    reason: str
    detail: str


def _bound(text: str, limit: int) -> str:
    flat = text.strip()
    if len(flat) <= limit:
        return flat
    return f"{flat[:limit]}… [{len(flat) - limit} more characters dropped]"


def _one_line(text: str, limit: int = _FAILURE_DETAIL_LIMIT) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


async def _call(
    hook: SubagentHook,
    method: Callable[[SubagentHookContext], Awaitable[object]],
    ctx: SubagentHookContext,
    expected: type[_D],
) -> _D | _Failed:
    """Run one hook method with its timeout; a failure is a value, never a raise.

    Cancellation is not a failure: it propagates, so a stopped worker stops.
    """
    timeout = asyncio.timeout(hook.timeout_s)
    try:
        async with timeout:
            result = await method(ctx)
    except TimeoutError:
        if timeout.expired():
            return _Failed("hook_timeout", f"no answer within {hook.timeout_s:g} s")
        return _Failed("hook_error", "TimeoutError raised by the hook")
    except Exception as exc:  # noqa: BLE001 - a hook is user code; any failure is reported
        message = _one_line(str(exc))
        return _Failed(
            "hook_error", f"{type(exc).__name__}: {message}" if message else type(exc).__name__
        )
    if not isinstance(result, expected):
        return _Failed(
            "hook_malformed",
            f"returned {type(result).__name__}, expected {expected.__name__}",
        )
    return result


def _failure_record(
    hook: SubagentHook,
    event: HookEvent,
    failed: _Failed,
    redact: Callable[[str], str],
) -> tuple[HookRecord, HookFailure | None]:
    detail = redact(failed.detail)
    if hook.fail_closed:
        consequence = "the worker fails"
        decision: HookDecisionKind = "failed_closed"
    elif event == "start":
        consequence = "the worker starts without its context"
        decision = "failed_open"
    else:
        consequence = "the completion was not checked"
        decision = "failed_open"
    record = HookRecord(
        hook.name,
        event,
        decision,
        f'{event} hook "{hook.name}" failed ({failed.reason}): {detail}; {consequence}',
        reason=failed.reason,
    )
    closed = HookFailure(hook.name, event, failed.reason, detail) if hook.fail_closed else None
    return record, closed


async def run_start_hooks(
    hooks: Sequence[SubagentHook],
    ctx: SubagentHookContext,
    *,
    redact: Callable[[str], str],
) -> StartOutcome:
    """Run every matching start hook in order and join the context they add."""
    records: list[HookRecord] = []
    parts: list[str] = []
    remaining = START_CONTEXT_TOTAL_LIMIT
    for hook in matching_hooks(hooks, ctx.agent_type):
        answer = await _call(hook, hook.on_subagent_start, ctx, StartDecision)
        if isinstance(answer, _Failed):
            record, closed = _failure_record(hook, "start", answer, redact)
            records.append(record)
            if closed is not None:
                return StartOutcome("", tuple(records), closed)
            continue
        if not answer.context.strip():
            records.append(
                HookRecord(
                    hook.name, "start", "allow", f'start hook "{hook.name}" added no context'
                )
            )
            continue
        if remaining <= 0:
            records.append(
                HookRecord(
                    hook.name,
                    "start",
                    "allow",
                    f'start hook "{hook.name}" added no context: the total limit of '
                    f"{START_CONTEXT_TOTAL_LIMIT} characters was already used",
                )
            )
            continue
        text = _bound(answer.context, min(START_CONTEXT_LIMIT, remaining))
        remaining -= len(text)
        parts.append(
            f'[Context from subagent start hook "{hook.name}", written by your operator\'s '
            f"hook, not by the parent agent]\n{text}\n[End of hook context]"
        )
        records.append(
            HookRecord(
                hook.name,
                "start",
                "context",
                f'start hook "{hook.name}" added context: {_one_line(redact(text), 600)}',
            )
        )
    block = "\n\n".join(parts)
    return StartOutcome(f"\n\n{block}" if block else "", tuple(records))


async def run_stop_hooks(
    hooks: Sequence[SubagentHook],
    ctx: SubagentHookContext,
    *,
    honour_refusal: bool,
    not_honoured_because: str,
    redact: Callable[[str], str],
) -> StopOutcome:
    """Run every matching stop hook in order until one refuses.

    With *honour_refusal* the first refusal is returned in
    :attr:`StopOutcome.refusal` for the caller to act on. Without it (the extra
    run was already used, or the worker has no conversation to return to) the
    refusal is recorded as ``refuse_not_honoured`` with *not_honoured_because*
    and the worker completes.
    """
    records: list[HookRecord] = []
    notes: list[str] = []
    for hook in matching_hooks(hooks, ctx.agent_type):
        answer = await _call(hook, hook.on_subagent_stop, ctx, StopDecision)
        if isinstance(answer, _Failed):
            record, closed = _failure_record(hook, "stop", answer, redact)
            records.append(record)
            if closed is not None:
                return StopOutcome(tuple(records), tuple(notes), None, closed)
            notes.append(f"{hook.name}: failed ({answer.reason}); the completion was not checked")
            continue
        text = redact(_bound(answer.text, STOP_TEXT_LIMIT)) if answer.text else ""
        if answer.action == "allow":
            records.append(
                HookRecord(
                    hook.name, "stop", "allow", f'stop hook "{hook.name}" allowed completion'
                )
            )
        elif answer.action == "note":
            records.append(
                HookRecord(
                    hook.name,
                    "stop",
                    "note",
                    f'stop hook "{hook.name}" allowed completion with a note: {_one_line(text, 600)}',
                )
            )
            notes.append(f"{hook.name}: {_one_line(text, 400)}")
        elif honour_refusal:
            records.append(
                HookRecord(
                    hook.name,
                    "stop",
                    "refuse",
                    f'stop hook "{hook.name}" refused completion: {_one_line(text, 600)}; '
                    "the worker gets one extra run",
                )
            )
            return StopOutcome(tuple(records), tuple(notes), StopRefusal(hook.name, text))
        else:
            records.append(
                HookRecord(
                    hook.name,
                    "stop",
                    "refuse_not_honoured",
                    f'stop hook "{hook.name}" refused completion {not_honoured_because}, '
                    f"so the worker completed: {_one_line(text, 600)}",
                )
            )
            notes.append(f"{hook.name}: refused {not_honoured_because}: {_one_line(text, 400)}")
            return StopOutcome(tuple(records), tuple(notes))
    return StopOutcome(tuple(records), tuple(notes))


def extra_run_message(refusal: StopRefusal) -> str:
    """The message a refusal's extra run starts from, marked as hook-authored."""
    return (
        f'[Message from subagent stop hook "{refusal.hook}", written by your operator\'s hook, '
        "not by the parent agent]\n"
        f"The hook refused to let you finish: {refusal.reason}\n"
        "Deal with it now. This is your only extra run; you will be completed after it "
        "whatever the hook says.\n"
        "[End of hook message]"
    )


# ── one worker attempt's hooks ────────────────────────────────────────────────


class HookSink(Protocol):
    """Where a worker's hook decisions are recorded (its transcript and the kernel)."""

    async def hook_decided(self, record: HookRecord) -> None: ...


class WorkerHookRunner:
    """The hooks of one worker attempt: runs them, records them, keeps their notes.

    The pool builds one per attempt when at least one registered hook matches
    the worker's role, and calls :meth:`start` before the first turn and
    :meth:`stop` when the worker is about to complete.
    """

    def __init__(
        self,
        hooks: Sequence[SubagentHook],
        base: SubagentHookContext,
        *,
        evidence: Callable[[], Awaitable[StopEvidence]],
        sink: HookSink | None,
        redact: Callable[[str], str],
    ) -> None:
        self._hooks = tuple(hooks)
        self._base = base
        self._evidence = evidence
        self._sink = sink
        self._redact = redact
        self._notes: list[str] = []
        self.extra_run_used = False

    @property
    def notes(self) -> tuple[str, ...]:
        """Notes, failures and unhonoured refusals, for the parent's evidence footer."""
        return tuple(self._notes)

    async def _record(self, records: Sequence[HookRecord]) -> None:
        if self._sink is None:
            return
        for record in records:
            await self._sink.hook_decided(record)

    async def start(self, message: str) -> StartOutcome:
        """Run the start hooks; ``block`` is what to append to *message*.

        ``closed`` is set when a ``fail_closed`` hook failed: the worker fails.
        """
        outcome = await run_start_hooks(
            self._hooks, replace(self._base, event="start", task=message), redact=self._redact
        )
        await self._record(outcome.records)
        return outcome

    async def stop(self, *, can_extend: bool) -> StopOutcome:
        """Run the stop hooks; ``refusal`` is the one to honour with an extra run.

        *can_extend* is whether the worker has a conversation to send back to.
        A refusal is honoured once per attempt: after :meth:`mark_extra_run`, or
        with *can_extend* false, it is recorded and the worker completes.
        """
        evidence = replace(await self._evidence(), extra_run_used=self.extra_run_used)
        if self.extra_run_used:
            because = "after its extra run"
        else:
            because = "but this worker has no conversation to send back to"
        outcome = await run_stop_hooks(
            self._hooks,
            replace(self._base, event="stop", evidence=evidence),
            honour_refusal=can_extend and not self.extra_run_used,
            not_honoured_because=because,
            redact=self._redact,
        )
        await self._record(outcome.records)
        self._notes.extend(outcome.notes)
        return outcome

    def mark_extra_run(self) -> None:
        """Record that the attempt's one extra run was granted."""
        self.extra_run_used = True
