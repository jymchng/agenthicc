"""PRD-267: the ordered reasoning-effort ladder, ``custom`` values and precedence."""

from __future__ import annotations

import itertools
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from agenthicc import effort
from agenthicc.effort import (
    EFFORTS,
    LADDER,
    EffortError,
    EffortResolution,
    parse_effort,
    provider_effort,
    rank,
    resolve_effort,
)

pytestmark = pytest.mark.unit

_SRC = Path(effort.__file__).resolve().parent


def test_prd267_ladder_is_seven_ordered_values() -> None:
    assert LADDER == ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def test_prd267_ladder_aliases_are_identical() -> None:
    """Identity, not equality, so a call site cannot grow its own literal again."""
    from agenthicc.agents import definitions
    from agenthicc.subagents import tool

    assert EFFORTS is LADDER
    assert definitions._EFFORTS is LADDER
    assert tool._EFFORTS is LADDER


def test_prd267_ladder_literal_appears_exactly_once_in_source() -> None:
    """The triplication cannot silently return: one tuple literal, in ``effort.py``."""
    literal = re.compile(r"""["']none["']\s*,\s*["']minimal["']\s*,\s*["']low["']""")
    holders = sorted(
        str(path.relative_to(_SRC))
        for path in _SRC.rglob("*.py")
        if literal.search(path.read_text(encoding="utf-8"))
    )
    assert holders == ["effort.py"]


def test_prd267_rank_is_total_and_monotonic() -> None:
    ranks = [rank(value) for value in LADDER]
    assert ranks == list(range(7))
    assert all(a < b for a, b in itertools.pairwise(ranks))  # type: ignore[operator]


@pytest.mark.parametrize("value", ["custom:ultra", "bogus", "", "HIGH"])
def test_prd267_custom_and_unknown_rank_none(value: str) -> None:
    assert rank(value) is None


@pytest.mark.parametrize(
    ("stored", "expected"),
    [("high", "high"), ("custom:ultra", "ultra"), ("custom:a:b", "a:b"), ("", "")],
)
def test_prd267_provider_effort_strips_only_the_custom_prefix(stored: str, expected: str) -> None:
    assert provider_effort(stored) == expected


@pytest.mark.parametrize(
    ("text", "stored"),
    [
        ("high", "high"),
        ("  HIGH ", "high"),
        ("Max", "max"),
        ("none", "none"),
        ("custom:ultra", "custom:ultra"),
        ("custom ultra", "custom:ultra"),
        ("CUSTOM:Ultra", "custom:Ultra"),  # the string is verbatim; only the prefix folds
        ("custom:a.b_c:d-e", "custom:a.b_c:d-e"),
    ],
)
def test_prd267_parse_effort_accepts_ladder_and_custom(text: str, stored: str) -> None:
    assert parse_effort(text) == stored


@pytest.mark.parametrize(
    ("payload", "accepted"),
    [
        ("", False),
        ("a", True),
        ("a" * 64, True),
        ("a" * 65, False),
        ("a", True),
        ("A", True),
        ("0", True),
        (".", True),
        ("_", True),
        (":", True),
        ("-", True),
        (" ", False),
        ("a b", False),
        ("\t", False),
        ('"', False),
        ("'", False),
        (";", False),
        (",", False),
        ("é", False),
        ("\x00", False),
        ("a\n", False),
        ("a\x1b[31m", False),
    ],
)
def test_prd267_custom_length_and_charset_table(payload: str, accepted: bool) -> None:
    text = f"custom:{payload}"
    if accepted:
        assert parse_effort(text) == text
        return
    with pytest.raises(EffortError) as caught:
        parse_effort(text)
    message = str(caught.value)
    assert "\n" not in message and "\x1b" not in message
    assert len(message) < 200
    # The message is a fixed rule (or carries only an integer length), so it is
    # identical for every payload that fails the same rule: nothing is echoed.
    if len(payload) <= 64:
        twin = "" if not payload.strip(" ") else "!"
        with pytest.raises(EffortError) as other:
            parse_effort(f"custom:{twin}")
        assert str(other.value) == message


