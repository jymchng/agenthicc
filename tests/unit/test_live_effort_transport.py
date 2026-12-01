"""``LiveEffortTransport``: one ``reasoning_effort`` rewrite per request, nothing else touched."""

from __future__ import annotations

from collections.abc import Sequence

import pytest
from lauren_ai._transport import RequestOptions

from agenthicc.config import RequestOptionSettings
from agenthicc.runners.live_effort import LiveEffortTransport

pytestmark = pytest.mark.unit


class _Recorder:
    """A transport that remembers the keywords it was called with."""

    marker = "inner-attribute"

    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    async def complete(self, messages: Sequence[object], **kwargs: object) -> str:
        self.sent.append(dict(kwargs))
        return "completion"

    async def count_tokens(self, messages: Sequence[object]) -> int:
        return len(messages)


class _Source:
    def __init__(self, value: str) -> None:
        self.value = value

    def __call__(self) -> str:
        return self.value


def _options(sent: dict[str, object]) -> RequestOptions | None:
    options = sent.get("request_options")
    assert options is None or isinstance(options, RequestOptions)
    return options


async def test_each_request_reads_the_source_again() -> None:
    inner, source = _Recorder(), _Source("low")
    transport = LiveEffortTransport(inner, baseline=None, effort=source)

    await transport.complete([], model="m")
    source.value = "max"
    await transport.complete([], model="m")
    source.value = ""
    await transport.complete([], model="m", request_options=RequestOptions(provider={"x": 1}))

    first, second, third = (_options(sent) for sent in inner.sent)
    assert first is not None and first.provider == {"reasoning_effort": "low"}
    assert second is not None and second.provider == {"reasoning_effort": "max"}
    assert third is None  # the baseline is None: no options at all
    assert "request_options" not in inner.sent[2]


async def test_other_keywords_and_the_return_value_pass_through() -> None:
    inner = _Recorder()
    transport = LiveEffortTransport(inner, baseline=None, effort=_Source("high"))

    result = await transport.complete(["m1"], model="m", system="s", max_tokens=7, stream=True)

    assert result == "completion"
    sent = inner.sent[0]
    assert (sent["model"], sent["system"], sent["max_tokens"], sent["stream"]) == (
        "m",
        "s",
        7,
        True,
    )


async def test_the_baseline_is_kept_and_restored_when_the_effort_is_cleared() -> None:
    inner, source = _Recorder(), _Source("custom:Ultra")
    baseline = RequestOptions(provider={"vendor": "x", "reasoning_effort": "none"})
    transport = LiveEffortTransport(inner, baseline=baseline, effort=source)

    await transport.complete([], model="m")
    source.value = ""
    await transport.complete([], model="m")

    with_effort, cleared = (_options(sent) for sent in inner.sent)
    assert with_effort is not None
    assert with_effort.provider == {"vendor": "x", "reasoning_effort": "Ultra"}
    assert cleared is baseline
    assert baseline.provider == {"vendor": "x", "reasoning_effort": "none"}  # never mutated


async def test_unresolved_request_option_settings_are_resolved() -> None:
    inner = _Recorder()
    settings = RequestOptionSettings(provider={"vendor": "x"}, extra_body={"b": 1})
    transport = LiveEffortTransport(inner, baseline=settings, effort=_Source(""))

    await transport.complete([], model="m")

    sent = _options(inner.sent[0])
    assert sent is not None
    assert sent.provider == {"vendor": "x"}
    assert sent.extra_body == {"b": 1}


async def test_other_transport_attributes_are_delegated() -> None:
    inner = _Recorder()
    transport = LiveEffortTransport(inner, baseline=None, effort=_Source(""))

    assert object.__getattribute__(transport, "_live_wrapped") is inner
    assert transport.marker == "inner-attribute"
    count = transport.count_tokens
    assert callable(count)
    assert await count([1, 2, 3]) == 3
    with pytest.raises(AttributeError):
        transport.nonexistent  # noqa: B018
