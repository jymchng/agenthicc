"""The shared verdict, repair budget, and scoped generation contract."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal, cast

import pytest

from agenthicc.tools.base import tool_name
from agenthicc.tools.workspace_access import (
    WorkspaceAccessPolicy,
    WorkspaceScope,
    reset_current_workspace_access,
    set_current_workspace_access,
)
from agenthicc.workflows.authoring.budget import RepairBudget, RepairBudgetExhausted
from agenthicc.workflows.authoring.scoped_tools import (
    make_scoped_editor_tools,
    make_scoped_reader_tools,
    make_scoped_writer_tools,
)
from agenthicc.workflows.authoring.verdict import Finding, ValidationReport, decide

pytestmark = pytest.mark.unit

_Writer = Callable[[str, str], Awaitable[dict[str, object]]]


@pytest.mark.parametrize(
    ("severity", "action", "expected"),
    [
        ("error", "approve", "reject"),
        ("error", "reject", "reject"),
        ("warning", "approve", "approve"),
        ("warning", "reject", "reject"),
    ],
)
def test_runner_verdict_requires_a_clean_report_and_agent_approval(
    severity: Literal["error", "warning"],
    action: Literal["approve", "reject"],
    expected: Literal["approve", "reject"],
) -> None:
    report = ValidationReport(
        digest="a" * 64,
        findings=(Finding("tool.name_mismatch", severity, "example.py", 3, "Name mismatch"),),
    )

    assert decide(report, action) == expected


def test_repair_budget_charges_only_the_permitted_routes() -> None:
    original = RepairBudget(max_cycles=3)
    budget = original
    for used in range(1, 4):
        budget = budget.charge()
        assert budget.used == used
    with pytest.raises(RepairBudgetExhausted, match="limit 3"):
        budget.charge()
    assert original.used == 0
    assert budget.used == 3


@pytest.fixture
def scoped_write(tmp_path: Path) -> _Writer:
    return _writer(tmp_path)


def _writer(path: Path) -> _Writer:
    tools = make_scoped_writer_tools(
        path, suffixes=frozenset({".py"}), max_file_bytes=32, max_files=1
    )
    return cast(
        _Writer, next(candidate for candidate in tools if tool_name(candidate) == "write_file")
    )


async def test_scoped_writer_reports_each_rejection(tmp_path: Path, scoped_write: _Writer) -> None:
    for path, content, code in [
        ("../outside.py", "", "path_traversal"),
        (str(tmp_path / "absolute.py"), "", "absolute_path"),
        ("file.md", "", "invalid_suffix"),
        ("large.py", "x" * 33, "file_too_large"),
        (".agenthicc-pending.json", "", "runner_metadata"),
        ("manifest.json", "", "runner_metadata"),
    ]:
        result = await scoped_write(path, content)
        assert result["ok"] is False
        assert result["code"] == code
    assert (await scoped_write("candidate.py", "value = 1"))["ok"] is True
    assert (await scoped_write("other.py", "value = 2"))["code"] == "file_limit"
    assert (await scoped_write("candidate.py", "value = 3"))["ok"] is True
    assert (tmp_path / "candidate.py").read_text(encoding="utf-8") == "value = 3"


async def test_scoped_writer_rejects_symlink(tmp_path: Path, scoped_write: _Writer) -> None:
    outside = tmp_path / "original.txt"
    outside.write_text("original", encoding="utf-8")
    try:
        (tmp_path / "candidate.py").symlink_to(outside)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks are unavailable")
    result = await scoped_write("candidate.py", "changed")
    assert result["code"] == "symlink"
    assert outside.read_text(encoding="utf-8") == "original"


async def test_scoped_writer_cannot_author_under_the_user_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".agenthicc" / "workflows" / "user-workflow"
    root.mkdir(parents=True)
    result = await _writer(root)("candidate.py", "value = 1")
    assert result["code"] == "outside_workspace"
    assert not (root / "candidate.py").exists()


async def test_pending_workflow_writer_uses_its_runner_owned_scope(tmp_path: Path) -> None:
    root = tmp_path / ".agenthicc" / "workflows" / "new-workflow"
    root.mkdir(parents=True)
    policy = WorkspaceAccessPolicy(WorkspaceScope.create(tmp_path))
    token = set_current_workspace_access(policy)
    try:
        direct = await policy.authorize_tool("write_file", {"path": str(root / "candidate.py")})
        authored = await _writer(root)("candidate.py", "value = 1")
    finally:
        reset_current_workspace_access(token)
    assert direct.code == "approval_unavailable"
    assert authored["ok"] is True


async def test_concurrent_scoped_writes_share_the_file_limit(
    tmp_path: Path, scoped_write: _Writer
) -> None:
    first, second = await asyncio.gather(
        scoped_write("first.py", "one"), scoped_write("second.py", "two")
    )
    assert sum(result["ok"] is True for result in (first, second)) == 1
    assert sum(result.get("code") == "file_limit" for result in (first, second)) == 1
    assert await asyncio.to_thread(lambda: len(list(tmp_path.glob("*.py")))) == 1


_Tools = dict[str, Callable[..., Awaitable[dict[str, object]]]]


def _editor(
    path: Path,
    *,
    max_file_bytes: int = 64,
    max_files: int = 4,
    protected: frozenset[str] = frozenset({"runner.py"}),
    verify_owner: Callable[[], object] | None = None,
) -> _Tools:
    tools = make_scoped_editor_tools(
        path,
        suffixes=frozenset({".py"}),
        max_file_bytes=max_file_bytes,
        max_files=max_files,
        protected=protected,
        verify_owner=verify_owner,
    )
    return cast(_Tools, {tool_name(candidate): candidate for candidate in tools})


def test_each_scoped_factory_returns_its_tools_by_name(tmp_path: Path) -> None:
    bounds = {"suffixes": frozenset({".py"}), "max_file_bytes": 8}
    reader = make_scoped_reader_tools(tmp_path, **bounds)
    writer = make_scoped_writer_tools(tmp_path, max_files=1, **bounds)
    editor = make_scoped_editor_tools(tmp_path, max_files=1, **bounds)

    assert [tool_name(item) for item in reader] == ["read_file"]
    # The writer set is unchanged: create_tools and create_skills still get these four.
    assert [tool_name(item) for item in writer] == [
        "make_directory",
        "read_file",
        "write_file",
        "append_file",
    ]
    assert [tool_name(item) for item in editor] == [
        "make_directory",
        "read_file",
        "write_file",
        "append_file",
        "list_files",
        "replace_in_file",
        "delete_file",
    ]


async def test_scoped_replace_edits_one_exact_occurrence(tmp_path: Path) -> None:
    tools = _editor(tmp_path)
    target = tmp_path / "module.py"
    assert (await tools["write_file"]("module.py", "a = 1\nb = 1\n"))["ok"] is True

    assert await tools["replace_in_file"]("module.py", "a = 1", "a = 2") == {
        "ok": True,
        "replacements": 1,
        "bytes": 12,
    }
    assert target.read_text(encoding="utf-8") == "a = 2\nb = 1\n"

    for old, new, code in [
        ("missing", "x", "text_not_found"),
        (" = ", " == ", "ambiguous_text"),
        ("", "x", "invalid_edit"),
        ("a = 2", "a = 2", "invalid_edit"),
        ("a = 2", "a = " + "9" * 64, "file_too_large"),
    ]:
        result = await tools["replace_in_file"]("module.py", old, new)
        assert result["ok"] is False and result["code"] == code, (old, result)
        assert target.read_text(encoding="utf-8") == "a = 2\nb = 1\n"

    every = await tools["replace_in_file"]("module.py", " = ", "=", True)
    assert every == {"ok": True, "replacements": 2, "bytes": 8}
    assert target.read_text(encoding="utf-8") == "a=2\nb=1\n"
    assert not list(tmp_path.glob(".module.py.*"))  # no temporary file is left behind


async def test_scoped_delete_removes_one_file_and_keeps_the_protected_one(
    tmp_path: Path,
) -> None:
    tools = _editor(tmp_path)
    await tools["write_file"]("runner.py", "entry = 1")
    await tools["make_directory"]("phases")
    await tools["write_file"]("phases/plan.py", "plan = 1")

    assert await tools["delete_file"]("phases/plan.py") == {"ok": True, "path": "phases/plan.py"}
    assert not (tmp_path / "phases" / "plan.py").exists()
    for path, code in [
        ("phases/plan.py", "missing_file"),
        ("runner.py", "protected_file"),
        ("phases", "invalid_suffix"),
    ]:
        result = await tools["delete_file"](path)
        assert result["ok"] is False and result["code"] == code, (path, result)
    assert (tmp_path / "runner.py").read_text(encoding="utf-8") == "entry = 1"
    # A deleted file frees its place under the file limit.
    for name in ("one.py", "two.py", "three.py"):
        assert (await tools["write_file"](name, "v = 1"))["ok"] is True
    assert (await tools["write_file"]("four.py", "v = 1"))["code"] == "file_limit"
    assert (await tools["delete_file"]("three.py"))["ok"] is True
    assert (await tools["write_file"]("four.py", "v = 1"))["ok"] is True


async def test_scoped_listing_reports_authored_files_only(tmp_path: Path) -> None:
    tools = _editor(tmp_path, max_files=2)
    assert await tools["list_files"]() == {"ok": True, "files": [], "count": 0, "truncated": False}
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "b.py").write_text("bb", encoding="utf-8")
    (tmp_path / "a.py").write_text("a", encoding="utf-8")
    # Runner metadata and interpreter bytecode are not authored files.
    (tmp_path / ".agenthicc-pending.json").write_text("{}", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "a.cpython-313.pyc").write_bytes(b"\x00")
    (tmp_path / "stale.pyc").write_bytes(b"\x00")

    listing = await tools["list_files"]()
    assert listing == {
        "ok": True,
        "files": [{"path": "a.py", "bytes": 1}, {"path": "pkg/b.py", "bytes": 2}],
        "count": 2,
        "truncated": False,
    }
    (tmp_path / "pkg" / "c.py").write_text("ccc", encoding="utf-8")
    bounded = await tools["list_files"]()
    assert bounded["count"] == 2 and bounded["truncated"] is True


async def test_scoped_revision_tools_refuse_paths_outside_the_root(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("keep = 1", encoding="utf-8")
    tools = _editor(root)
    for path, code in [
        ("../outside.py", "path_traversal"),
        (str(outside), "absolute_path"),
        ("manifest.json", "runner_metadata"),
        ("notes.md", "invalid_suffix"),
    ]:
        for result in (
            await tools["replace_in_file"](path, "keep = 1", "keep = 2"),
            await tools["delete_file"](path),
        ):
            assert result["ok"] is False and result["code"] == code, (path, result)
    assert outside.read_text(encoding="utf-8") == "keep = 1"


async def test_scoped_revision_tools_reject_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    outside = tmp_path / "original.py"
    outside.write_text("keep = 1", encoding="utf-8")
    try:
        (root / "link.py").symlink_to(outside)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks are unavailable")
    tools = _editor(root)

    assert (await tools["replace_in_file"]("link.py", "keep = 1", "keep = 2"))["code"] == "symlink"
    assert (await tools["delete_file"]("link.py"))["code"] == "symlink"
    assert (await tools["list_files"]())["code"] == "symlink"
    assert outside.read_text(encoding="utf-8") == "keep = 1"
    assert (root / "link.py").is_symlink()


async def test_scoped_revision_tools_run_the_writers_ownership_check(tmp_path: Path) -> None:
    owned = True

    def verify_owner() -> None:
        if not owned:
            raise ValueError("another run owns this root")

    tools = _editor(tmp_path, verify_owner=verify_owner)
    assert (await tools["write_file"]("module.py", "a = 1"))["ok"] is True
    owned = False

    for result in (
        await tools["write_file"]("module.py", "a = 2"),
        await tools["replace_in_file"]("module.py", "a = 1", "a = 2"),
        await tools["delete_file"]("module.py"),
        await tools["list_files"](),
    ):
        assert result["ok"] is False
        assert "another run owns this root" in str(result["error"])
    assert (tmp_path / "module.py").read_text(encoding="utf-8") == "a = 1"


async def test_scoped_revision_tools_use_the_runner_owned_scope(tmp_path: Path) -> None:
    root = tmp_path / ".agenthicc" / "workflows" / "new-workflow"
    root.mkdir(parents=True)
    policy = WorkspaceAccessPolicy(WorkspaceScope.create(tmp_path))
    token = set_current_workspace_access(policy)
    try:
        # The session policy protects extension code from the built-in tools...
        direct = await policy.authorize_tool("delete_file", {"path": str(root / "module.py")})
        # ...and the scoped tools reach the same files through the runner's root.
        tools = _editor(root)
        written = await tools["write_file"]("module.py", "a = 1")
        replaced = await tools["replace_in_file"]("module.py", "a = 1", "a = 2")
        listed = await tools["list_files"]()
        deleted = await tools["delete_file"]("module.py")
    finally:
        reset_current_workspace_access(token)
    assert direct.code == "approval_unavailable"
    assert written["ok"] is True and replaced["ok"] is True and deleted["ok"] is True
    assert listed["files"] == [{"path": "module.py", "bytes": 5}]


def test_the_workspace_policy_knows_the_revision_tools_path_arguments(tmp_path: Path) -> None:
    policy = WorkspaceAccessPolicy(WorkspaceScope.create(tmp_path))
    assert policy.requests_for_tool("replace_in_file", {"path": "a.py"}) == (("a.py", "write"),)
    assert policy.requests_for_tool("delete_file", {"path": "a.py"}) == (("a.py", "delete"),)
    assert policy.requests_for_tool("list_files", {"path": "pkg"}) == (("pkg", "list"),)
    assert policy.requests_for_tool("list_files", {}) == ()


def test_authoring_checkpoint_requires_persisted_budget() -> None:
    from agenthicc.workflows.checkpoint import (
        CheckpointValidationError,
        context_from_payload,
        context_to_payload,
    )
    from agenthicc.workflows.create_workflow.state import CreateWorkflowContext

    original = CreateWorkflowContext("Author a workflow", "run", repair_budget=RepairBudget(3, 2))
    payload = context_to_payload(original)
    restored = context_from_payload(payload)
    assert isinstance(restored, CreateWorkflowContext)
    assert restored.repair_budget == original.repair_budget

    fields = payload["fields"]
    assert isinstance(fields, dict)
    del fields["repair_budget"]
    with pytest.raises(CheckpointValidationError, match="missing its repair budget"):
        context_from_payload(payload)
