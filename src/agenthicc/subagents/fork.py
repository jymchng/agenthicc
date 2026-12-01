"""Fork a worker from the parent's conversation (SUBAGENT-33).

A fork is a worker whose first provider request starts with exactly the bytes
the parent's last request started with: the same model and request options, the
same tools in the same order, the same system text and the same messages. Only
what follows is the fork's own, one new user message that carries its task. That
equality is what lets a provider's prompt cache serve the parent's history to the
fork.

The prefix is not rebuilt, it is recorded: :class:`PrefixRecorder` keeps the
most recent request that went through the parent's transport, whatever kind of
turn made it. The parent's reply to that request, which holds the
``spawn_subagents`` call itself, is not in it, so a fork never inherits a tool
call that has no result.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import AsyncIterable, AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol, cast

from agenthicc.subagents.types import FORK_SPEC, FORK_TYPE

if TYPE_CHECKING:
    from agenthicc.tools.surface import ToolLike

__all__ = [
    "FORK_SPEC",
    "FORK_TYPE",
    "ForkBase",
    "ForkRefusal",
    "ForkSource",
    "ForkWarmup",
    "PrefixRecorder",
    "RecordedRequest",
    "ReleaseOnFirstAnswer",
    "delegate_attribute",
    "fork_directive",
]

#: The request options a fork repeats from the parent's request, by transport keyword.
_OPTION_KEYS = (
    "max_tokens",
    "temperature",
    "top_p",
    "max_completion_tokens",
    "request_options",
)


class TransportCompleter(Protocol):
    """The one transport method a recorder, a gate or an effort wrapper calls."""

    async def complete(self, messages: Sequence[object], **kwargs: object) -> object: ...


@dataclass(frozen=True, slots=True)
class RecordedRequest:
    """One provider request, as the transport received it."""

    #: Provider messages (lauren-ai message objects or dicts), as the memory held them.
    #: Recording only takes the list; :meth:`ForkSource.capture` copies the messages.
    messages: tuple[object, ...]
    system: str
    #: Tool names in the order the request listed them.
    tool_names: tuple[str, ...]
    model: str
    #: ``max_tokens``, ``temperature``, ``top_p``, ``max_completion_tokens`` and
    #: ``request_options`` as the request carried them (absent keys are absent).
    options: Mapping[str, object]


class PrefixRecorder:
    """A transport wrapper that remembers the last request that carried tools.

    Summaries and other tool-less calls are not an agent's request and are not
    recorded. Everything else, including attributes the runner reads from the
    transport, passes through to the wrapped transport unchanged.
    """

    def __init__(self, inner: object) -> None:
        # Transports are duck-typed by lauren-ai; only ``complete`` is called here.
        self._inner = cast(TransportCompleter, inner)
        self.last: RecordedRequest | None = None

    async def complete(self, messages: Sequence[object], **kwargs: object) -> object:
        tools = kwargs.get("tools")
        system = kwargs.get("system")
        if isinstance(tools, list) and tools and isinstance(system, str):
            self.last = RecordedRequest(
                messages=tuple(messages),
                system=system,
                tool_names=tuple(_schema_name(schema) for schema in tools),
                model=str(kwargs.get("model", "")),
                # By reference: these are the session's request settings, which the runner
                # never changes, and some (``request_options``) cannot be deep-copied.
                options={key: kwargs[key] for key in _OPTION_KEYS if kwargs.get(key) is not None},
            )
        return await self._inner.complete(messages, **kwargs)

    def __getattr__(self, name: str) -> object:
        return delegate_attribute(self._inner, name)


def delegate_attribute(inner: object, name: str) -> object:
    """*name* from the wrapped transport, through its own ``__getattr__`` when it has one.

    ``object.__getattribute__`` is the precedent in ``_UsageNormalisingTransport``; the
    explicit fallback keeps a chain of wrappers transparent to optional methods such as
    ``count_tokens``.
    """
    try:
        return object.__getattribute__(inner, name)
    except AttributeError:
        fallback = type(inner).__dict__.get("__getattr__")
        if fallback is None:
            raise
        return fallback(inner, name)


def _schema_name(schema: object) -> str:
    """The tool name inside a provider tool schema, whatever its wrapper shape."""
    if isinstance(schema, Mapping):
        name = schema.get("name")
        if isinstance(name, str):
            return name
        function = schema.get("function")
        if isinstance(function, Mapping) and isinstance(function.get("name"), str):
            return str(function["name"])
    return ""


@dataclass(frozen=True, slots=True)
class ForkRefusal:
    """Why no fork can be made right now, with a stable code."""

    code: str
    message: str


@dataclass(frozen=True, slots=True)
class ForkBase:
    """Everything a fork starts from: the recorded request and the parent's tools."""

    request: RecordedRequest
    #: The parent's own tool objects for ``request.tool_names``, in that order.
    tools: tuple[ToolLike, ...]


