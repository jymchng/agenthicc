"""Where an unexpected failure was raised, and the traceback kept for ``/logs``."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agenthicc.runners.failure_trace import (
    append_traceback,
    cause_types,
    raise_site,
    traceback_block,
)

pytestmark = pytest.mark.unit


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
    append_traceback(path, "first\n")
    append_traceback(path, "second\n")
    assert path.read_text(encoding="utf-8") == "first\nsecond\n"
    assert os.stat(path).st_mode & 0o777 == 0o600
