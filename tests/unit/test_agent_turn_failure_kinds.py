"""TUX-08: a failed agent turn publishes a classified, redacted error event."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import anthropic
import pytest

from agenthicc.config import ExecutionSettings
from agenthicc.runners.agent_turn import AgentTurnRunner
from agenthicc.runners.agent_turn_context import AgentTurnContext
from agenthicc.runners.failure_kinds import (
    FAILURE_ATTRIBUTE,
    FAILURE_FIELDS,
    failure_reason,
    reported_failure,
)

pytestmark = pytest.mark.unit

#: Where the SDK raised, without its line number: the line moves with the SDK release.
_RAISE_SITE = re.compile(r"anthropic/lib/streaming/_messages\.py:\d+ in accumulate_event")


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The diagnostics log lives under the home directory; a test never writes the real one."""
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _none_arithmetic() -> int:
    """The realistic shape of the bug class: arithmetic on a field that was ``None``."""
    cached: int | None = None
    return cached + 1  # type: ignore[operator]


async def _sdk_missing_key_error() -> BaseException:
    """The real error the installed Anthropic SDK raises with no key at all."""
    saved = {
        name: os.environ.pop(name, None) for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
    }
    try:
        client = anthropic.AsyncAnthropic(api_key=None)
        try:
            await client.messages.create(
                model="claude-x", max_tokens=1, messages=[{"role": "user", "content": "hi"}]
            )
        except Exception as exc:  # noqa: BLE001 - the SDK's real error is the input
            return exc
        raise AssertionError("no error without a key")
    finally:
        for name, value in saved.items():
            if value is not None:
                os.environ[name] = value


def _sdk_protocol_error() -> BaseException:
    """The real error the installed Anthropic SDK raises for a response without usage."""
    from anthropic.lib.streaming import _messages

    message = {
        "id": "m",
        "type": "message",
        "role": "assistant",
        "model": "x",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    snapshot = _messages.accumulate_event(
        event={"type": "message_start", "message": message},  # type: ignore[arg-type]
        current_snapshot=None,
    )
    delta = {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}}
    try:
        _messages.accumulate_event(event=delta, current_snapshot=snapshot)  # type: ignore[arg-type]
    except AttributeError as exc:
        return exc
    raise AssertionError("the SDK accepted a message_delta without usage")


async def _fail_turn(
    error: BaseException,
    *,
    provider: str = "anthropic",
    session_memory: object | None = None,
) -> dict[str, object]:
    conv_store = MagicMock()
    transport = SimpleNamespace(_config=SimpleNamespace(provider=provider, timeout=600.0))
    ctx = AgentTurnContext(
        text="hello",
        runner=SimpleNamespace(_transport=transport),  # type: ignore[arg-type]
        processor=MagicMock(),
        session_memory=session_memory,  # type: ignore[arg-type]
        max_agent_turns=1,
        conv_store=conv_store,
        app_state=None,
        exec_cfg=ExecutionSettings(irrecoverable_error_max_retries=0, transport_max_retries=0),
        skills=None,
        mention_cache=MagicMock(),
        extra_tools=[],
        mcp_registry=None,
        active_agent="auto",
        completed_turns=0,
        approval_svc=None,
        output_collector=None,
        system_prompt_suffix="",
        conversation_id="session-1",
    )
    runner = AgentTurnRunner(ctx)
    runner._turn_active = True
    runner._model_id = "claude-x"
    mock_runner = MagicMock()
    mock_runner.run_stream = AsyncMock(side_effect=error)
    with pytest.raises(type(error)) as raised:
        await runner._stream(MagicMock(), "hello", mock_runner)
    assert raised.value is error
    calls = [call for call in conv_store.append_event.call_args_list if call.args[0] == "error"]
    assert len(calls) == 1
    payload = calls[0].args[1]
    assert isinstance(payload, dict)
    return payload


async def test_a_missing_key_is_reported_as_missing_credentials_without_sdk_text() -> None:
    error = await _sdk_missing_key_error()
    payload = await _fail_turn(error)

    assert payload["kind"] == "missing_credentials"
    assert payload["message"] == "No API key for anthropic."
    assert payload["action"] == {
        "hint": "Set ANTHROPIC_API_KEY, or run /model to switch provider.",
        "commands": ["/model"],
    }
    # The redacted metadata stays alongside the kind.
    assert payload["exception_type"] == "TypeError"
    assert payload["provider"] == "anthropic"
    serialized = json.dumps(payload).casefold()
    assert "resolve authentication" not in serialized
    assert "api_key" not in serialized.replace("anthropic_api_key", "")
    # Other owners (headless JSON) read the same kind from the exception.
    assert getattr(error, FAILURE_ATTRIBUTE)["kind"] == "missing_credentials"