class ForkSource:
    """Where a spawning agent finds the request a fork would repeat.

    It is created before the agent's runner and tools exist, so the recorder and
    the agent are bound afterwards; until both are, nothing can be forked.
    """

    def __init__(self) -> None:
        self._recorder: PrefixRecorder | None = None
        self._tools: Callable[[], Mapping[str, ToolLike]] | None = None

    def bind(self, recorder: PrefixRecorder, tools: Callable[[], Mapping[str, ToolLike]]) -> None:
        """Attach the recorder of the agent's transport and its current tool map."""
        self._recorder = recorder
        self._tools = tools

    def capture(self) -> ForkBase | ForkRefusal:
        """The parent's last request and tools, or the reason there are none."""
        recorder = self._recorder
        tools = self._tools
        request = recorder.last if recorder is not None else None
        if request is None or tools is None:
            return ForkRefusal(
                "fork_unavailable",
                "no request of this agent has been recorded yet, so there is nothing to fork",
            )
        available = tools()
        missing = [name for name in request.tool_names if name not in available]
        if missing:
            return ForkRefusal(
                "fork_unavailable",
                "the tool list changed since the last request "
                f"({', '.join(missing)} is no longer available), so a fork would not start "
                "from the same prefix",
            )
        # A fork owns its copy: nothing it does can reach the parent's live memory.
        copied = replace(request, messages=tuple(copy.deepcopy(list(request.messages))))
        return ForkBase(copied, tuple(available[name] for name in request.tool_names))


def fork_directive(task: str, *, nesting: str, contract: str, context: str = "") -> str:
    """The one message a fork adds to the copied conversation.

    Everything that is specific to this worker is here, after the prefix, so the
    system text and the tool list stay identical to the parent's.
    """
    parts = [
        "[FORK] You are now a forked worker, started from the conversation above. "
        "The conversation ends at the point where your parent decided to delegate: its "
        "last tool call, the one that started you, has no result in what you see, and "
        "your parent continues separately. You are not the parent: do only the task "
        "below, with the same tools, and do not repeat work the conversation already "
        "shows is done.",
        nesting.strip(),
        contract.strip(),
        f"Task:\n{task}",
    ]
    if context:
        parts.append(f"Additional context:\n{context}")
    return "\n\n".join(part for part in parts if part)


#: How long a sibling fork waits for the first fork's answer to begin before it
#: starts anyway. The wait only improves the chance of a cache hit; it never ends
#: a worker, so it is not a worker time limit.
_WARMUP_WAIT_S = 30.0


class ForkWarmup:
    """Holds sibling forks back until the first one has begun to be answered.

    A provider's cache entry can be read only once the request that writes it has
    begun to be answered, so forks started at the same instant would each write
    their own. The leader is a fork with no dependencies; the others wait for it,
    and every outcome of the leader's first request releases them.
    """

    def __init__(self, leader: str) -> None:
        self.leader = leader
        self._ready = asyncio.Event()

    @property
    def released(self) -> bool:
        return self._ready.is_set()

    def release(self) -> None:
        self._ready.set()

    async def wait(self, worker_id: str) -> None:
        """Return at once for the leader and for a released gate; else wait for the leader."""
        if worker_id == self.leader or self._ready.is_set():
            return
        try:
            await asyncio.wait_for(self._ready.wait(), _WARMUP_WAIT_S)
        except asyncio.TimeoutError:
            return


class ReleaseOnFirstAnswer:
    """A transport wrapper that releases a :class:`ForkWarmup` when an answer begins.

    For a streamed answer that is its first chunk; for a whole answer, its return;
    for a failure or an empty stream, the end of the call.
    """

    def __init__(self, inner: object, warmup: ForkWarmup) -> None:
        self._inner = cast(TransportCompleter, inner)
        self._warmup = warmup

    async def complete(self, messages: Sequence[object], **kwargs: object) -> object:
        try:
            result = await self._inner.complete(messages, **kwargs)
        except BaseException:
            self._warmup.release()
            raise
        if isinstance(result, AsyncIterable):
            return self._first_chunk(aiter(result))
        self._warmup.release()
        return result

    async def _first_chunk(self, stream: AsyncIterator[object]) -> AsyncIterator[object]:
        try:
            async for chunk in stream:
                self._warmup.release()
                yield chunk
        finally:
            self._warmup.release()

    def __getattr__(self, name: str) -> object:
        return delegate_attribute(self._inner, name)
