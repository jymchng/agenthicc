"""SUBAGENT-32: assembling the project instruction block."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agenthicc.config import (
    DEFAULT_INSTRUCTION_CHARS,
    AgenthiccConfig,
    InstructionSettings,
    _dict_to_config,
)
from agenthicc.project_instructions import (
    ProjectInstructions,
    bind_project_instructions,
    current_project_instructions,
    load_project_instructions,
    project_instruction_files,
)

pytestmark = pytest.mark.unit

SETTINGS = InstructionSettings()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    directory = tmp_path / "home"
    (directory / ".agenthicc").mkdir(parents=True)
    return directory


@pytest.fixture
def root(tmp_path: Path) -> Path:
    directory = tmp_path / "repo"
    directory.mkdir()
    return directory


def _load(
    root: Path,
    home: Path,
    *,
    trusted: bool = True,
    settings: InstructionSettings = SETTINGS,
) -> ProjectInstructions:
    return load_project_instructions(settings, root=root, home=home, trusted=trusted)


def test_no_file_is_an_empty_block_and_no_issue(root: Path, home: Path) -> None:
    result = _load(root, home)
    assert result == ProjectInstructions()
    assert result.text == ""


def test_files_render_in_a_fixed_order_with_the_later_one_last(root: Path, home: Path) -> None:
    (root / "CLAUDE.md").write_text("claude text\n")
    (root / "AGENTS.md").write_text("agents text\n")
    (home / ".agenthicc" / "AGENTS.md").write_text("user text\n")

    result = _load(root, home)

    text = result.text
    assert text.startswith("## PROJECT INSTRUCTIONS\n")
    assert text.index("user text") < text.index("agents text") < text.index("claude text")
    assert [source.scope for source in result.sources] == ["user", "project", "project"]
    assert "the later file wins" in text
    assert result.issues == ()


def test_the_block_is_the_same_bytes_every_time_and_holds_no_path(root: Path, home: Path) -> None:
    (root / "AGENTS.md").write_text("rule\n")
    first, second = _load(root, home), _load(root, home)
    assert first.text == second.text
    assert str(root) not in first.text and str(home) not in first.text


def test_an_oversize_file_is_cut_with_a_visible_marker_that_counts_the_bytes(
    root: Path, home: Path
) -> None:
    settings = InstructionSettings(max_chars=1000)
    body = "x" * 999 + "é" * 501  # 1500 characters, 2001 bytes
    (root / "AGENTS.md").write_text(body, encoding="utf-8")

    result = _load(root, home, settings=settings)

    kept = body[:1000]
    omitted = len(body.encode()) - len(kept.encode())
    assert result.text.endswith(f"[truncated: {omitted} bytes omitted]")
    assert kept in result.text and body not in result.text
    assert result.sources[0].omitted_bytes == omitted


def test_a_file_exactly_at_the_cap_is_not_marked(root: Path, home: Path) -> None:
    (root / "AGENTS.md").write_text("y" * 1000)
    result = _load(root, home, settings=InstructionSettings(max_chars=1000))
    assert "truncated" not in result.text


def test_a_huge_file_is_not_read_whole(
    root: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "AGENTS.md").write_bytes(b"z" * 5_000_000)
    reads: list[int] = []
    original = Path.open

    def spy(self: Path, *args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        handle = original(self, *args, **kwargs)  # type: ignore[call-overload]
        if self.name == "AGENTS.md":
            inner = handle.read

            def read(size: int = -1) -> bytes:
                reads.append(size)
                return inner(size)  # type: ignore[no-any-return]

            handle.read = read  # type: ignore[method-assign]
        return handle

    monkeypatch.setattr(Path, "open", spy)
    result = _load(root, home, settings=InstructionSettings(max_chars=1000))
    assert reads == [4000]
    assert "[truncated: 4999000 bytes omitted]" in result.text


def test_a_cut_inside_a_multibyte_character_is_not_an_encoding_error(
    root: Path, home: Path
) -> None:
    (root / "AGENTS.md").write_text("😀" * 2000, encoding="utf-8")
    result = _load(root, home, settings=InstructionSettings(max_chars=1000))
    assert result.issues == ()
    assert "😀" * 1000 in result.text


def test_a_missing_file_is_silent(root: Path, home: Path) -> None:
    (root / "AGENTS.md").write_text("only this\n")
    result = _load(root, home)
    assert result.issues == ()
    assert [source.path.name for source in result.sources] == ["AGENTS.md"]


def test_a_file_that_is_not_utf8_is_named_and_the_others_still_load(root: Path, home: Path) -> None:
    (root / "AGENTS.md").write_bytes(b"ok \xff\xfe")
    (root / "CLAUDE.md").write_text("claude\n")

    result = _load(root, home)

    assert [(issue.path.name, issue.code) for issue in result.issues] == [("AGENTS.md", "not_utf8")]
    assert "claude" in result.text
    assert "ok" not in result.text


def test_a_directory_in_place_of_a_file_is_not_a_file(root: Path, home: Path) -> None:
    (root / "AGENTS.md").mkdir()
    result = _load(root, home)
    assert [issue.code for issue in result.issues] == ["not_a_file"]
    assert result.text == ""


def test_an_unreadable_file_is_named_and_does_not_raise(
    root: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "AGENTS.md").write_text("secret rule\n")
    original = Path.open

    def deny(self: Path, *args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        if self.name == "AGENTS.md":
            raise PermissionError("denied")
        return original(self, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(Path, "open", deny)
    result = _load(root, home)
    assert [(issue.code, issue.detail) for issue in result.issues] == [
        ("unreadable", "PermissionError")
    ]
    assert result.text == ""


def test_a_link_out_of_the_repository_is_not_followed(
    root: Path, home: Path, tmp_path: Path
) -> None:
    secret = tmp_path / "outside.txt"
    secret.write_text("TOKEN=abc\n")
    os.symlink(secret, root / "AGENTS.md")

    result = _load(root, home)

    assert [issue.code for issue in result.issues] == ["outside_workspace"]
    assert "TOKEN" not in result.text


def test_a_link_inside_the_repository_is_one_file_not_two(root: Path, home: Path) -> None:
    (root / "AGENTS.md").write_text("shared rules\n")
    os.symlink(root / "AGENTS.md", root / "CLAUDE.md")

    result = _load(root, home)

    assert result.text.count("shared rules") == 1
    assert len(result.sources) == 1


def test_an_untrusted_directory_skips_the_project_files_and_names_them(
    root: Path, home: Path
) -> None:
    (root / "AGENTS.md").write_text("project rule\n")
    (home / ".agenthicc" / "AGENTS.md").write_text("user rule\n")

    result = _load(root, home, trusted=False)

    assert "user rule" in result.text and "project rule" not in result.text
    assert [(issue.path.name, issue.code) for issue in result.issues] == [
        ("AGENTS.md", "untrusted")
    ]


def test_the_users_own_file_is_read_for_an_untrusted_directory_that_has_no_project_files(
    root: Path, home: Path
) -> None:
    (home / ".agenthicc" / "AGENTS.md").write_text("user rule\n")
    result = _load(root, home, trusted=False)
    assert "user rule" in result.text
    assert result.issues == ()


def test_the_off_switch_reads_nothing(root: Path, home: Path) -> None:
    (root / "AGENTS.md").write_text("rule\n")
    (home / ".agenthicc" / "AGENTS.md").write_text("user rule\n")
    result = _load(root, home, settings=InstructionSettings(enabled=False))
    assert result == ProjectInstructions()


def test_an_empty_file_adds_nothing(root: Path, home: Path) -> None:
    (root / "AGENTS.md").write_text("\n\n")
    assert _load(root, home).text == ""


def test_project_instruction_files_names_only_regular_files(root: Path) -> None:
    (root / "AGENTS.md").write_text("x")
    (root / "CLAUDE.md").mkdir()
    assert project_instruction_files(root) == ("AGENTS.md",)


def test_the_block_is_bound_to_the_context_that_set_it() -> None:
    assert current_project_instructions() is None
    block = ProjectInstructions(text="t")
    with bind_project_instructions(block):
        assert current_project_instructions() is block
    assert current_project_instructions() is None


def test_the_settings_default_to_on_and_parse_from_toml() -> None:
    assert AgenthiccConfig().instructions == InstructionSettings(True, DEFAULT_INSTRUCTION_CHARS)
    parsed = _dict_to_config({"instructions": {"enabled": False, "max_chars": 5000}})
    assert parsed.instructions == InstructionSettings(False, 5000)


@pytest.mark.parametrize("value", [10, 10**9, "many", True, 1.5])
def test_a_max_chars_outside_its_range_is_a_configuration_error(value: object) -> None:
    with pytest.raises(ValueError, match="instructions.max_chars"):
        _dict_to_config({"instructions": {"max_chars": value}})
