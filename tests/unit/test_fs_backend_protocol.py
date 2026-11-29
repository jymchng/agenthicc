"""Unit tests for the FilesystemBackend protocol and its data structures."""

from __future__ import annotations

import dataclasses

import pytest

from agenthicc.tools.fs.backend import FileEntry, FileStat, FilesystemBackend, GrepMatch
from agenthicc.tools.fs.linux import LinuxFilesystemBackend

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# FileStat
# ---------------------------------------------------------------------------


def test_filestat_is_frozen():
    fs = FileStat(
        path="x",
        size=10,
        is_dir=False,
        is_file=True,
        modified_at=0.0,
        created_at=0.0,
    )
    with pytest.raises((dataclasses.FrozenInstanceError, AttributeError)):
        fs.size = 99  # type: ignore[misc]


# ---------------------------------------------------------------------------
# FileEntry
# ---------------------------------------------------------------------------


def test_fileentry_defaults():
    entry = FileEntry("f.txt", "rel/f.txt", False)
    assert entry.size == -1


# ---------------------------------------------------------------------------
# GrepMatch
# ---------------------------------------------------------------------------


def test_grepmatch_fields():
    gm = GrepMatch(path="a.py", line_number=5, line="def foo():", match_start=0, match_end=3)
    assert gm.path == "a.py"
    assert gm.line_number == 5
    assert gm.line == "def foo():"
    assert gm.match_start == 0
    assert gm.match_end == 3


# ---------------------------------------------------------------------------
# Protocol runtime check
# ---------------------------------------------------------------------------


def test_linux_isinstance_check():
    assert isinstance(LinuxFilesystemBackend(), FilesystemBackend)
