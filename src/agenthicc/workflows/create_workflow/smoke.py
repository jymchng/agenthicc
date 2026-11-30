"""Bounded fake-provider smoke checks in the authored-code sandbox."""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Coroutine, Literal, Protocol, cast


class _SmokeRunner(Protocol):
    """Minimal runner surface exercised without importing generated types."""

    run_phase: Callable[..., Coroutine[Any, Any, object]]

    async def run(self, intent: str) -> object: ...


class _SmokePlugin(Protocol):
    """Minimal generated-plugin surface required by the smoke harness."""

    def build_runner(self, config: object, approval_svc: object | None) -> _SmokeRunner: ...

    def checkpoint_context_to_payload(self, context: object) -> dict[str, object]: ...

    def checkpoint_context_from_payload(
        self, payload: dict[str, object], memory: object | None = None
    ) -> object: ...


__all__ = ["SmokeCheck", "SmokeReport", "run_generated_workflow_smoke"]


class _RunnerConstructionError(Exception):
    """The generated plugin's ``build_runner`` could not build a runner: unloadable."""


@dataclasses.dataclass(frozen=True, slots=True)
class _CustomRunOutcome:
    """What the fake-provider run of a custom runner showed.

    :param detail: What the fake provider exercised, when the run completed.
    :param behaviour_warning: The way the runner broke the phase contract
        (advice), or an empty string.
    :param codec_error: Why the checkpoint codec pair did not round-trip the
        context the run produced (unloadable), or an empty string.
    :param codec_checked: True only when a context was produced and round-tripped.
    """

    detail: str = ""
    behaviour_warning: str = ""
    codec_error: str = ""
    codec_checked: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class SmokeCheck:
    """One deterministic smoke assertion."""

    category: str
    status: str
    detail: str

    def to_dict(self) -> dict[str, object]:
        return {"category": self.category, "status": self.status, "detail": self.detail}


@dataclasses.dataclass(frozen=True, slots=True)
class SmokeReport:
    """Structured result of the generated-workflow smoke contract."""

    path: str
    ok: bool
    checks: tuple[SmokeCheck, ...] = ()
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    validation: Literal["passed", "static_only"] = "passed"

    @property
    def skipped(self) -> tuple[SmokeCheck, ...]:
        return tuple(check for check in self.checks if check.status == "skipped")

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "ok": self.ok,
            "checks": [check.to_dict() for check in self.checks],
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "validation": self.validation,
            "skipped": [check.to_dict() for check in self.skipped],
        }

    def render(self) -> str:
        lines = ["[GENERATED WORKFLOW SMOKE REPORT]", f"path: {self.path}"]
        lines.append(f"result: {'PASS' if self.ok else 'FAIL'}")
        for check in self.checks:
            lines.append(f"- {check.category}: {check.status} — {check.detail}")
        lines.extend(f"error: {error}" for error in self.errors)
        lines.extend(f"warning: {warning}" for warning in self.warnings)
        return "\n".join(lines)


def _source_paths(path: Path) -> tuple[Path, ...]:
    if path.is_file():
        return (path,)
    if path.is_dir():
        return tuple(
            sorted(
                item
                for item in path.rglob("*.py")
                if item.is_file() and "__pycache__" not in item.parts
            )
        )
    return ()


def _has_call(source: str, attribute: str) -> bool:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == attribute
        for node in ast.walk(tree)
    )


def _has_name(source: str, name: str) -> bool:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    return any(isinstance(node, ast.Name) and node.id == name for node in ast.walk(tree))


