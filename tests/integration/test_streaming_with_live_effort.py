"""UXR-03 and ``/effort`` mid-turn compose: one turn streams its answer AND reads the live effort.

Both features wrap the turn's transport (``AnswerTap`` and ``LiveEffortTransport``) and meet in
``AgentTurnRunner._build_agent``. The fork recorder is innermost, the answer tap next and the
live-effort wrapper outermost, so the effort is rewritten before anything sees the request and
the tap still sees every delta of every provider step.
"""

from __future__ import annotations

import asyncio

import pytest
from lauren_ai._exceptions import TransientTransportError

from agenthicc.kernel import EventProcessor
from tests.integration.test_streaming_answer import _Rig, _script, processor  # noqa: F401
from tests.streaming_support import ScriptedStreamTransport, paragraphs, run_streaming_turn

pytestmark = pytest.mark.integration


class _RecordingStream(ScriptedStreamTransport):
    """A streaming transport that also records the ``reasoning_effort`` each request carried."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.efforts: list[str | None] = []

    async def complete(self, *args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        options = kwargs.get("request_options")
        provider = getattr(options, "provider", None) or {}
        self.efforts.append(provider.get("reasoning_effort"))
        return await super().complete(*args, **kwargs)


async def test_a_streaming_turn_reads_the_live_effort_on_each_provider_request(
    processor: EventProcessor,  # noqa: F811
) -> None:
    value = {"effort": "low"}
    reads = {"n": 0}

    def live() -> str:
        # What an immediate ``/effort max`` does between two provider requests of one turn.
        reads["n"] += 1
        if reads["n"] > 1:
            value["effort"] = "max"
        return value["effort"]

    rig = _Rig()
    transport = _RecordingStream(
        _script(4),
        pause_s=0.01,
        error=TransientTransportError("rate limited", status_code=429),
        failures=1,
        fail_after=2,
    )
    await run_streaming_turn(rig.state, processor, transport, retry_delay_s=0.0, live_effort=live)
    await asyncio.sleep(0.05)

    # The step that broke was sent with the effort in force then; its retry with the new one.
    assert transport.efforts == ["low", "max"]
    # And the answer still streamed: the broken try's text is kept, then the whole answer.
    broken, whole = rig.texts()
    assert broken.payload["interrupted"] is True and broken.payload["incomplete"] is True
    assert whole.payload == {"text": "\n\n".join(paragraphs(4))}
    assert "Paragraph 04 begins" in rig.printed
