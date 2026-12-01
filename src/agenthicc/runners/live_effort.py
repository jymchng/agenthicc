"""Mid-turn reasoning effort: a transport wrapper that reads the effort per request.

A top-level turn builds its lauren-ai ``AgentConfig.request_options`` once, from
the effort in force when the turn started, and lauren-ai sends those same
options with every provider request of the turn.  ``/effort`` can change the
session's effort while the turn runs, so :class:`LiveEffortTransport` rewrites
the ``reasoning_effort`` of each request from a live source instead.  A request
already in flight keeps what it was sent with; the next request, and every later
one in the turn, carries the new value (a retry of one provider step is a new
request, so it does too).

Where the value goes is decided by the wrapped transport's provider
(``config.request_options_with_effort``): an extra body field on Anthropic, the
``reasoning_effort`` provider key everywhere else.

Only the top-level agent's own transport is wrapped (``AgentTurnRunner._build_agent``).
Subagent workers use the parent's base runner and their own effort resolution
(PRD-267 D-4), so they never see the session's value.

Changing a reasoning parameter changes the request prefix, so on Anthropic it
invalidates the provider's prompt cache from that request on: the next request
pays full input price for the whole conversation.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import cast

from agenthicc.config import (
    RequestOptionSettings,
    request_options_with_effort,
    transport_provider,
)
from agenthicc.effort import provider_effort
from agenthicc.subagents.fork import TransportCompleter, delegate_attribute

__all__ = ["LiveEffort", "LiveEffortTransport"]

#: Reads the session's effective effort in stored form (``custom:<s>`` or a ladder value);
#: empty means no effort is set.
LiveEffort = Callable[[], str]


class LiveEffortTransport:
    """Wrap a transport so each ``complete`` call carries the live reasoning effort.

    *baseline* is the turn's configured request options **without** any effort
    (``ExecutionSettings.request_options``); each call sends the baseline plus
    one ``reasoning_effort`` from *effort*, in the place *wrapped*'s provider takes
    it, or exactly the baseline when no effort is set, so clearing the effort
    removes the field again.  A configured ``extra_body`` is kept and merged.
    Everything else (``count_tokens``, ``_config``, ...) passes through.
    """

    def __init__(
        self,
        wrapped: object,
        *,
        baseline: object | None,
        effort: LiveEffort,
    ) -> None:
        # Transports are duck-typed by lauren-ai; only ``complete`` is called here.
        self._live_wrapped = cast(TransportCompleter, wrapped)
        self._live_baseline = (
            baseline.resolve() if isinstance(baseline, RequestOptionSettings) else baseline
        )
        self._live_effort = effort
        #: The wrapped transport's lauren-ai provider label; it never changes in a turn.
        self._live_provider = transport_provider(wrapped)

    def request_options(self) -> object | None:
        """The ``request_options`` a request sent now carries."""
        stored = self._live_effort()
        if not stored:
            return self._live_baseline
        return request_options_with_effort(
            self._live_baseline, provider_effort(stored), provider=self._live_provider
        )

    async def complete(self, messages: Sequence[object], **kwargs: object) -> object:
        options = self.request_options()
        if options is None:
            kwargs.pop("request_options", None)
        else:
            kwargs["request_options"] = options
        return await self._live_wrapped.complete(messages, **kwargs)

    def __getattr__(self, name: str) -> object:
        return delegate_attribute(self._live_wrapped, name)