def _fake_config() -> SimpleNamespace:
    """Build the smallest session-shaped config a generated runner needs."""

    class _Handle:
        """In-memory handle that proves generated boundary calls are durable-shaped."""

        def __init__(self) -> None:
            self.run_id = "smoke-run"
            self.calls: list[tuple[str, object]] = []
            self.checkpoint_supported = True
            self.phase_index = 0

        def attach_context(self, context: object) -> None:
            self.calls.append(("attach", context))

        def update_phase(
            self,
            phase: str | None,
            index: int,
            iteration: int,
            *,
            persist: bool = True,
        ) -> None:
            self.calls.append(("update", (phase, index, iteration, persist)))
            self.phase_index = index

        def save_checkpoint(self, *, reason: str = "") -> SimpleNamespace:
            self.calls.append(("checkpoint", reason))
            return SimpleNamespace(revision=len(self.calls))

        def mark_terminal(self, _status: str, *, error: str = "") -> None:
            self.calls.append(("terminal", error))

        def is_pause_requested(self) -> bool:
            return False

    class _Execution:
        def effective_model(self) -> str:
            return "smoke-model"

        def effective_usable_budget(self) -> int:
            return 16_000

    handle = _Handle()
    return SimpleNamespace(
        agent_runner=SimpleNamespace(
            _transport=SimpleNamespace(_config=SimpleNamespace(model="smoke-model"))
        ),
        cfg=SimpleNamespace(execution=_Execution()),
        workflow_handle=handle,
        session_memory=object(),
        conversation_id="smoke-conversation",
        params=None,
    )


def _tool_arguments(tool: object) -> dict[str, object]:
    """Build the canonical summary-only arguments for one transition tool."""
    try:
        signature = inspect.signature(cast(Callable[..., object], tool))
    except (TypeError, ValueError) as exc:
        raise ValueError("transition tool has no inspectable provider signature") from exc
    parameters = tuple(signature.parameters.values())
    if (
        len(parameters) != 1
        or parameters[0].name != "summary"
        or (parameters[0].annotation is not str and parameters[0].annotation != "str")
        or parameters[0].default is not inspect.Parameter.empty
        or parameters[0].kind
        not in {inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY}
    ):
        raise ValueError("transition tool must expose exactly one required summary: str argument")
    return {"summary": "smoke fixture summary"}


async def _drive_custom_runner(runner: _SmokeRunner, config: SimpleNamespace) -> tuple[object, str]:
    """Run a custom runner against fake turns; return its context and what was shown.

    Raises ``ValueError`` (or the runner's own exception) when the runner breaks
    the phase contract; the caller records that as advice.
    """
    from agenthicc.tools.capabilities import ToolCapability, get_tool_capabilities
    from agenthicc.tools.base import tool_name

    calls: dict[str, int] = {}
    prompted_phases: list[str] = []
    prompted_phase_indices: list[int] = []
    transition_results: list[dict[str, object]] = []

    async def fake_run_phase(**kwargs: object) -> None:
        prompt = str(kwargs.get("system_prompt", "")).lower()
        phase = next(
            (
                name
                for name in ("plan", "design", "verify", "generate", "review", "report")
                if f"you are in the {name} phase" in prompt
            ),
            next(
                (
                    name
                    for name in ("plan", "design", "verify", "generate", "review", "report")
                    if name in prompt
                ),
                "phase",
            ),
        )
        prompted_phases.append(phase)
        prompted_phase_indices.append(config.workflow_handle.phase_index)
        calls[phase] = calls.get(phase, 0) + 1
        # The first fake response is prose-only. The phase must remain in its
        # inner loop; only the second response calls a control tool.
        if calls[phase] == 1:
            return
        tools = kwargs.get("tools")
        if not isinstance(tools, list):
            return
        control = next(
            (
                candidate
                for candidate in tools
                if ToolCapability.CONTROL in get_tool_capabilities(candidate)
                and tool_name(candidate) != "ask_user"
            ),
            None,
        )
        if control is None:
            return
        result = control(**_tool_arguments(control))
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise ValueError("transition did not return a successful structured acknowledgment")
        outcome = result.get("outcome")
        summary_chars = result.get("summary_chars")
        if (
            not isinstance(outcome, str)
            or not outcome
            or not isinstance(summary_chars, int)
            or isinstance(summary_chars, bool)
            or not 0 < summary_chars <= 4_000
        ):
            raise ValueError(
                "transition acknowledgment omitted its fixed outcome or bounded summary"
            )
        transition_results.append(dict(result))
        config.workflow_handle.calls.append(("transition", dict(result)))

    runner.run_phase = fake_run_phase
    context = await runner.run("bounded smoke intent")
    if (
        len(prompted_phase_indices) < 2
        or prompted_phase_indices[0] != prompted_phase_indices[1]
        or prompted_phases[0] != prompted_phases[1]
    ):
        raise ValueError("prose-only turn advanced state without a successful transition call")
    if not transition_results:
        raise ValueError("fake phase driver observed no summary-only transition acknowledgment")
    handle = config.workflow_handle
    boundary_reasons = [
        str(value)
        for name, value in handle.calls
        if name == "checkpoint" and str(value).startswith("phase_boundary:")
    ]
    if not boundary_reasons:
        raise ValueError(
            "fake handle observed no completed-phase boundary checkpoint; "
            "phase-entry persistence alone is insufficient"
        )
    transition_index = next(
        index for index, (name, _value) in enumerate(handle.calls) if name == "transition"
    )
    checkpoint_index = next(
        index
        for index, (name, value) in enumerate(handle.calls)
        if name == "checkpoint" and str(value).startswith("phase_boundary:")
    )
    if transition_index >= checkpoint_index:
        raise ValueError("phase boundary was checkpointed before the transition was recorded")
    if getattr(getattr(context, "state", None), "is_terminal", False) is not True:
        raise ValueError("fake phase driver did not reach a terminal state")
    return (
        context,
        "fake provider exercised prose-only turns and summary-only record transitions",
    )


