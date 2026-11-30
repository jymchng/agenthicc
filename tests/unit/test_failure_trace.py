"""Where an unexpected failure was raised, and the traceback kept for ``/logs``."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agenthicc.runners.failure_trace import (
    append_block,
    cause_types,
    raise_site,
    record_advisory_failure,
    retry_line,
    traceback_block,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The diagnostics log lives under the home directory; a test never writes the real one."""
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _log(home: Path, session: str = "s1") -> str:
    path = home / ".agenthicc" / "logs" / f"{session}.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _boom() -> None:
    raise TypeError("detail that must not appear in the site")


def _caught() -> TypeError:
    try:
        _boom()
    except TypeError as exc:
        return exc
    raise AssertionError("unreachable")


def test_the_site_is_the_innermost_frame_without_exception_text() -> None:
    site = raise_site(_caught())
    assert site.endswith(" in _boom")
    assert "test_failure_trace.py:" in site
    assert "detail that must not appear" not in site


def test_an_exception_that_was_never_raised_has_no_site() -> None:
    assert raise_site(ValueError("x")) == ""


def test_paths_are_package_relative(monkeypatch: pytest.MonkeyPatch) -> None:
    from agenthicc.runners import failure_trace

    cases = {
        "/usr/lib/python3/site-packages/lauren_ai/_transport/_anthropic.py": "lauren_ai/_transport/_anthropic.py",
        "/root/repo/src/agenthicc/runners/agent_turn.py": "agenthicc/runners/agent_turn.py",
        "/a/b/c/d/e.py": "c/d/e.py",
    }
    for filename, expected in cases.items():
        assert failure_trace._package_relative(filename) == expected


def test_a_hostile_frame_name_cannot_inject_lines_or_markup() -> None:
    def make() -> BaseException:
        code = compile("def evil():\n    raise ValueError('x')\n", "bad\nname<script>.py", "exec")
        namespace: dict[str, object] = {}
        exec(code, namespace)
        function = namespace["evil"]
        assert callable(function)
        try:
            function()
        except ValueError as exc:
            return exc
        raise AssertionError("unreachable")

    site = raise_site(make())
    assert "\n" not in site
    assert site.endswith(" in evil")
    assert ":2 in" in site  # the line number keeps its colon
    assert len(site) <= 160


def test_the_cause_chain_names_types_nearest_first_and_is_bounded() -> None:
    try:
        try:
            raise KeyError("a")
        except KeyError as inner:
            raise ValueError("b") from inner
    except ValueError as middle:
        try:
            raise RuntimeError("c") from middle
        except RuntimeError as outer:
            assert cause_types(outer) == ("ValueError", "KeyError")
    assert cause_types(ValueError("alone")) == ()


def test_a_suppressed_context_is_not_a_cause() -> None:
    try:
        try:
            raise KeyError("a")
        except KeyError:
            raise ValueError("b") from None
    except ValueError as exc:
        assert cause_types(exc) == ()


def test_the_block_is_redacted_and_bounded() -> None:
    try:
        raise RuntimeError("token=abc123 Authorization: Bearer sk-live-999 " + "x" * 20_000)
    except RuntimeError as exc:
        block = traceback_block(exc, turn_id="turn-1", at=0.0)
    assert "abc123" not in block
    assert "sk-live-999" not in block
    assert "turn=turn-1" in block
    assert "RuntimeError" in block
    assert "traceback truncated" in block
    assert len(block) < 13_000