async def test_an_unrecognised_failure_is_internal_and_points_at_the_log() -> None:
    payload = await _fail_turn(ValueError("secret prompt fragment"))
    assert payload["kind"] == "internal"
    message = str(payload["message"])
    assert message.startswith("The turn failed unexpectedly (ValueError at ")
    assert message.endswith(").")
    assert payload["action"] == {
        "hint": "Run /logs to see the diagnostics log at ~/.agenthicc/logs/session-1.log.",
        "commands": ["/logs"],
    }
    assert "secret prompt fragment" not in json.dumps(payload)


async def test_an_unexpected_failure_names_where_it_was_raised() -> None:
    try:
        _none_arithmetic()
    except TypeError as caught:
        error = caught
    payload = await _fail_turn(error)
    site = str(payload["raised_at"])
    assert site.endswith(" in _none_arithmetic")
    assert "test_agent_turn_failure_kinds.py:" in site
    assert payload["message"] == f"The turn failed unexpectedly (TypeError at {site})."
    # Identifiers only: not the exception text, a value or an absolute path.
    assert "NoneType" not in json.dumps(payload)
    assert "/" not in site.split(":")[0].removeprefix("tests/").removeprefix("unit/")


async def test_the_log_the_message_points_at_holds_the_traceback(_isolated_home: Path) -> None:
    """The gap behind "Run /logs": the traceback must really be there, and redacted."""
    try:
        raise TypeError("bad value api_key=sk-ant-SECRET123 in request")
    except TypeError as caught:
        error = caught
    await _fail_turn(error)
    log = _isolated_home / ".agenthicc" / "logs" / "session-1.log"
    text = log.read_text(encoding="utf-8")
    assert "turn failed unexpectedly" in text
    assert "TypeError" in text
    assert "test_the_log_the_message_points_at_the_traceback" not in text  # frame, not test name
    assert "test_the_log_the_message_points_at_holds_the_traceback" in text
    assert "sk-ant-SECRET123" not in text
    assert "<redacted>" in text
    assert log.stat().st_mode & 0o777 == 0o600


async def test_a_classified_failure_writes_no_traceback(_isolated_home: Path) -> None:
    await _fail_turn(await _sdk_missing_key_error())
    assert not (_isolated_home / ".agenthicc" / "logs").exists()


async def test_a_rejected_key_names_the_provider() -> None:
    import httpx

    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(
        401,
        request=request,
        json={"type": "error", "error": {"type": "authentication_error", "message": "sk-ant-x"}},
    )
    error = anthropic.AuthenticationError("sk-ant-x", response=response, body=response.json())
    payload = await _fail_turn(error)
    assert payload["kind"] == "rejected_credentials"
    assert payload["message"] == (
        "anthropic rejected the API key (ANTHROPIC_API_KEY, profile default)."
    )
    assert payload["http_status"] == 401
    assert "sk-ant-x" not in json.dumps(payload)


# ── a response the provider SDK could not read ─────────────────────────────


async def test_a_response_the_sdk_could_not_read_has_its_own_kind_and_traceback(
    _isolated_home: Path,
) -> None:
    error = _sdk_protocol_error()
    payload = await _fail_turn(error)

    assert payload["kind"] == "provider_protocol"
    assert _RAISE_SITE.fullmatch(str(payload["raised_at"]))
    assert payload["message"] == (
        "anthropic sent a response the SDK could not read "
        "(a non-conforming provider or proxy?), raised at "
        f"{payload['raised_at']}."
    )
    action = payload["action"]
    assert isinstance(action, dict)
    assert action["commands"] == ["/logs"]
    assert "base_url" in str(action["hint"])
    assert "NoneType" not in json.dumps(payload)  # identifiers only, never the exception text
    # The log the action points at holds the traceback.
    text = (_isolated_home / ".agenthicc" / "logs" / "session-1.log").read_text(encoding="utf-8")
    assert "accumulate_event" in text and "AttributeError" in text


# ── every owner reports the same identifiers ────────────────────────────────


async def test_the_error_event_and_the_exception_carry_the_same_failure_fields() -> None:
    """Headless JSON-lines reads the event, a detached worker and a workflow read the exception."""
    error = _sdk_protocol_error()
    payload = await _fail_turn(error)
    on_exception = reported_failure(error)
    assert on_exception is not None
    assert on_exception == {key: payload[key] for key in FAILURE_FIELDS if key in payload}
    assert on_exception["raised_at"] == payload["raised_at"]
    # The detached worker stores the message, which names the site of an unexpected failure.
    assert failure_reason(error) == payload["message"]


async def test_the_headless_error_line_carries_the_kind_and_the_raise_site() -> None:
    from agenthicc.runners.headless import WorkflowExecutionResult

    error = _sdk_protocol_error()
    await _fail_turn(error)
    result = WorkflowExecutionResult(
        "session-1",
        "code_plan",
        "run-1",
        "failed",
        (),
        error=failure_reason(error),
        failure=reported_failure(error),
    )
    record = result.error_record()
    assert record is not None
    assert record["type"] == "error"
    assert record["kind"] == "provider_protocol"
    assert _RAISE_SITE.fullmatch(str(record["raised_at"]))
    assert result.to_dict()["error_kind"] == "provider_protocol"


