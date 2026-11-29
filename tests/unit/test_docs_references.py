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


def test_prd267_cli_and_command_reference_mention_effort() -> None:
    from agenthicc.cli.parser import _fast_help_parser
    from agenthicc.effort import LADDER

    command = build_builtin_registry().get("/effort")
    assert command is not None
    assert "save" in command.argument_hint and "custom" in command.argument_hint

    flag_help = _fast_help_parser().format_help()
    assert "--effort" in flag_help and "custom:<string>" in " ".join(flag_help.split())

    reference = (ROOT / "docs" / "reference" / "cli.md").read_text(encoding="utf-8")
    ladder = ", ".join(f"`{level}`" for level in LADDER[:-2])
    assert f"{ladder}, `xhigh`, `max`" in reference or all(f"`{x}`" in reference for x in LADDER)
    for needle in (
        "--effort LEVEL",
        "custom:<string>",
        "never written to the configuration",
        "/effort save",
        "## Reasoning effort",
        "wins until restart",
        "Only `/effort save` writes",
    ):
        assert needle in reference, needle

    commands = (ROOT / "docs" / "usage" / "06-commands.md").read_text(encoding="utf-8")
    assert "`/effort`" in commands and "custom STRING" in commands

    configuration = (ROOT / "docs" / "guides" / "configuration.md").read_text(encoding="utf-8")
    assert 'effort = ""' in configuration and "--set execution.effort=high" in configuration