def test_the_log_is_owner_only_and_appends(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "s.log"
    append_block(path, "first\n")
    append_block(path, "second\n")
    assert path.read_text(encoding="utf-8") == "first\nsecond\n"
    assert os.stat(path).st_mode & 0o777 == 0o600


# ── a retry line ────────────────────────────────────────────────────────────


def test_a_retry_line_is_one_bounded_identifiers_only_line() -> None:
    line = retry_line(
        scope="transport",
        provider="anthropic",
        attempt=2,
        max_retries=10,
        delay_s=3.46,
        error_type="ReadTimeout",
        raised_at="httpx/_exceptions.py:12 in map_exceptions",
        at=0.0,
    )
    assert line.endswith(
        "retry scope=transport provider=anthropic attempt=2/10 delay=3.5s "
        "error=ReadTimeout at httpx/_exceptions.py:12 in map_exceptions\n"
    )
    assert line.count("\n") == 1


def test_a_hostile_retry_field_cannot_inject_lines_or_overflow() -> None:
    line = retry_line(
        scope="x\ny",
        provider="a\nb" + "p" * 1000,
        attempt=-1,
        max_retries=-2,
        delay_s=-5.0,
        error_type="E\nrror",
        raised_at="r\n" * 500,
        at=0.0,
    )
    assert line.count("\n") == 1
    assert len(line) <= 401
    assert "attempt=0/0 delay=0.0s" in line


# ── an advisory failure ─────────────────────────────────────────────────────


def _failure() -> RuntimeError:
    try:
        raise RuntimeError("password=hunter2 Authorization: Bearer sk-live-1 prompt text")
    except RuntimeError as exc:
        return exc


def test_a_swallowed_failure_is_recorded_once_per_session_and_site(
    _isolated_home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING", logger="agenthicc.runners.failure_trace"):
        assert record_advisory_failure("site.one", _failure(), session_id="s1") is True
        assert record_advisory_failure("site.one", _failure(), session_id="s1") is False
        assert record_advisory_failure("site.two", _failure(), session_id="s1") is True
        assert record_advisory_failure("site.one", _failure(), session_id="s2") is True
    assert [record.levelname for record in caplog.records] == ["WARNING"] * 3
    text = _log(_isolated_home)
    assert text.count("--- site.one failed and was skipped") == 1
    assert text.count("--- site.two failed and was skipped") == 1
    assert "RuntimeError" in text and "_failure" in text
    assert "hunter2" not in text and "sk-live-1" not in text and "<redacted>" in text
    assert (_isolated_home / ".agenthicc" / "logs" / "s1.log").stat().st_mode & 0o777 == 0o600


def test_the_warning_line_names_the_site_and_type_never_the_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level("WARNING", logger="agenthicc.runners.failure_trace"):
        record_advisory_failure("site.line", _failure(), session_id="")
    (record,) = caplog.records
    message = record.getMessage()
    assert message.startswith("agenthicc: site.line failed and was skipped (RuntimeError at ")
    assert "hunter2" not in message and "prompt text" not in message
    assert record.exc_info is None  # a traceback through logging would bypass the redaction


def test_without_a_session_nothing_is_written(_isolated_home: Path) -> None:
    assert record_advisory_failure("site.nosession", _failure(), session_id="") is True
    assert not (_isolated_home / ".agenthicc").exists()


def test_an_unwritable_log_never_raises(
    _isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(path: Path, block: str) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr("agenthicc.runners.failure_trace.append_block", refuse)
    assert record_advisory_failure("site.readonly", _failure(), session_id="s1") is True


# ── the swallow sites that now record ───────────────────────────────────────


async def test_a_browser_that_fails_to_close_is_recorded_once(_isolated_home: Path) -> None:
    from types import SimpleNamespace

    from agenthicc.runners.agent_turn import AgentTurnRunner

    async def refuse() -> None:
        raise OSError("browser pid=4242 would not stop")

    runner = AgentTurnRunner.__new__(AgentTurnRunner)
    runner._ctx = SimpleNamespace(  # type: ignore[assignment]
        browser_manager=SimpleNamespace(close_runtime=refuse), conversation_id="s1"
    )
    await runner._close_browser_after_failure()
    await runner._close_browser_after_failure()
    text = _log(_isolated_home)
    assert text.count("agent_turn.close_browser_after_failure failed and was skipped") == 1
    assert "OSError" in text


async def test_a_rollback_that_fails_is_recorded_and_the_retry_still_runs(
    _isolated_home: Path,
) -> None:
    from agenthicc.runners.retry import RetryConfig, run_with_transport_retry

    attempts = 0

    class _Timeout(Exception):
        status_code = 503

    async def turn() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _Timeout("overloaded")

    def reset() -> None:
        raise ValueError("approval memory is unreadable")

    await run_with_transport_retry(
        turn,
        config=RetryConfig(max_retries=2, base_delay_s=0.0, jitter=False),
        reset_fns=[reset],
        session_id="s1",
    )
    assert attempts == 2
    assert "retry.reset_side_effects failed and was skipped" in _log(_isolated_home)


def test_a_usage_subscriber_that_raises_is_recorded_and_the_others_still_run(
    _isolated_home: Path,
) -> None:
    from agenthicc.runners.usage_ledger import UsageLedger

    ledger = UsageLedger("s1")
    seen: list[object] = []

    def broken(_snapshot: object) -> None:
        raise KeyError("subscriber bug")

    ledger.subscribe(broken)
    ledger.subscribe(seen.append)
    ledger._notify()
    ledger._notify()
    assert len(seen) == 2
    text = _log(_isolated_home)
    assert text.count("usage_ledger.subscriber failed and was skipped") == 1


# ── /status names both logs ─────────────────────────────────────────────────


def _status(session_id: str) -> dict[str, str]:
    from agenthicc.tui.conversation_store import AppState
    from agenthicc.tui.statusline import status_report

    state = AppState.create()
    state.conversation.session_id.set(session_id)
    return dict(status_report(state))


def test_status_labels_the_conversation_log_and_hides_a_diagnostics_log_that_is_not_there(
    _isolated_home: Path,
) -> None:
    rows = _status("s1")
    assert rows["Conversation log"].endswith("conversation.jsonl")
    assert "Log" not in rows and "Diagnostics log" not in rows


def test_status_names_the_diagnostics_log_once_it_exists(_isolated_home: Path) -> None:
    append_block(_isolated_home / ".agenthicc" / "logs" / "s1.log", "something\n")
    rows = _status("s1")
    assert rows["Diagnostics log"] == str(_isolated_home / ".agenthicc" / "logs" / "s1.log")
    assert rows["Conversation log"].endswith("conversation.jsonl")
    assert rows["Conversation log"] != rows["Diagnostics log"]


def test_status_has_neither_log_before_the_session_is_saved() -> None:
    rows = _status("")
    assert "Conversation log" not in rows and "Diagnostics log" not in rows