async def test_an_internal_failure_reports_the_raise_site_to_headless_too() -> None:
    try:
        _none_arithmetic()
    except TypeError as caught:
        error = caught
    await _fail_turn(error)
    failure = reported_failure(error)
    assert failure is not None
    assert str(failure["raised_at"]).endswith(" in _none_arithmetic")


# ── the journal ────────────────────────────────────────────────────────────


async def _failed_turn_record(tmp_path: Path, error: BaseException) -> dict[str, object]:
    from agenthicc.memory.journal import ConversationJournal
    from agenthicc.memory.journaled import JournaledShortTermMemory

    journal = ConversationJournal(tmp_path / "j.jsonl")
    memory = JournaledShortTermMemory(journal, max_tokens=32_000)
    memory.add_user("earlier request")
    await _fail_turn(error, session_memory=memory)
    entries = [json.loads(line) for line in journal.path.read_text().splitlines() if line.strip()]
    assert entries[-1]["kind"] == "turn_failed"
    return entries[-1]


async def test_a_failed_turn_record_names_where_it_was_raised(tmp_path: Path) -> None:
    record = await _failed_turn_record(tmp_path, _sdk_protocol_error())
    assert record["error_kind"] == "AttributeError"
    assert _RAISE_SITE.fullmatch(str(record["raised_at"]))
    assert record["retryable"] is False  # a non-conforming response fails the same way again
    assert "NoneType" not in json.dumps(record)  # identifiers only


def test_a_journal_written_before_raised_at_still_folds(tmp_path: Path) -> None:
    from agenthicc.memory.journal import ConversationJournal, fold_resume_state

    journal = ConversationJournal(tmp_path / "j.jsonl")
    journal.turn_started("t1", "hello", 0, conversation_id="c", base_cursor=0)
    journal.turn_failed("t1", error_kind="TypeError", retryable=False)  # the old call
    journal.close()
    entry = json.loads(journal.path.read_text().splitlines()[-1])
    assert "raised_at" not in entry
    assert fold_resume_state(journal.path) is None  # the turn is closed


# ── retries leave a line in the diagnostics log ─────────────────────────────


class _Overloaded(Exception):
    status_code = 529


def _retry_runner(conversation_id: str = "session-1") -> tuple[AgentTurnRunner, MagicMock]:
    store = MagicMock()
    runner = AgentTurnRunner.__new__(AgentTurnRunner)
    transport = SimpleNamespace(_config=SimpleNamespace(provider="anthropic"))
    runner._ctx = SimpleNamespace(  # type: ignore[assignment]
        conv_store=store,
        processor=None,
        runner=SimpleNamespace(_transport=transport),
        exec_cfg=None,
        conversation_id=conversation_id,
    )
    runner._intent_id = "turn-1"
    return runner, store


def _log_lines(home: Path) -> list[str]:
    log = home / ".agenthicc" / "logs" / "session-1.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


async def test_a_transport_retry_leaves_one_identifiers_only_line(_isolated_home: Path) -> None:
    runner, store = _retry_runner()
    try:
        raise _Overloaded("overloaded: secret prompt fragment api_key=sk-ant-SECRET")
    except _Overloaded as error:
        await runner._emit_retry(2, 10, 3.5, error)
    (line,) = _log_lines(_isolated_home)
    assert " retry scope=transport provider=anthropic attempt=2/10 delay=3.5s " in line
    assert "error=_Overloaded at " in line and line.endswith(
        " in test_a_transport_retry_leaves_one_identifiers_only_line"
    )
    assert "secret prompt fragment" not in line and "SECRET" not in line
    # Nothing new in the transcript: the one network_retry event is what it already was.
    assert [call.args[0] for call in store.append_event.call_args_list] == ["network_retry"]


async def test_a_provider_recovery_retry_leaves_a_line(_isolated_home: Path) -> None:
    runner, _store = _retry_runner()
    try:
        raise _Overloaded("rejected")
    except _Overloaded as error:
        await runner._emit_irrecoverable_retry(1, 2, 1.0, error)
    (line,) = _log_lines(_isolated_home)
    assert "retry scope=provider_recovery provider=anthropic attempt=1/2 delay=1.0s" in line


async def test_a_step_retry_leaves_a_line_with_the_error_type_only(_isolated_home: Path) -> None:
    runner, _store = _retry_runner()
    runner._note_step_retry(4.0, 2, 10, "TransientTransportError")
    (line,) = _log_lines(_isolated_home)
    assert "retry scope=provider_step provider=anthropic attempt=2/10 delay=4.0s" in line
    assert line.endswith("error=TransientTransportError")


async def test_a_retry_without_a_session_writes_no_file(_isolated_home: Path) -> None:
    runner, _store = _retry_runner(conversation_id="")
    await runner._emit_retry(1, 3, 0.0, _Overloaded("x"))
    assert not (_isolated_home / ".agenthicc").exists()