def test_prd267_custom_with_a_space_separator_must_not_hide_extra_words() -> None:
    with pytest.raises(EffortError):
        parse_effort("custom ultra high")


@pytest.mark.parametrize("text", ["", "   ", "bogus", "custom", "customx", "high high", "\x00"])
def test_prd267_unknown_values_get_one_bounded_line_naming_the_vocabulary(text: str) -> None:
    with pytest.raises(EffortError) as caught:
        parse_effort(text)
    message = str(caught.value)
    assert "\n" not in message
    assert "none, minimal, low, medium, high, xhigh, max" in message
    assert "custom:<string>" in message
    assert "\x00" not in message


def test_prd267_unknown_value_is_echoed_only_when_it_is_a_safe_token() -> None:
    with pytest.raises(EffortError, match="unknown effort 'bogus'"):
        parse_effort("bogus")
    with pytest.raises(EffortError) as caught:
        parse_effort("x" * 500)
    assert "x" * 500 not in str(caught.value)


@pytest.mark.parametrize(
    ("flag", "session", "config", "value", "source"),
    [
        ("", "", "", "", "none"),
        ("", "", "low", "low", "config"),
        ("", "high", "", "high", "session"),
        ("", "high", "low", "high", "session"),
        ("max", "", "", "max", "--effort"),
        ("max", "", "low", "max", "--effort"),
        ("max", "high", "", "max", "--effort"),
        ("max", "high", "low", "max", "--effort"),
    ],
)
def test_prd267_precedence_is_flag_then_session_then_config(
    flag: str, session: str, config: str, value: str, source: str
) -> None:
    resolved = resolve_effort(flag=flag, session=session, config=config)
    assert (resolved.value, resolved.source) == (value, source)


def test_prd267_flag_reports_the_session_value_it_overrides() -> None:
    assert resolve_effort(flag="max", session="low", config="") == EffortResolution(
        "max", "--effort", "low"
    )
    # Nothing is overridden when the session already agrees with the flag.
    assert resolve_effort(flag="max", session="max", config="").overridden == ""


def test_prd267_importing_config_does_not_import_the_effort_module() -> None:
    """The CLI module budgets have zero tolerance: no effort set, no extra module."""
    program = textwrap.dedent(
        """
        import sys
        import agenthicc.config
        agenthicc.config.load_config(env_overrides=False)
        print("agenthicc.effort" in sys.modules)
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", program],
        capture_output=True,
        text=True,
        check=True,
        cwd=str(_SRC.parent),
    )
    assert result.stdout.strip() == "False"


def test_prd267_existing_error_text_keeps_its_prefix_and_gains_max() -> None:
    from agenthicc.agents.definitions import DefinitionError, parse_definition
    from agenthicc.config import SubagentSettings

    with pytest.raises(ValueError, match=r"^subagents\.default_effort must be one of none, ") as c:
        SubagentSettings(default_effort="turbo")
    assert str(c.value).endswith("xhigh, max")

    source = (
        "---\nname: verifier\ndescription: Checks\nmode: subagent\n"
        "effort: turbo\n---\nVerify carefully."
    )
    with pytest.raises(DefinitionError) as d:
        parse_definition(source, path=Path(".agenthicc/agents/verifier.md"))
    assert str(d.value).endswith(
        "effort must be one of none, minimal, low, medium, high, xhigh, max"
    )


def test_prd267_max_is_now_valid_for_subagents() -> None:
    from agenthicc.agents.definitions import parse_definition
    from agenthicc.config import SubagentSettings

    assert SubagentSettings(default_effort=" MAX ").default_effort == "max"
    spec = parse_definition(
        "---\nname: verifier\ndescription: Checks\nmode: subagent\neffort: max\n---\nGo.",
        path=Path(".agenthicc/agents/verifier.md"),
    )
    assert spec.effort == "max"