def _codec_round_trip(plugin: _SmokePlugin, context: object, memory: object) -> str:
    """Encode then decode *context* with the plugin's codec; return why it failed, or ``""``.

    The pair works when the payload is a JSON-safe mapping with no session
    memory in it, decoding reattaches the supplied memory and keeps the run
    identity, and encoding the decoded context gives the same payload again.
    """
    try:
        payload = plugin.checkpoint_context_to_payload(context)
        if not isinstance(payload, dict):
            return "checkpoint_context_to_payload() did not return a dict"
        if "shared_memory" in payload:
            return "checkpoint payload contains runtime session memory"
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        restored = plugin.checkpoint_context_from_payload(payload, memory=memory)
        if getattr(restored, "shared_memory", None) is not memory:
            return "checkpoint restore did not reattach supplied session memory"
        if getattr(restored, "run_id", None) != getattr(context, "run_id", None):
            return "checkpoint restore changed run identity"
        again = json.dumps(
            plugin.checkpoint_context_to_payload(restored), ensure_ascii=False, sort_keys=True
        )
    except Exception as exc:  # noqa: BLE001 — generated codec code, any failure
        return f"the codec raised {type(exc).__name__}: {exc}"
    if again != encoded:
        return "decoding then re-encoding the checkpoint payload did not give an equal context"
    return ""


async def _exercise_custom_runner(plugin: _SmokePlugin) -> _CustomRunOutcome:
    """Build and drive a custom runner, then round-trip the context it produced.

    Building the runner can fail (unloadable, raised as
    :class:`_RunnerConstructionError`); the phase behaviour is advice; the
    codec round trip is unloadable. When the run produced no context the codec
    cannot be exercised and ``codec_checked`` stays False.
    """
    config = _fake_config()
    try:
        runner = plugin.build_runner(config, None)
    except Exception as exc:  # noqa: BLE001 — generated code, any failure
        raise _RunnerConstructionError(
            f"build_runner() raised {type(exc).__name__}: {exc}"
        ) from exc
    try:
        context, detail = await _drive_custom_runner(runner, config)
    except Exception as exc:  # noqa: BLE001 — generated code is the smoke subject
        return _CustomRunOutcome(behaviour_warning=f"{type(exc).__name__}: {exc}")
    return _CustomRunOutcome(
        detail=detail,
        codec_error=_codec_round_trip(plugin, context, config.session_memory),
        codec_checked=True,
    )


