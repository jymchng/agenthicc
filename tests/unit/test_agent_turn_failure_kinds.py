"""TUX-08: a failed agent turn publishes a classified, redacted error event."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import anthropic
import pytest

from agenthicc.config import ExecutionSettings
from agenthicc.runners.agent_turn import AgentTurnRunner
from agenthicc.runners.agent_turn_context import AgentTurnContext
from agenthicc.runners.failure_kinds import FAILURE_ATTRIBUTE

pytestmark = pytest.mark.unit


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


async def _fail_turn(error: BaseException, *, provider: str = "anthropic") -> dict[str, object]:
    conv_store = MagicMock()
    transport = SimpleNamespace(_config=SimpleNamespace(provider=provider, timeout=600.0))
    ctx = AgentTurnContext(
        text="hello",
        runner=SimpleNamespace(_transport=transport),  # type: ignore[arg-type]
        processor=MagicMock(),
        session_memory=None,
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
    assert payload["message"] == "anthropic rejected the API key."
    assert payload["http_status"] == 401
    assert "sk-ant-x" not in json.dumps(payload)
