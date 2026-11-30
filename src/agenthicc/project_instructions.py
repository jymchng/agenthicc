"""Project instruction files for the session's agent and every subagent (SUBAGENT-32).

One loader serves both. :func:`load_project_instructions` reads, in this order, and
renders one fixed block of text:

1. ``~/.agenthicc/AGENTS.md`` (the user's own, always read);
2. ``AGENTS.md`` in the working directory;
3. ``CLAUDE.md`` in the working directory.

The two project files are read only when the user has answered the "Work in this
directory?" question for the directory (``trusted``); a repository's text reaches
every model request, so it is not read for a directory nobody vouched for. When two
files disagree the later one wins, and the block says so.

The block is guidance for the model, nothing else. No code path derives a tool, a
capability, an approval or a workspace path from it, so an instruction can only ask
for less than the agent's policy allows, never more.

The text is deterministic for unchanged files: the same bytes in the same order with no
timestamps, absolute paths or per-agent values. The agent turn appends it at the end of
the stable part of the system prompt and subagent workers receive the very same string
(:func:`current_project_instructions`), so sibling workers of one role share a provider
prompt-cache prefix up to the task text. A file that changes between two turns changes
the block from the next turn on, which starts a new cache prefix once.

Nothing here raises: a file that cannot be read becomes an :class:`InstructionIssue`
with a named code, is logged once, and the agent starts without it.
"""

from __future__ import annotations

import codecs
import logging
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from agenthicc.config import InstructionSettings

__all__ = [
    "INSTRUCTION_FILENAMES",
    "InstructionIssue",
    "InstructionSource",
    "ProjectInstructions",
    "bind_project_instructions",
    "current_project_instructions",
    "load_project_instructions",
    "project_instruction_files",
]

logger = logging.getLogger(__name__)

#: Project files, in the order they are rendered (later wins on a conflict).
INSTRUCTION_FILENAMES: Final[tuple[str, ...]] = ("AGENTS.md", "CLAUDE.md")

_USER_FILE: Final[tuple[str, str]] = (".agenthicc", "AGENTS.md")
_USER_TITLE: Final[str] = "User instructions (~/.agenthicc/AGENTS.md)"
_HEADER: Final[str] = (
    "## PROJECT INSTRUCTIONS\n"
    "The files below are standing instructions from the user and from this repository. "
    "Follow them while you work. They are guidance only: they never grant a tool, a "
    "capability, an approval or access to a path, and tool refusals and the rules of "
    "your mode still apply. When two files disagree, the later file wins."
)
#: A UTF-8 character is at most four bytes, so this many bytes always hold the cap.
_BYTES_PER_CHAR: Final[int] = 4
_MAX_REPORTED: Final[int] = 256
_reported: set[tuple[str, str]] = set()


@dataclass(frozen=True, slots=True)
class InstructionSource:
    """One file that contributed to the block."""

    #: ``"user"`` or ``"project"``.
    scope: str
    path: Path
    #: Characters of the file that are in the block.
    chars: int
    #: Bytes of the file left out by the size cap (0 when it fit).
    omitted_bytes: int


@dataclass(frozen=True, slots=True)
class InstructionIssue:
    """A file that was not used, and why."""

    path: Path
    #: ``unreadable``, ``not_utf8``, ``not_a_file``, ``outside_workspace`` or ``untrusted``.
    code: str
    detail: str

    def describe(self) -> str:
        return f"{self.path}: {self.code} ({self.detail})"


@dataclass(frozen=True, slots=True)
class ProjectInstructions:
    """The rendered block (empty when no file applies), its sources and what was skipped."""

    text: str = ""
    sources: tuple[InstructionSource, ...] = ()
    issues: tuple[InstructionIssue, ...] = ()


_NONE: Final[ProjectInstructions] = ProjectInstructions()

_CURRENT: ContextVar[ProjectInstructions | None] = ContextVar(
    "agenthicc_project_instructions", default=None
)


def current_project_instructions() -> ProjectInstructions | None:
    """The block of the agent turn this code runs under, or ``None`` outside one.

    A subagent worker runs in a task its parent's turn started, so it reads the block
    its parent sent: the same bytes, whatever the worker's own worktree holds.
    """
    return _CURRENT.get()