async def _exercise_error_propagation(plugin: _SmokePlugin) -> bool:
    """Verify an injected phase error is not converted into success."""
    config = _fake_config()
    runner = plugin.build_runner(config, None)

    async def fail_run_phase(**_kwargs: object) -> None:
        raise RuntimeError("smoke injected provider failure")

    runner.run_phase = fail_run_phase
    try:
        result = await runner.run("bounded smoke error")
    except RuntimeError:
        return True
    return getattr(getattr(result, "state", None), "name", "") == "FAILED"


def _run_generated_workflow_smoke(
    path: str | Path,
    *,
    expected_name: str = "",
    root: Path | None = None,
) -> SmokeReport:
    """Run a bounded executable-shape smoke check with a fake-provider harness."""
    from agenthicc.workflows.create_workflow.validation import (
        _import_plugins,
        _run_workflow_validation,
    )

    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = (root or Path.cwd()) / candidate
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        return SmokeReport(str(candidate), False, errors=(f"could not resolve path: {exc}",))
    workspace = (root or Path.cwd()).resolve()
    if not resolved.is_relative_to(workspace):
        return SmokeReport(
            str(resolved),
            False,
            errors=(f"workflow path is outside the workspace root {workspace}",),
        )
    if candidate.is_symlink():
        return SmokeReport(
            str(candidate),
            False,
            errors=("workflow smoke refuses a symlinked workflow path",),
        )
    if resolved.is_dir():
        for item in resolved.rglob("*"):
            if item.is_symlink():
                return SmokeReport(
                    str(resolved),
                    False,
                    errors=(f"workflow smoke refuses symlinked entry {item}",),
                )
    source_paths = _source_paths(resolved)
    if not source_paths:
        return SmokeReport(str(resolved), False, errors=("workflow has no Python source files",))
    sources: list[str] = []
    checks: list[SmokeCheck] = []
    for source_path in source_paths:
        try:
            source = source_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return SmokeReport(str(resolved), False, errors=(f"{source_path}: {exc}",))
        sources.append(source)

    combined = "\n".join(sources)
    validation = _run_workflow_validation(
        str(resolved),
        expected_name=expected_name,
        base=workspace,
    )
    checks.append(
        SmokeCheck(
            "loader_boundary",
            "pass" if validation.plugin_names else "fail",
            "normal workflow loader discovered the declared plugin"
            if validation.plugin_names
            else "normal workflow loader discovered no plugin",
        )
    )
    checks.append(
        SmokeCheck(
            "phase_graph",
            "pass"
            if validation.phase_names or validation.cache_contract == "contract-native"
            else "skipped",
            "declared phase graph is reachable by static validation"
            if validation.phase_names
            else "custom runner owns the phase graph",
        )
    )
    has_runner = "run_phase(" in combined or "build_workflow_prompt_contract" in combined
    checks.append(
        SmokeCheck(
            "run_phase_boundary",
            "pass" if has_runner or validation.cache_contract == "generic-runner" else "warning",
            "workflow routes agent turns through the supported helper"
            if has_runner
            else "generic runner owns the supported agent-turn boundary"
            if validation.cache_contract == "generic-runner"
            else "workflow does not use the supported agent-turn helper",
        )
    )
    has_transition = _has_name(combined, "tool_control") and _has_name(combined, "Event")
    checks.append(
        SmokeCheck(
            "event_transition",
            "pass" if has_transition else "skipped",
            "transition metadata and event-backed control shape are present"
            if has_transition
            else "declarative or human-only workflow has no custom transition fixture",
        )
    )
    has_resume = _has_call(combined, "resume") or "async def resume" in combined
    checks.append(
        SmokeCheck(
            "resume_shape",
            "pass" if has_resume else "skipped",
            "resume entry point is present for the custom runner"
            if has_resume
            else "generic runner owns resume behavior",
        )
    )
    has_codec = (
        "checkpoint_context_to_payload" in combined
        and "checkpoint_context_from_payload" in combined
    )
    checks.append(
        SmokeCheck(
            "checkpoint_payload",
            "pass" if has_codec or validation.cache_contract == "generic-runner" else "warning",
            "custom checkpoint codec names are present and runtime objects remain framework-owned"
            if has_codec
            else "generic runner checkpoint codec is framework-owned",
        )
    )
    errors = tuple(validation.errors)
    if errors:
        checks.append(
            SmokeCheck("static_validation", "fail", f"{len(errors)} unloadable finding(s)")
        )
    else:
        checks.append(
            SmokeCheck("static_validation", "pass", "the validator found nothing unloadable")
        )
    runtime_errors: list[str] = []
    warnings: list[str] = []
    if not errors:
        from agenthicc.workflows.loader import load_python_workflows
        from agenthicc.workflows.plugin import WorkflowPlugin

        try:
            visible_plugins = load_python_workflows(resolved, source="smoke")
            if visible_plugins:
                raise ValueError("pending package was visible to normal workflow discovery")
            checks.append(
                SmokeCheck(
                    "pending_discovery",
                    "pass",
                    "normal workflow discovery excluded the run-owned pending package",
                )
            )
            with _import_plugins(resolved) as (plugins, _namespace, import_error):
                if import_error:
                    raise ValueError(f"pending package import failed: {import_error}")
                plugin = next(
                    (item for item in plugins if not expected_name or item.name == expected_name),
                    plugins[0] if plugins else None,
                )
                if plugin is None:
                    raise ValueError("package import returned no plugin for smoke execution")
                custom = getattr(plugin.build_runner, "__func__", None) is not getattr(
                    WorkflowPlugin.build_runner, "__func__", None
                )
                if custom:
                    outcome = asyncio.run(_exercise_custom_runner(cast(_SmokePlugin, plugin)))
                    if outcome.behaviour_warning:
                        warnings.append(
                            f"fake runtime did not complete the phase contract: "
                            f"{outcome.behaviour_warning}"
                        )
                        checks.append(
                            SmokeCheck("fake_runtime", "warning", outcome.behaviour_warning)
                        )
                    else:
                        checks.append(
                            SmokeCheck(
                                "fake_runtime",
                                "pass",
                                f"{outcome.detail}; prose-only first turns remained in phase loops",
                            )
                        )
                        checks.append(
                            SmokeCheck(
                                "phase_boundary_checkpoint",
                                "pass",
                                "fake handle observed at least one post-transition boundary "
                                "checkpoint",
                            )
                        )
                        checks.append(
                            SmokeCheck(
                                "record_only_transition",
                                "pass",
                                "summary-only transition returned a fixed outcome and bounded "
                                "summary acknowledgment before the next-phase checkpoint",
                            )
                        )
                    if outcome.codec_checked and outcome.codec_error:
                        runtime_errors.append(
                            "the checkpoint codec does not round-trip a context, so the "
                            f"workflow cannot resume: {outcome.codec_error}"
                        )
                        checks.append(
                            SmokeCheck("checkpoint_round_trip", "fail", outcome.codec_error)
                        )
                    elif outcome.codec_checked:
                        checks.append(
                            SmokeCheck(
                                "checkpoint_round_trip",
                                "pass",
                                "the codec pair round-tripped the context from the fake run",
                            )
                        )
                    else:
                        warnings.append(
                            "the checkpoint codec could not be round-tripped because the fake "
                            "run produced no context; resumability is unverified"
                        )
                        checks.append(
                            SmokeCheck(
                                "checkpoint_round_trip",
                                "skipped",
                                "the fake run produced no context to round-trip",
                            )
                        )
                    try:
                        propagated = bool(
                            asyncio.run(_exercise_error_propagation(cast(_SmokePlugin, plugin)))
                        )
                    except Exception as exc:  # noqa: BLE001 — generated code is the subject
                        propagated = False
                        detail = f"error injection raised {type(exc).__name__}: {exc}"
                    else:
                        detail = (
                            "injected provider failure was propagated to the framework boundary"
                            if propagated
                            else "injected provider failure was swallowed or treated as success"
                        )
                    checks.append(
                        SmokeCheck(
                            "failure_finalization", "pass" if propagated else "warning", detail
                        )
                    )
                    if not propagated:
                        warnings.append(f"generated runner: {detail}")
                else:
                    checks.append(
                        SmokeCheck(
                            "fake_runtime",
                            "pass",
                            "generic declarative runner owns phase execution and checkpointing",
                        )
                    )
                    checks.append(
                        SmokeCheck(
                            "failure_finalization",
                            "pass",
                            "generic runner failure handling remains framework-owned",
                        )
                    )
        except _RunnerConstructionError as exc:
            runtime_errors.append(f"the runner cannot be constructed: {exc}")
            checks.append(SmokeCheck("fake_runtime", "fail", runtime_errors[-1]))
        except Exception as exc:  # noqa: BLE001 — generated code is the smoke subject
            runtime_errors.append(f"fake runtime failed: {type(exc).__name__}: {exc}")
            checks.append(SmokeCheck("fake_runtime", "fail", runtime_errors[-1]))
    else:
        checks.append(SmokeCheck("fake_runtime", "skipped", "static validation failed"))
        checks.append(SmokeCheck("failure_finalization", "skipped", "static validation failed"))
    all_errors = (*errors, *runtime_errors)
    return SmokeReport(
        str(resolved),
        not all_errors and all(check.status != "fail" for check in checks),
        tuple(checks),
        all_errors,
        tuple(warnings),
    )


