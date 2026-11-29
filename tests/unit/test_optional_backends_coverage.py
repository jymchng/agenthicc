"""Portable tests for optional and platform-specific adapters."""

from __future__ import annotations

import sys
import types

import pytest

from agenthicc.tui.cbreak_reader import Key

pytestmark = pytest.mark.unit


def test_windows_decoder_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    import agenthicc.tui.terminal.windows_backend as win

    assert win._decode_key_event(win._VK_TAB, "", win._SHIFT_PRESSED) == (Key.SHIFT_TAB, "")
    assert win._decode_key_event(win._VK_TAB, "", 0) == (Key.TAB, "")
    # TUX-04: the console reports Enter's modifiers, so Ctrl+Enter is its own key.
    assert win._decode_key_event(win._VK_RETURN, "", win._LEFT_CTRL_PRESSED) == (
        Key.MODIFIED,
        "ctrl+enter",
    )
    for vk, (expected, _name) in win._VK_KEYS.items():
        assert win._decode_key_event(vk, "", 0) == (expected, "")
    for char, expected in (
        ("\x03", Key.CTRL_C),
        ("\x04", Key.CTRL_D),
        ("\x15", Key.CTRL_U),
        ("\x16", Key.CTRL_V),
        ("\x08", Key.BACKSPACE),
        ("\r", Key.ENTER),
        ("\n", Key.CTRL_ENTER),
        ("\t", Key.TAB),
        ("@", Key.AT),
        ("x", Key.CHAR),
    ):
        decoded = win._decode_key_event(0, char, 0)
        assert decoded is not None and decoded[0] is expected
    assert win._decode_key_event(0, "", 0) is None
    backend = win.WindowsBackend()
    fake_msvcrt = types.ModuleType("msvcrt")
    fake_msvcrt.getwch = lambda: "x"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    assert backend._read_key_getwch() == (Key.CHAR, "x")
    values = iter(["\xe0", "H"])
    fake_msvcrt.getwch = lambda: next(values)  # type: ignore[attr-defined]
    assert backend._read_key_getwch() == (Key.UP, "")
    values = iter(["\x00", "\x0f"])
    fake_msvcrt.getwch = lambda: next(values)  # type: ignore[attr-defined]
    assert backend._read_key_getwch() == (Key.SHIFT_TAB, "")
    assert backend.is_interactive() is False


def test_posix_backend_noninteractive(monkeypatch: pytest.MonkeyPatch) -> None:
    import agenthicc.tui.terminal.posix_backend as posix

    monkeypatch.setattr(posix.sys.stdin, "isatty", lambda: False)
    backend = posix.PosixBackend()
    assert backend.is_interactive() is False
    with backend.enter_raw_mode():
        pass
    backend.restore()


def test_outlook_non_windows_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    import agenthicc.tools.outlook.win32_backend as outlook

    monkeypatch.setattr(outlook, "WIN32_AVAILABLE", False)
    assert outlook.list_emails() == outlook._NOT_WINDOWS
    assert outlook.read_email(1) == outlook._NOT_WINDOWS
    assert outlook.send_email(["x@example.com"], "subject", "body") == outlook._NOT_WINDOWS
    assert outlook.reply_email(1, "body") == outlook._NOT_WINDOWS
    assert outlook.search_emails("query") == outlook._NOT_WINDOWS
    assert outlook.move_email(1, "Archive") == outlook._NOT_WINDOWS
    assert outlook.list_folders() == outlook._NOT_WINDOWS
    assert outlook.calendar_events("2026-01-01", "2026-01-02") == outlook._NOT_WINDOWS
    assert outlook.create_event("x", "2026-01-01", "2026-01-01") == outlook._NOT_WINDOWS
    assert outlook.word_read_document("x.docx") == outlook._NOT_WINDOWS
    assert outlook.excel_read_range("x.xlsx") == outlook._NOT_WINDOWS
    assert outlook.run_vba_macro("macro") == outlook._NOT_WINDOWS
