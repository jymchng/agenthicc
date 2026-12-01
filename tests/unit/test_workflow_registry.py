"""Unit tests for workflow/registry.py and workflow/loader.py (PRD-87, PRD-116)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from agenthicc.plugins.trust import ExtensionTrust, override_extension_trust
from agenthicc.workflows.loader import load_python_workflows
from agenthicc.workflows.plugin import PhaseSpec, WorkflowPlugin
from agenthicc.workflows.registry import WorkflowRegistry, build_workflow_registry

pytestmark = pytest.mark.unit


# ── helpers ───────────────────────────────────────────────────────────────────


def _make_plugin(
    name: str,
    description: str = "",
    mode_bindings: tuple[str, ...] = (),
    phases: tuple[PhaseSpec, ...] = (),
    **_kwargs,
) -> type[WorkflowPlugin]:
    _phases = list(phases)
    _mode_bindings = list(mode_bindings)
    _description = description

    class _Plugin(WorkflowPlugin):
        pass

    _Plugin.name = name
    _Plugin.description = _description
    _Plugin.mode_bindings = _mode_bindings
    _Plugin.phases = _phases
    return _Plugin


def _write_py(tmp_path: Path, content: str, filename: str = "test_wf.py") -> Path:
    path = tmp_path / filename
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


# ── TestWorkflowRegistry ──────────────────────────────────────────────────────


class TestWorkflowRegistry:
    def test_register_and_get(self):
        registry = WorkflowRegistry()
        plugin_cls = _make_plugin("my_workflow")
        registry.register(plugin_cls)
        assert registry.get("my_workflow") is plugin_cls

    def test_get_missing_returns_none(self):
        assert WorkflowRegistry().get("does_not_exist") is None

    def test_all_returns_all(self):
        registry = WorkflowRegistry()
        for i in range(3):
            registry.register(_make_plugin(f"wf_{i}"))
        assert len(registry.all()) == 3

    def test_later_registration_wins(self):
        registry = WorkflowRegistry()
        registry.register(_make_plugin("my_wf", description="first"))
        registry.register(_make_plugin("my_wf", description="second"))
        result = registry.get("my_wf")
        assert result is not None
        assert result.description == "second"

    def test_names(self):
        registry = WorkflowRegistry()
        for n in ("alpha", "beta", "gamma"):
            registry.register(_make_plugin(n))
        assert set(registry.names()) == {"alpha", "beta", "gamma"}

    def test_mode_default_map(self):
        registry = WorkflowRegistry()
        registry.register(_make_plugin("wf_a", mode_bindings=("Plan",)))
        registry.register(_make_plugin("wf_b", mode_bindings=("Plan", "Review")))
        m = registry.mode_default_map()
        # first-registered wins for Plan
        assert m["Plan"] == "wf_a"

    def test_mode_available_map(self):
        registry = WorkflowRegistry()
        registry.register(_make_plugin("wf_a", mode_bindings=("Plan",)))
        registry.register(_make_plugin("wf_b", mode_bindings=("Plan", "Review")))
        m = registry.mode_available_map()
        assert set(m["Plan"]) == {"wf_a", "wf_b"}
        assert m["Plan"] == ["wf_a", "wf_b"]


# ── TestBuildWorkflowRegistry ─────────────────────────────────────────────────


class TestBuildWorkflowRegistry:
    def test_code_plan_mode_bindings(self):
        plugin_cls = build_workflow_registry().get("code_plan")
        assert plugin_cls is not None
        assert "Plan" in plugin_cls.mode_bindings

    def test_builtin_registry_is_lazy_until_a_workflow_is_selected(self, monkeypatch):
        from agenthicc.workflows.loader import load_builtin_workflow

        calls = []
        original = load_builtin_workflow

        def load(descriptor):
            calls.append(descriptor.name)
            return original(descriptor)

        monkeypatch.setattr(
            "agenthicc.workflows.registry.load_builtin_workflow", load, raising=False
        )
        # The registry module resolves this import inside build_workflow_registry,
        # so patch the loader module as well for the actual lazy callback.
        monkeypatch.setattr("agenthicc.workflows.loader.load_builtin_workflow", load)
        registry = build_workflow_registry(
            project_dir=Path("/nonexistent"), user_dir=Path("/nonexistent")
        )

        assert registry.names() == [
            "code_plan",
            "parallel_code_plan",
            "copy_website",
            "create_workflow",
            "goal_flow",
            "create_skills",
            "create_tools",
            "make_book",
            "mobile_friendly",
            "reconstruct_site",
            "site_imitate",
            "ui_ux_pro_max",
        ]
        assert calls == []
        assert registry.mode_default_map() == {"Plan": "code_plan"}
        assert calls == []
        assert registry.get("code_plan") is not None
        assert calls == ["code_plan"]

    def test_make_book_is_registered_and_loadable(self):
        plugin_cls = build_workflow_registry().get("make_book")

        assert plugin_cls is not None
        assert plugin_cls.name == "make_book"
        assert plugin_cls.__name__ == "MakeBookWorkflow"

    def test_ui_ux_pro_max_is_registered_and_loadable(self):
        plugin_cls = build_workflow_registry().get("ui_ux_pro_max")

        assert plugin_cls is not None
        assert plugin_cls.name == "ui_ux_pro_max"
        assert plugin_cls.__name__ == "UiUxProMax"
        assert plugin_cls.mode_bindings == []
        assert plugin_cls.phase_names() == [
            "product_discovery",
            "design_intelligence",
            "targeted_design_research",
            "design_system_synthesis",
            "design_system_review",
            "stack_adaptation",
            "experience_architecture",
            "design_implementation",
            "visual_ux_audit",
            "design_remediation",
            "design_acceptance",
            "delivery",
        ]

    def test_code_plan_has_four_phases(self):
        # Single-agent workflow: plan / execute / review / summarize.
        # explore phase removed — exploration happens during plan phase.
        plugin_cls = build_workflow_registry().get("code_plan")
        assert plugin_cls is not None
        assert len(plugin_cls.phases) == 4
        assert set(plugin_cls.phase_names()) == {"plan", "execute", "review", "summarize"}

    def test_code_plan_all_phases_use_auto_agent(self):
        plugin_cls = build_workflow_registry().get("code_plan")
        assert plugin_cls is not None
        assert all(p.agent_type == "auto" for p in plugin_cls.phases)

    def test_code_plan_phases_have_system_prompt_override(self):
        plugin_cls = build_workflow_registry().get("code_plan")
        assert plugin_cls is not None
        assert all(p.system_prompt_override for p in plugin_cls.phases)

    def test_mode_default_map_has_plan(self):
        m = build_workflow_registry().mode_default_map()
        assert "Plan" in m
        assert m["Plan"] == "code_plan"

    def test_user_dir_missing_does_not_fail(self, tmp_path):
        registry = build_workflow_registry(user_dir=tmp_path / "nonexistent")
        assert isinstance(registry, WorkflowRegistry)

    def test_project_dir_missing_does_not_fail(self, tmp_path):
        registry = build_workflow_registry(project_dir=tmp_path / "no_project")
        assert isinstance(registry, WorkflowRegistry)


# ── TestPythonLoader ──────────────────────────────────────────────────────────


class TestPythonLoader:
    def test_load_python_plugin(self, tmp_path):
        content = """
            from agenthicc.workflows.plugin import WorkflowPlugin, PhaseSpec, PhaseRole

            class MyWorkflow(WorkflowPlugin):
                name = "my_plugin_workflow"
                description = "A test plugin workflow."
                phases = [
                    PhaseSpec(name="plan", agent_type=PhaseRole.PLANNER),
                    PhaseSpec(name="execute", agent_type=PhaseRole.EXECUTOR),
                ]
        """
        path = _write_py(tmp_path, content)
        results = load_python_workflows(path, "user")
        assert len(results) == 1
        plugin_cls = results[0]
        assert plugin_cls.name == "my_plugin_workflow"
        assert len(plugin_cls.phases) == 2

    def test_load_python_source_stored(self, tmp_path):
        content = """
            from agenthicc.workflows.plugin import WorkflowPlugin, PhaseSpec

            class P(WorkflowPlugin):
                name = "sourced"
                phases = [PhaseSpec(name="p")]
        """
        registry = WorkflowRegistry()
        for plugin_cls in load_python_workflows(_write_py(tmp_path, content), "project"):
            registry.register(plugin_cls, source="project")
        entry = registry.get_entry("sourced")
        assert entry is not None
        assert entry.source == "project"

    def test_load_python_multiple_plugins(self, tmp_path):
        content = """
            from agenthicc.workflows.plugin import WorkflowPlugin, PhaseSpec

            class Alpha(WorkflowPlugin):
                name = "alpha_wf"
                phases = [PhaseSpec(name="p")]

            class Beta(WorkflowPlugin):
                name = "beta_wf"
                phases = [PhaseSpec(name="q")]
        """
        results = load_python_workflows(_write_py(tmp_path, content), "user")
        assert len(results) == 2
        assert {cls.name for cls in results} == {"alpha_wf", "beta_wf"}

    def test_load_python_base_class_not_included(self, tmp_path):
        content = """
            from agenthicc.workflows.plugin import WorkflowPlugin, PhaseSpec

            class Real(WorkflowPlugin):
                name = "real"
                phases = [PhaseSpec(name="p")]
        """
        results = load_python_workflows(_write_py(tmp_path, content), "user")
        assert len(results) == 1
        assert results[0].name == "real"

    def test_load_python_invalid_returns_empty(self, tmp_path):
        path = _write_py(tmp_path, "def broken syntax {{ {{ }}")
        assert load_python_workflows(path, "user") == []

    def test_load_python_no_subclasses_returns_empty(self, tmp_path):
        content = """
            class SomethingElse:
                pass
        """
        assert load_python_workflows(_write_py(tmp_path, content), "user") == []

    def test_load_python_unnamed_skipped(self, tmp_path):
        content = """
            from agenthicc.workflows.plugin import WorkflowPlugin, PhaseSpec

            class Unnamed(WorkflowPlugin):
                name = ""
                phases = [PhaseSpec(name="p")]
        """
        assert load_python_workflows(_write_py(tmp_path, content), "user") == []

    def test_load_python_mode_bindings_preserved(self, tmp_path):
        content = """
            from agenthicc.workflows.plugin import WorkflowPlugin, PhaseSpec

            class Bound(WorkflowPlugin):
                name = "bound"
                mode_bindings = ["Plan", "Review"]
                phases = [PhaseSpec(name="p")]
        """
        results = load_python_workflows(_write_py(tmp_path, content), "user")
        assert "Plan" in results[0].mode_bindings
        assert "Review" in results[0].mode_bindings

    def test_load_python_nonexistent_file_returns_empty(self, tmp_path):
        assert load_python_workflows(tmp_path / "missing.py", "user") == []

    def test_load_directory_workflow_with_relative_tool_module(self, tmp_path):
        package = tmp_path / "package_workflow"
        package.mkdir()
        (package / "tools.py").write_text('DESCRIPTION = "loaded from tools"\n')
        (package / "runner.py").write_text(
            "from .tools import DESCRIPTION\n"
            "from agenthicc.workflows.plugin import PhaseSpec, WorkflowPlugin\n"
            "\n"
            "class PackageWorkflow(WorkflowPlugin):\n"
            '    name = "package_workflow"\n'
            "    description = DESCRIPTION\n"
            '    phases = [PhaseSpec(name="run")]\n'
        )

        results = load_python_workflows(package, "project")

        assert [plugin.name for plugin in results] == ["package_workflow"]
        assert results[0].description == "loaded from tools"
        assert results[0].__module__.endswith(".runner")

    def test_directory_without_runner_is_not_a_workflow(self, tmp_path):
        package = tmp_path / "incomplete"
        package.mkdir()
        (package / "tools.py").write_text("VALUE = 1\n")

        assert load_python_workflows(package, "project") == []

    def test_project_directory_workflow_is_discovered_and_overrides_user_file(self, tmp_path):
        user = tmp_path / "user"
        project = tmp_path / "project"
        user.mkdir()
        project.mkdir()
        user_workflows = user / "workflows"
        user_workflows.mkdir()
        _write_py(
            user_workflows,
            """
            from agenthicc.workflows.plugin import WorkflowPlugin, PhaseSpec
            class User(WorkflowPlugin):
                name = "same_name"
                description = "user"
                phases = [PhaseSpec(name="user")]
            """,
            "same_name.py",
        )
        project_workflows = project / "workflows"
        project_workflows.mkdir()
        package = project_workflows / "same_name"
        package.mkdir()
        (package / "runner.py").write_text(
            "from agenthicc.workflows.plugin import WorkflowPlugin, PhaseSpec\n"
            "class Project(WorkflowPlugin):\n"
            '    name = "same_name"\n'
            '    description = "project"\n'
            '    phases = [PhaseSpec(name="project")]\n'
        )

        registry = build_workflow_registry(project_dir=project, user_dir=user)

        entry = registry.get_entry("same_name")
        assert entry is not None
        assert entry.source == "project"
        assert entry.path == str(package)
        assert entry.plugin_cls.description == "project"


def test_pending_package_is_skipped_before_import_even_when_trusted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / ".agenthicc"
    package = project / "workflows" / "pending_flow"
    package.mkdir(parents=True)
    imported = tmp_path / "imported.txt"
    monkeypatch.setenv("AGENTHICC_PENDING_IMPORT_MARKER", str(imported))
    runner = package / "runner.py"
    runner.write_text(
        "import os\n"
        "from pathlib import Path\n"
        "Path(os.environ['AGENTHICC_PENDING_IMPORT_MARKER']).write_text('loaded')\n"
        "from agenthicc.workflows.plugin import PhaseSpec, WorkflowPlugin\n"
        "class Pending(WorkflowPlugin):\n"
        "    name = 'pending_flow'\n"
        "    phases = [PhaseSpec(name='run')]\n",
        encoding="utf-8",
    )
    trust = ExtensionTrust(store_path=tmp_path / "home" / ".agenthicc" / "trust.json")
    trust.trust(runner, kind="workflow")
    marker = package / ".agenthicc-pending.json"

    with override_extension_trust(trust):
        marker.write_text("not valid transaction JSON", encoding="utf-8")
        assert load_python_workflows(package, "project") == []
        registry = build_workflow_registry(project_dir=project, user_dir=tmp_path / "home")
        assert registry.get_entry("pending_flow") is None
        assert not imported.exists()

        marker.unlink()
        target = tmp_path / "outside-marker.json"
        target.write_text("{}", encoding="utf-8")
        try:
            marker.symlink_to(target)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are unavailable on this platform")
        assert load_python_workflows(package, "project") == []
        registry = build_workflow_registry(project_dir=project, user_dir=tmp_path / "home")
        assert registry.get_entry("pending_flow") is None
        assert not imported.exists()

        marker.unlink()
        registry = build_workflow_registry(project_dir=project, user_dir=tmp_path / "home")
        entry = registry.get_entry("pending_flow")
        assert entry is not None
        assert entry.path == str(package)
        assert imported.read_text(encoding="utf-8") == "loaded"