def _inspect_smoke(arguments: dict[str, object]) -> dict[str, object]:
    return _run_generated_workflow_smoke(
        str(arguments["path"]),
        expected_name=str(arguments["expected_name"]),
        root=Path("/workspace"),
    ).to_dict()


def run_generated_workflow_smoke(
    path: str | Path,
    *,
    expected_name: str = "",
    root: Path | None = None,
) -> SmokeReport:
    """Exercise a generated runner using the isolated fake-provider session."""
    from agenthicc.workflows.authoring.import_sandbox import inspect_generated_python
    from agenthicc.workflows.create_workflow.validation import (
        ValidationReport,
        _read_workflow_sources,
        _restore_workspace_paths,
        _static_workflow_report,
    )
    from agenthicc.workflows.payload import payload_mapping, payload_mappings, payload_strings

    base = (root or Path.cwd()).resolve()
    loaded = _read_workflow_sources(str(path), base=base)
    if isinstance(loaded, ValidationReport):
        return SmokeReport(loaded.path, False, errors=loaded.errors)
    resolved, sources = loaded
    check = inspect_generated_python(
        base,
        _inspect_smoke,
        {
            "path": str(Path("/workspace") / resolved.relative_to(base)),
            "expected_name": expected_name,
        },
    )
    if check.status == "static_only":
        report = _static_workflow_report(
            resolved, sources, expected_name=expected_name, reason=check.reason
        )
        return SmokeReport(
            str(resolved),
            report.ok,
            checks=(SmokeCheck("fake_runtime", "skipped", check.reason),),
            errors=report.errors,
            validation="static_only",
        )
    if check.result is None:
        return SmokeReport(str(resolved), False, errors=(check.reason,))
    payload = payload_mapping(_restore_workspace_paths(check.result, base))
    checks = tuple(
        SmokeCheck(str(item["category"]), str(item["status"]), str(item["detail"]))
        for item in payload_mappings(payload.get("checks"))
    )
    errors = tuple(payload_strings(payload.get("errors")))
    return SmokeReport(
        str(resolved),
        payload.get("ok") is True and not errors,
        checks,
        errors,
        tuple(payload_strings(payload.get("warnings"))),
    )
