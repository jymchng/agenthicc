"""Reference documentation stays in step with the commands it describes."""

from __future__ import annotations

from pathlib import Path

import pytest

from agenthicc.commands.builtins import build_builtin_registry

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


def test_prd266_help_and_cli_reference_mention_completion_refresh_cache() -> None:
    command = build_builtin_registry().get("/model")
    assert command is not None
    help_text = f"{command.description} {command.argument_hint}"
    assert "completes" in help_text.casefold()
    assert "refresh" in help_text and "cache" in help_text and "<model-id>" in help_text

    reference = (ROOT / "docs" / "reference" / "cli.md").read_text(encoding="utf-8")
    for needle in ("/model refresh", "/model cache", "completes its argument", "/model MODEL-ID"):
        assert needle in reference, needle

    commands = (ROOT / "docs" / "usage" / "06-commands.md").read_text(encoding="utf-8")
    assert "refresh [profile" in commands and "cache" in commands
