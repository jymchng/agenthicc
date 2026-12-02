"""UXR-06 through the real runner and a real HTTP provider: the retry line says why and when it stops.

The provider is a loopback server (``tests/scripted_provider.py``) that fails on a script; the
transport is lauren-ai's own ``AnthropicTransport``. What the user sees is read from the store's
retry notice and the events the turn records.
"""

from __future__ import annotations

import socket
import time
from dataclasses import replace
from pathlib import Path

import pytest
from lauren_ai._exceptions import LaurenAIError
from rich.text import Text

from agenthicc.config import AgenthiccConfig, ExecutionSettings
from agenthicc.kernel.processor import EventProcessor
from agenthicc.tui.conversation_store import AppState, ConversationEvent, RetryNotice
from agenthicc.tui.retry_episode import RETRY_EPISODE_KIND, fold_retry_events
from agenthicc.tui.workspace.running_rows import retry_row
from tests.scripted_provider import Reply, anthropic_runner, run_provider_turn, served

pytestmark = pytest.mark.integration


def _execution(**changes: object) -> ExecutionSettings:
    base = AgenthiccConfig().execution
    values: dict[str, object] = {"transport_retry_base_delay_s": 0.05, **changes}
    return replace(base, **values)  # type: ignore[arg-type]


class _Watch:
    """The live line as the user saw it, at each change, and every event recorded."""

    def __init__(self, state: AppState) -> None:
        self.state = state
        self.lines: list[str] = []
        self.notices: list[RetryNotice] = []
        self.events: list[ConversationEvent] = []
        state.conversation.on_event(self.events.append)
        state.conversation.retry.subscribe(self._changed)

    def _changed(self) -> None:
        notice = self.state.conversation.retry()
        if notice is not None:
            self.notices.append(notice)
            self.lines.append(Text.from_markup(retry_row(self.state, notice, 200)).plain)

    def kinds(self, kind: str) -> list[ConversationEvent]:
        return [event for event in self.events if event.kind == kind]


async def _turn(
    processor: EventProcessor,
    tmp_path: Path,
    base_url: str,
    execution: ExecutionSettings,
) -> tuple[_Watch, BaseException | None]:
    state = AppState.create()
    watch = _Watch(state)
    state.conversation.begin_turn("agent", "t1")
    failure: BaseException | None = None
    try:
        await run_provider_turn(state, processor, anthropic_runner(base_url), tmp_path, execution)
    except LaurenAIError as exc:
        failure = exc
    return watch, failure


async def test_a_500_says_http_500_and_which_attempt_of_how_many(
    running_processor: EventProcessor, tmp_path: Path
) -> None:
    """Acceptance 1: the first line names the failure's own status and its place in the budget."""
    async with served([Reply(500, "boom"), Reply(200)]) as provider:
        watch, failure = await _turn(running_processor, tmp_path, provider.base_url, _execution())
    assert failure is None and provider.requests == 2
    assert watch.lines, "no live line was shown"
    first = watch.lines[0]
    assert "HTTP 500" in first and "attempt 1 of 10" in first, first
    assert "next try in" in first or "trying now" in first
    # The status is the failure's own, not a generic provider-failed line.
    assert "Provider request failed" not in first


async def test_a_refused_connection_says_so_and_names_the_host_and_port(
    running_processor: EventProcessor, tmp_path: Path
) -> None:
    """Acceptance 2: a connection refused is a network failure with its reason and its host."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    watch, failure = await _turn(
        running_processor,
        tmp_path,
        f"http://127.0.0.1:{port}",
        _execution(transport_max_retries=2),
    )
    assert failure is not None
    first = watch.lines[0]
    assert "connection refused" in first and f"127.0.0.1:{port}" in first, first
    error = watch.kinds("error")[0]
    assert error.payload["kind"] == "network"
    assert f"127.0.0.1:{port}" in str(error.payload["message"])


async def test_a_rejected_key_stops_after_one_retry_and_names_the_key_and_the_profile(
    running_processor: EventProcessor, tmp_path: Path
) -> None:
    """Acceptance 3: a 401 is tried twice at most and ends with one failure row naming the key."""
    async with served([Reply(401, "invalid x-api-key")]) as provider:
        watch, failure = await _turn(running_processor, tmp_path, provider.base_url, _execution())
    assert failure is not None
    assert provider.requests <= 2
    errors = watch.kinds("error")
    assert len(errors) == 1
    message = str(errors[0].payload["message"])
    assert "ANTHROPIC_API_KEY" in message and "profile" in message, message
    assert "sk-ant-test" not in message
    assert errors[0].payload["kind"] == "rejected_credentials"


async def test_an_episode_that_recovered_is_one_row_and_one_that_failed_is_none(
    running_processor: EventProcessor, tmp_path: Path
) -> None:
    """Acceptance 4: the summary row is for recovery; a failed episode leaves only the failure."""
    async with served([Reply(500), Reply(500), Reply(200)]) as provider:
        recovered, failure = await _turn(
            running_processor, tmp_path, provider.base_url, _execution()
        )
    assert failure is None
    rows = [e for e in fold_retry_events(recovered.events) if e.kind == RETRY_EPISODE_KIND]
    assert len(rows) == 1

    async with served([Reply(500)]) as provider:
        failed, failure = await _turn(
            running_processor,
            tmp_path / "again",
            provider.base_url,
            _execution(transport_max_retries=2),
        )
    assert failure is not None
    assert not [e for e in fold_retry_events(failed.events) if e.kind == RETRY_EPISODE_KIND]
    assert len(failed.kinds("error")) == 1


async def test_the_time_limit_is_on_the_line_and_the_turn_stops_at_it(
    running_processor: EventProcessor, tmp_path: Path
) -> None:
    """Acceptance 5: the line says when the retries stop, and they stop then."""
    (tmp_path / "capped").mkdir()
    execution = _execution(
        transport_retry_max_total_s=1.5,
        transport_max_retries=50,
        transport_retry_base_delay_s=0.4,
    )
    started = time.monotonic()
    async with served([Reply(500)]) as provider:
        watch, failure = await _turn(
            running_processor, tmp_path / "capped", provider.base_url, execution
        )
    took = time.monotonic() - started
    assert failure is not None
    assert any("gives up in" in line or "gives up at" in line for line in watch.lines), watch.lines
    # A generous margin: the ceiling is 1.5 s and the host may be loaded.
    assert took < 15.0, took
    assert provider.requests < 50


async def test_credentials_in_the_base_url_never_reach_the_screen(
    running_processor: EventProcessor, tmp_path: Path
) -> None:
    """Acceptance 6: ``user:secret@`` in the base URL shows as the host only."""
    async with served([Reply(500), Reply(200)], userinfo="user:secret") as provider:
        watch, _failure = await _turn(
            running_processor, tmp_path, provider.base_url, _execution(transport_max_retries=2)
        )
    shown = "\n".join([*watch.lines, *(str(event.payload) for event in watch.events)])
    assert "secret" not in shown and "user:" not in shown
