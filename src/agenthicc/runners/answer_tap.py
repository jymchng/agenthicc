"""Show the answer while the provider streams it (UXR-03).

lauren-ai's runner collects a whole provider step before it yields any of it:
a step that fails half-way is retried, and a consumer that had been handed the
failed attempt's text would show it twice. So the deltas that reach the agent
turn arrive together, at the end of the step, and nothing written earlier can
be shown from there.

:class:`AnswerTap` sits between the runner and the provider's transport, where
the deltas still arrive one by one. It forwards every chunk untouched and, as
each text delta passes, hands it to the conversation store, which commits the
finished blocks to the scrollback and publishes the block in progress
(:meth:`ConversationStore.stream_answer`). The agent turn still writes the one
``text`` event at the end of the message and renders the part not yet printed.

An attempt that ends without finishing its message, because the user
interrupted it or the provider failed, is the only case the tap writes an event
for: one ``text`` event holding what was written, flagged ``interrupted`` (and
``incomplete`` when it was not the user). That is what the screen shows after
the suffix, and what the log and ``/history`` replay.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from typing import TYPE_CHECKING, Protocol, cast

from agenthicc.subagents.fork import delegate_attribute

if TYPE_CHECKING:
    from lauren_ai._transport import CompletionChunk

    from agenthicc.tui.conversation_store import ConversationStore

__all__ = ["AnswerTap"]

logger = logging.getLogger(__name__)


class _Completer(Protocol):
    """The one transport method the tap calls."""

    async def complete(self, messages: Sequence[object], **kwargs: object) -> object: ...


class AnswerTap:
    """A transport wrapper that shows the answer while it is written.

    Only streamed requests are tapped; every other request (a summary, a token
    count) passes through, as does every attribute of the wrapped transport.
    """

    def __init__(
        self,
        inner: object,
        store: ConversationStore,
        turn_id: str,
        *,
        paragraphs_only: bool = False,
    ) -> None:
        # Transports are duck-typed by lauren-ai; only ``complete`` is called here.
        self._inner = cast(_Completer, inner)
        self._store = store
        self._turn_id = turn_id
        self._paragraphs_only = paragraphs_only
        #: The text of the message being streamed, until its stop reason arrives.
        self._written: list[str] = []

    async def complete(self, messages: Sequence[object], **kwargs: object) -> object:
        result = await self._inner.complete(messages, **kwargs)
        if kwargs.get("stream") is not True:
            return result
        return self._tapped(cast("AsyncIterator[CompletionChunk]", result))

    def __getattr__(self, name: str) -> object:
        return delegate_attribute(self._inner, name)

    async def _tapped(
        self, stream: AsyncIterator[CompletionChunk]
    ) -> AsyncIterator[CompletionChunk]:
        try:
            async for chunk in stream:
                if chunk.delta:
                    self._written.append(chunk.delta)
                    self._show(chunk.delta)
                if chunk.stop_reason is not None:
                    # The message is whole: the agent turn writes its text event.
                    self._written.clear()
                yield chunk
        except (asyncio.CancelledError, KeyboardInterrupt):
            self._keep(failed=False)
            raise
        except BaseException:
            self._keep(failed=True)
            raise

    def _show(self, delta: str) -> None:
        try:
            self._store.stream_answer(self._turn_id, delta, paragraphs_only=self._paragraphs_only)
        except Exception:  # noqa: BLE001 - showing the answer early must never fail the turn
            logger.debug("agenthicc: could not show a streamed delta", exc_info=True)

    def _keep(self, *, failed: bool) -> None:
        """The attempt ended without its message: keep what it wrote, once, and stop showing it."""
        answer = "".join(self._written).strip()
        self._written.clear()
        try:
            self._store.end_answer()
            if answer:
                payload: dict[str, object] = {"text": answer, "interrupted": True}
                if failed:
                    payload["incomplete"] = True
                self._store.append_event("text", payload)
        except Exception:  # noqa: BLE001 - preserve the failure that ended the attempt
            logger.warning("agenthicc: failed to keep an interrupted answer", exc_info=True)