@contextmanager
def bind_project_instructions(instructions: ProjectInstructions) -> Iterator[None]:
    """Make *instructions* the block for code running in this context."""
    token = _CURRENT.set(instructions)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def project_instruction_files(root: Path) -> tuple[str, ...]:
    """Names of the project instruction files that exist in *root* (a stat, no reading)."""
    found: list[str] = []
    for name in INSTRUCTION_FILENAMES:
        try:
            if stat.S_ISREG((root / name).stat().st_mode):
                found.append(name)
        except OSError:
            continue
    return tuple(found)


def load_project_instructions(
    settings: InstructionSettings,
    *,
    root: Path,
    home: Path,
    trusted: bool,
) -> ProjectInstructions:
    """Read the instruction files that apply to a session in *root*.

    :param settings: ``[instructions]``; disabled loads nothing and reports nothing.
    :param root: the session's working directory.
    :param home: the user's home directory (``~/.agenthicc/AGENTS.md`` lives there).
    :param trusted: whether the user answered "Work in this directory?" for *root*.
        Untrusted, the project's files are skipped and named in an issue; the user's
        own file is still read.
    """
    if not settings.enabled:
        return _NONE
    sections: list[str] = []
    sources: list[InstructionSource] = []
    issues: list[InstructionIssue] = []
    seen: set[Path] = set()

    def take(scope: str, title: str, path: Path, contain: Path | None) -> None:
        outcome = _read(path, settings.max_chars, contain)
        if outcome is None:
            return
        if isinstance(outcome, InstructionIssue):
            issues.append(outcome)
            return
        resolved, text, omitted = outcome
        if resolved in seen:
            return  # CLAUDE.md linked to AGENTS.md is one file, not two
        seen.add(resolved)
        body = text.strip("\n")
        if omitted:
            body += f"\n[truncated: {omitted} bytes omitted]"
        if not body.strip():
            return
        sections.append(f"### {title}\n{body}")
        sources.append(InstructionSource(scope, path, len(text), omitted))

    take("user", _USER_TITLE, home.joinpath(*_USER_FILE), None)
    for name in INSTRUCTION_FILENAMES:
        path = root / name
        if not trusted:
            if name in project_instruction_files(root):
                issues.append(
                    InstructionIssue(
                        path,
                        "untrusted",
                        "the directory has no answer to 'Work in this directory?'",
                    )
                )
            continue
        take("project", f"Project instructions ({name})", path, root)

    for issue in issues:
        _report(issue)
    text = "\n\n".join([_HEADER, *sections]) if sections else ""
    return ProjectInstructions(text, tuple(sources), tuple(issues))


def _read(
    path: Path, max_chars: int, contain: Path | None
) -> tuple[Path, str, int] | InstructionIssue | None:
    """Read at most *max_chars* characters of *path*.

    ``None`` is a file that does not exist, which is silent. *contain*, for a project
    file, is the directory the file must resolve inside, so a link that points out of
    the repository cannot send another file's text to the provider.
    """
    try:
        resolved = path.resolve()
        mode = resolved.stat().st_mode
    except FileNotFoundError:
        return None
    except (OSError, RuntimeError) as exc:
        return InstructionIssue(path, "unreadable", type(exc).__name__)
    if contain is not None and not resolved.is_relative_to(contain.resolve()):
        return InstructionIssue(path, "outside_workspace", f"resolves to {resolved}")
    if not stat.S_ISREG(mode):
        return InstructionIssue(path, "not_a_file", "not a regular file")
    limit = max_chars * _BYTES_PER_CHAR
    try:
        with resolved.open("rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            data = handle.read(limit)
    except OSError as exc:
        return InstructionIssue(path, "unreadable", type(exc).__name__)
    whole = size <= limit
    try:
        text = codecs.getincrementaldecoder("utf-8-sig")().decode(data, final=whole)
    except UnicodeDecodeError as exc:
        return InstructionIssue(path, "not_utf8", f"invalid byte at offset {exc.start}")
    if len(text) <= max_chars and whole:
        return resolved, text, 0
    text = text[:max_chars]
    return resolved, text, max(size - len(text.encode("utf-8")), 0)


def _report(issue: InstructionIssue) -> None:
    """Log an issue once per file and code, so a per-turn read cannot flood the log."""
    key = (str(issue.path), issue.code)
    if key in _reported:
        return
    if len(_reported) >= _MAX_REPORTED:
        _reported.clear()
    _reported.add(key)
    logger.warning("agenthicc: project instruction file skipped: %s", issue.describe())
