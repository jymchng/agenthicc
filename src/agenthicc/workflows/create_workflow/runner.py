"""CreateWorkflowRunner — explicit state-machine runner for create_workflow.

``create_workflow`` is the meta-workflow downstream users invoke to author their
own custom workflows.  Its shape is deliberately the same as ``code_plan``:

    state = CreateWorkflowState.DESIGN
    while not state.is_terminal:
        match state:
            case DESIGN:    state = await self._design(ctx)
            case GENERATE:  state = await self._generate(ctx)
            case VALIDATE:  state = await self._validate(ctx)
            case SUMMARIZE: state = await self._summarize(ctx)

* the **outer loop** above is the only place phase state evolves;
* each phase method is an **inner loop** that runs agent turns until that
  phase's transition tool fires;
* a phase advances **only** because a tool set its ``asyncio.Event`` — the
  agent's prose is never parsed for a transition signal;
* :class:`~agenthicc.workflows.create_workflow.state.CreateWorkflowContext`
  captures the artefact each phase produced.

The one place the runner adds judgement of its own is VALIDATE: the generated
file is imported and checked deterministically (see
:mod:`agenthicc.workflows.create_workflow.validation`) *before* the agent votes,
and an ``approve_workflow`` call is re-routed back to GENERATE when the package is
unloadable.  Every other finding is a warning (PRD-276): the validating agent
reads it and decides, and the warnings it accepted are recorded in the
publication receipt and the summary.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import os
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agenthicc.tools.base import ToolLike
from agenthicc.workflows.authoring.budget import RepairBudget, RepairBudgetExhausted
from agenthicc.workflows.authoring.verdict import Finding, ValidationReport, decide
from agenthicc.workflows.base_runner import BaseWorkflowRunner
from agenthicc.workflows.create_workflow.inspection_tools import make_session_tools
from agenthicc.workflows.create_workflow.prompts import (
    PHASE_PROMPTS,
    PHASE_REMINDERS,
    WORKFLOW_DIR,
)
from agenthicc.workflows.create_workflow.toolsets import (
    design_toolset,
    generation_toolset,
    summary_toolset,
    validation_toolset,
)
from agenthicc.workflows.phase_lifecycle import (
    PhaseAnnotation,
    PhaseBoundaryError,
    checkpoint_phase_boundary,
    publish_phase_annotation,
    reconcile_phase_cursor,
)
from agenthicc.workflows.create_workflow.state import (
    CreateWorkflowContext,
    CreateWorkflowState,
    PhaseArtifact,
)

if TYPE_CHECKING:
    from agenthicc.tui.runtime.mode_manager import ModeManager, RuntimeMode
    from agenthicc.workflows.config import WorkflowConfig
    from agenthicc.workflows.create_workflow.authoring import PackageManifest
    from agenthicc.workflows.create_workflow.catalog import AuthoringSnapshot
    from agenthicc.workflows.create_workflow.validation import (
        ValidationReport as PackageValidationReport,
    )
    from agenthicc.workflows.plugin import WorkflowRun

log = logging.getLogger(__name__)

# Gap (lauren-ai): tools are @_tool()-decorated callables with no public ABC.
_ToolList = list[ToolLike]

#: Ordered phase names, also the payload of ``WorkflowRunStarted``.
_PHASE_NAMES: tuple[str, ...] = ("design", "generate", "validate", "summarize")

#: Zero-based status-bar position of each phase.
_PHASE_INDEX: dict[str, int] = {name: index for index, name in enumerate(_PHASE_NAMES)}

#: Class-attribute name holding each phase's static model override.
_PHASE_MODEL_ATTR: dict[str, str] = {
    "design": "design_model",
    "generate": "generate_model",
    "validate": "validate_model",
    "summarize": "summary_model",
}


def _evidence_fingerprint(value: object) -> str:
    """Return a deterministic identity for bounded JSON-safe evidence."""
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return ""
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


# Stable authoring policy for the meta-workflow itself.  The design, approved
# artifacts, generated paths, validation reports, rejection feedback, and
# retry state are all dynamic phase context and must never be interpolated into
# this string.  ``_run_turn`` passes it through the same structured composer
# used by every other workflow.
CACHE_CONTRACT: str = """
[CREATE_WORKFLOW CACHE CONTRACT]
Keep this workflow's authoring, safety, capability, checkpoint, and transition
policies unchanged across DESIGN, GENERATE, VALIDATE, and SUMMARIZE. The user
request, current phase, approved design, generated artifacts, validation
reports, questions, answers, rejection feedback, and retry details are dynamic
context. Do not put changing values into this stable contract, prepend
messages to shared history, rewrite old conversation entries, or place rolling
summaries here.

Keep the authored workflow scoped to the request and record assumptions when the
input leaves a choice open. Mark a generated workflow interactive when its
phases require a human decision. Prompt caching never replaces capability
filtering, approval, workspace policy, or
tool authorization. Use the parent session's conversation_id and injected
session memory for every phase, retry, and resume; never create a second
conversation or replace the session memory. Provider TTL expiry, connection
changes, stable-contract changes, and history compaction may intentionally
invalidate reuse.

Treat resumability as a workflow capability, never as a provider-only feature:
every ordinary exception (including tool errors, timeouts, ValueError, OSError,
cancellation, and unknown extension exceptions) must reach the framework
failure finalizer. With typed context and durable checkpoint support, preserve
the active phase and resume through resume(context); failure_kind is diagnostic
only. Never pass recoverable=False or turn an exception into a rejected output,
successful completion, or a fresh INIT run.
""".strip()


class CreateWorkflowRunner(BaseWorkflowRunner):
    """State-machine runner for the create_workflow meta-workflow.

    Parameters
    ----------
    config:
        WorkflowConfig holding all session-scoped singletons.
    mode_manager:
        ModeManager for per-phase mode overrides (None = headless).
    """

    #: Workflow name written to ``app_state.workflow_run``.
    workflow_name: str = "create_workflow"
    #: Total number of phases shown in the "N/M" status-bar counter.
    total_phases: int = 4

    # Per-phase model overrides.  Empty string = use global execution.model.
    # Override as class attributes in subclasses, or via TOML:
    #   [workflows.create_workflow]
    #   generate_model = "claude-opus-5"
    design_model: str = ""
    generate_model: str = ""
    validate_model: str = ""
    summary_model: str = ""

    def __init__(
        self,
        config: WorkflowConfig,
        mode_manager: ModeManager | None = None,
    ) -> None:
        self._cfg: WorkflowConfig = config
        self._mode_manager: ModeManager | None = mode_manager
        self._run_id: str = ""
        # Snapshots are immutable and are keyed by live tool/configuration
        # fingerprints.  Keeping this small cache on the runner avoids
        # repeating schema extraction for every retry while still naturally
        # invalidating when modes, MCP catalogs, browser selection, or tools
        # change.
        from agenthicc.workflows.create_workflow.catalog import (
            AuthoringSnapshotCache,
        )

        self._authoring_snapshot_cache = AuthoringSnapshotCache()

        # Gap (lauren-ai): no public model_id accessor on AgentRunnerBase.
        _transport_cfg = getattr(getattr(config.agent_runner, "_transport", None), "_config", None)
        self._model_id: str = (
            getattr(_transport_cfg, "model", None) or config.cfg.execution.effective_model()
        )

        # Authoring budgets (previously inert config keys).  Both are clamped to
        # at least 1 so a hostile TOML value cannot skip a phase entirely.
        execution = config.cfg.execution
        self._max_attempts: int = max(1, int(execution.authoring_max_generation_attempts))
        self._max_phase_turns: int = max(1, int(execution.authoring_max_phase_turns))
        self._initial_repair_budget = RepairBudget.from_settings(
            config.cfg.workflows.get("authoring", {})
        )

    # ── public entry points ───────────────────────────────────────────────────

    async def run(self, intent: str) -> CreateWorkflowContext:
        """Drive the full design → generate → validate → summarize state machine."""
        from lauren_ai._memory import ShortTermMemory

        from agenthicc.kernel import Event
        from agenthicc.workflows.plugin import WorkflowRun

        session_memory = (
            self._cfg.session_memory
            if self._cfg.session_memory is not None
            else ShortTermMemory(max_tokens=self._cfg.cfg.execution.effective_usable_budget())
        )
        handle = self._cfg.workflow_handle
        run_id: str = handle.run_id if handle is not None else uuid.uuid4().hex
        self._run_id = run_id

        ctx: CreateWorkflowContext = CreateWorkflowContext(
            intent=intent,
            run_id=run_id,
            shared_memory=session_memory,
            repair_budget=self._initial_repair_budget,
        )
        if handle is not None:
            handle.attach_context(ctx)
            # Record DESIGN before the first authoring turn. The phase helper
            # will increment the iteration when the phase actually begins.
            handle.update_phase("design", 0, 0)

        wf_run: WorkflowRun = WorkflowRun(
            run_id=run_id,
            workflow_name=self.workflow_name,
            intent=intent,
            current_phase="design",
            total_phases=self.total_phases,
        )
        self._cfg.app_state.workflow_run.set(wf_run)

        await self._cfg.processor.emit(
            Event.create(
                "WorkflowRunStarted",
                {
                    "run_id": run_id,
                    "workflow_name": self.workflow_name,
                    "intent": intent,
                    "phase_names": list(_PHASE_NAMES),
                },
            )
        )

        state: CreateWorkflowState = CreateWorkflowState.DESIGN

        try:
            while not state.is_terminal:
                ctx.state = state
                phase_name: str = state.name.lower()
                wf_run = dataclasses.replace(
                    wf_run,
                    current_phase=phase_name,
                    current_phase_index=_PHASE_INDEX.get(phase_name, 0),
                )
                self._cfg.app_state.workflow_run.set(wf_run)

                await self._cfg.processor.emit(
                    Event.create(
                        "WorkflowPhaseStarted",
                        {
                            "run_id": run_id,
                            "phase_name": phase_name,
                            "workflow_name": self.workflow_name,
                        },
                    )
                )

                state = await self._dispatch(state, ctx)
                ctx.state = state
                # A phase method returns only after its transition tool has
                # fired (or its bounded failure path has been selected).  The
                # boundary must be durable before the outer loop can enter a
                # further phase turn, including terminal outcomes.
                self._checkpoint_boundary(ctx, phase_name, state)

                next_label: str | None = state.name.lower() if not state.is_terminal else None
                artifact = ctx.artifacts.get(phase_name)
                await self._cfg.processor.emit(
                    Event.create(
                        "WorkflowPhaseCompleted",
                        {
                            "run_id": run_id,
                            "phase_name": phase_name,
                            "role": "auto",
                            "full_text": artifact.content if artifact is not None else "",
                            "approved": None,
                            "structured": {},
                            "edge_label": next_label,
                            "metadata": {
                                "command_outcomes": list(ctx.command_outcomes),
                                "artifact_kind": artifact.kind if artifact is not None else "",
                            },
                        },
                    )
                )
                self._cfg.app_state.workflow_run.set(wf_run)
                log.info("create_workflow: %s → %s", phase_name, state.name)

            final_status: str = self._final_status(state)
            if final_status == "failed":
                final_status = await self._finalize_unsuccessful_run(ctx)
            wf_run = dataclasses.replace(wf_run, status=final_status, current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)

            if state == CreateWorkflowState.FAILED and ctx.fail_reason:
                self._cfg.conv_store.append_event(
                    "error", {"message": f"create_workflow failed: {ctx.fail_reason}"}
                )

            await self._cfg.processor.emit(
                Event.create(
                    "WorkflowRunCompleted",
                    {
                        "run_id": run_id,
                        "workflow_name": self.workflow_name,
                        "phases_run": len(wf_run.phase_history),
                        "status": final_status,
                    },
                )
            )

        except (asyncio.CancelledError, KeyboardInterrupt):
            if handle is not None and handle.is_pause_requested():
                wf_run = dataclasses.replace(wf_run, status="paused")
                handle.attach_context(ctx)
            else:
                wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)
            raise
        except PhaseBoundaryError:
            # A UI projection is not durable progress.  Let the session-owned
            # failure finalizer classify and persist the checkpoint failure.
            raise
        except Exception as exc:
            log.error("CreateWorkflowRunner error: %s", exc, exc_info=True)
            from agenthicc.runners.workflow_handle import classify_workflow_failure

            checkpoint = (
                handle.finalize_failure(
                    exc,
                    kind=classify_workflow_failure(exc).kind,
                )
                if handle is not None
                else None
            )
            wf_run = dataclasses.replace(
                wf_run,
                status="paused" if checkpoint is not None else "failed",
                current_phase=handle.current_phase if checkpoint and handle is not None else None,
            )
            self._cfg.app_state.workflow_run.set(wf_run)
            self._cfg.conv_store.append_event(
                "error",
                {"message": str(exc)},
                event_id=getattr(exc, "_agenthicc_error_event_id", None),
            )
            # Preserve the session-owned failure boundary. The typed context
            # is already attached, so an unexpected exception remains a
            # resumable checkpoint opportunity rather than a fresh-run signal.
            raise

        if handle is not None:
            if wf_run.status in {"complete", "exited"}:
                handle.mark_terminal("complete")
                if handle.checkpoint_supported:
                    handle.save_checkpoint(reason=wf_run.status)
        return ctx

    async def resume(self, context: object) -> CreateWorkflowContext:
        """Resume a typed checkpoint context or a legacy generic context."""
        from lauren_ai._memory import ShortTermMemory
        from agenthicc.workflows.plugin import WorkflowContext

        handle = self._cfg.workflow_handle
        session_memory = (
            self._cfg.session_memory
            if self._cfg.session_memory is not None
            else ShortTermMemory(max_tokens=self._cfg.cfg.execution.effective_usable_budget())
        )
        if isinstance(context, CreateWorkflowContext):
            ctx = context
            ctx.shared_memory = session_memory
            state = ctx.state
        elif isinstance(context, WorkflowContext):
            # A generic context contains phase outputs but not the state-machine
            # cursor that makes recovery safe. Restarting from DESIGN here would
            # duplicate writes and silently discard the durable continuation.
            # Old callers must explicitly start a new run instead.
            raise TypeError(
                "create_workflow resume requires CreateWorkflowContext; "
                "the legacy generic context has no recoverable phase state"
            )
        else:
            raise TypeError("workflow resume requires a WorkflowContext")

        self._run_id = ctx.run_id
        self._reconcile_resume_cursor(ctx)
        state = ctx.state
        if handle is not None:
            handle.attach_context(ctx)
        # Re-enter the same outer dispatch loop. The typed state is the durable
        # continuation point; no resume path silently restarts at DESIGN.
        from agenthicc.kernel import Event
        from agenthicc.workflows.plugin import WorkflowRun

        wf_run = WorkflowRun(
            run_id=ctx.run_id,
            workflow_name=self.workflow_name,
            intent=ctx.intent,
            current_phase=state.name.lower() if not state.is_terminal else None,
            total_phases=self.total_phases,
        )
        self._cfg.app_state.workflow_run.set(wf_run)
        try:
            while not state.is_terminal:
                ctx.state = state
                phase_name = state.name.lower()
                wf_run = dataclasses.replace(
                    wf_run,
                    current_phase=phase_name,
                    current_phase_index=_PHASE_INDEX.get(phase_name, 0),
                )
                self._cfg.app_state.workflow_run.set(wf_run)
                await self._cfg.processor.emit(
                    Event.create(
                        "WorkflowPhaseStarted",
                        {
                            "run_id": ctx.run_id,
                            "phase_name": phase_name,
                            "workflow_name": self.workflow_name,
                        },
                    )
                )
                state = await self._dispatch(state, ctx)
                ctx.state = state
                self._checkpoint_boundary(ctx, phase_name, state)

            final_status = self._final_status(state)
            if final_status == "failed":
                final_status = await self._finalize_unsuccessful_run(ctx)
            wf_run = dataclasses.replace(wf_run, status=final_status, current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)
            await self._cfg.processor.emit(
                Event.create(
                    "WorkflowRunCompleted",
                    {
                        "run_id": ctx.run_id,
                        "workflow_name": self.workflow_name,
                        "phases_run": len(wf_run.phase_history),
                        "status": final_status,
                    },
                )
            )
        except (asyncio.CancelledError, KeyboardInterrupt):
            if handle is not None and handle.is_pause_requested():
                wf_run = dataclasses.replace(wf_run, status="paused")
                handle.attach_context(ctx)
            else:
                wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)
            raise
        if handle is not None:
            if final_status in {"complete", "exited"}:
                handle.mark_terminal("complete")
            if final_status in {"complete", "exited"} and handle.checkpoint_supported:
                handle.save_checkpoint(reason=final_status)
        return ctx

    def _reconcile_resume_cursor(self, ctx: CreateWorkflowContext) -> None:
        """Resolve the saved state before the first resumed phase prompt.

        ``create_workflow`` has no external artifact manifest, so its typed
        context is the durable execution evidence.  The same pure resolver
        used by reconstruct_site still matters here: it prevents an older
        checkpoint cursor from being allowed to replay a phase when the
        context already contains a contiguous completed prefix.  A validation
        rejection is an intentional re-entry and therefore preserves its
        repair cursor rather than treating the successful validation attempt
        as a linear prefix.
        """
        current = ctx.state.name.lower()
        if ctx.state.is_terminal:
            ctx.resume_resolution_source = "checkpoint_cursor"
            return
        boundary = ctx.last_boundary
        preserve_current = (
            isinstance(boundary, dict)
            and str(boundary.get("next_phase", "")).strip().lower() == current
            and str(boundary.get("outcome", "")).strip().lower() in {"rejected", "retry"}
        )
        journal_phases: tuple[str, ...] = ()
        handle = self._cfg.workflow_handle
        if handle is not None:
            try:
                conversation = object.__getattribute__(handle, "conversation")
                journal = object.__getattribute__(conversation, "journal")
                fold_boundaries = object.__getattribute__(journal, "fold_workflow_phase_boundaries")
                records = fold_boundaries(ctx.run_id, self.workflow_name)
                journal_phases = tuple(
                    str(item["completed_phase"])
                    for item in records
                    if isinstance(item.get("completed_phase"), str)
                )
            except (AttributeError, TypeError):
                # Lightweight/headless adapters may not expose the optional
                # journal index. The typed checkpoint remains authoritative.
                journal_phases = ()
        resolution = reconcile_phase_cursor(
            _PHASE_NAMES,
            current,
            completed_phases=ctx.completed_phases,
            journal_phases=journal_phases,
            terminal_phase="complete",
            preserve_current=preserve_current,
        )
        ctx.resume_resolution_source = resolution.source
        ctx.resume_resolution_reason = resolution.diagnostic[:512]
        ctx.resume_reconciled = resolution.reconciled
        for phase_name in resolution.completed_phases:
            if phase_name not in ctx.completed_phases:
                ctx.completed_phases.append(phase_name)
        if resolution.phase_name == "complete":
            resolved = CreateWorkflowState.COMPLETE
        else:
            resolved = CreateWorkflowState[resolution.phase_name.upper()]
        if resolved is ctx.state:
            return
        ctx.state = resolved
        ctx.last_boundary = {
            **ctx.last_boundary,
            "next_state": resolved.name,
            "next_phase": None if resolved.is_terminal else resolved.name.lower(),
            "outcome": "resume_reconciled",
        }
        if self._cfg.workflow_handle is not None:
            self._cfg.workflow_handle.attach_context(ctx)
            self._cfg.workflow_handle.update_phase(
                None if resolved.is_terminal else resolution.phase_name,
                resolution.phase_index,
                ctx.phase_iteration,
                persist=False,
            )
            self._cfg.workflow_handle.save_checkpoint(reason="resume_reconciled")

    # ── outer-loop dispatch ───────────────────────────────────────────────────

    async def _dispatch(
        self,
        state: CreateWorkflowState,
        ctx: CreateWorkflowContext,
    ) -> CreateWorkflowState:
        """Run the phase method for *state* and return the next state."""
        match state:
            case CreateWorkflowState.DESIGN:
                return await self._design(ctx)
            case CreateWorkflowState.GENERATE:
                return await self._generate(ctx)
            case CreateWorkflowState.VALIDATE:
                return await self._validate(ctx)
            case CreateWorkflowState.SUMMARIZE:
                return await self._summarize(ctx)
            case _:
                return state

    @staticmethod
    def _final_status(state: CreateWorkflowState) -> str:
        """Map a terminal state onto the ``WorkflowRun.status`` string."""
        if state == CreateWorkflowState.COMPLETE:
            return "complete"
        if state == CreateWorkflowState.EXITED:
            return "exited"
        return "failed"

    # ── phase methods ─────────────────────────────────────────────────────────

    async def _design(self, ctx: CreateWorkflowContext) -> CreateWorkflowState:
        """Loop until finalize_design() or exit_create_workflow() fires.

        Returns GENERATE, EXITED, or FAILED.
        """
        self._set_phase("design", _PHASE_INDEX["design"], ctx)
        ctx.command_outcomes.clear()

        system_prompt: str = PHASE_PROMPTS["design"] + f"\n\n[USER REQUEST]\n{ctx.intent}"
        exit_event: asyncio.Event = asyncio.Event()

        mode = self._declared_mode("design")
        for attempt in range(1, self._max_attempts + 1):
            design_event: asyncio.Event = asyncio.Event()
            design_data: dict[str, object] = {}

            tools: _ToolList = self._with_session_tools(
                [
                    *self._base_tools(mode),
                    *design_toolset(design_event, design_data, ctx.phase_plan, exit_event),
                ],
                phase_name="design",
                mode=mode,
            )
            text: str = ctx.intent if attempt == 1 else PHASE_REMINDERS["design"]

            try:
                await self._run_turn(
                    text,
                    tools=tools,
                    mode=mode,
                    system_prompt=system_prompt,
                    max_turns=self._max_phase_turns,
                    ctx=ctx,
                    phase_name="design",
                    model_override=self._phase_model("design"),
                )
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except Exception as exc:
                ctx.fail_reason = f"{type(exc).__name__}: {exc}"
                log.error("_design turn error on attempt %d: %s", attempt, exc)
                return CreateWorkflowState.FAILED

            # Exit takes priority — check before design finalization.
            if exit_event.is_set():
                suggestion = design_data.get("suggestion", "")
                ctx.suggestion = suggestion if isinstance(suggestion, str) else ""
                ctx.add_artifact(
                    PhaseArtifact(
                        phase="design",
                        kind="exit",
                        content=ctx.suggestion,
                        metadata={"attempts": attempt},
                    )
                )
                return CreateWorkflowState.EXITED

            if design_event.is_set() and "design" in design_data:
                design = design_data.get("design", "")
                name = design_data.get("workflow_name", "")
                ctx.design = design if isinstance(design, str) else ""
                ctx.workflow_name = name if isinstance(name, str) else ""
                ctx.add_artifact(
                    PhaseArtifact(
                        phase="design",
                        kind="design",
                        content=ctx.design,
                        metadata={"workflow_name": ctx.workflow_name, "attempts": attempt},
                    )
                )
                return CreateWorkflowState.GENERATE

        ctx.fail_reason = (
            f"Design phase exhausted {self._max_attempts} attempts without calling "
            "finalize_design()."
        )
        return CreateWorkflowState.FAILED

    async def _generate(self, ctx: CreateWorkflowContext) -> CreateWorkflowState:
        """Write and verify the package directly at its canonical target."""
        from agenthicc.plugins.authored import AuthoredArtifactStore
        from agenthicc.workflows.create_workflow.authoring import (
            AuthoringError,
            begin_authoring,
            inspect_existing_target,
            prepare_authoring,
            read_authoring_lease,
            restore_authoring,
            scan_package,
            verify_authoring,
        )
        from agenthicc.tools.capabilities import ToolCapability

        self._set_phase("generate", _PHASE_INDEX["generate"], ctx)
        mode = self._declared_mode("generate")
        if ToolCapability.WRITE in self._phase_mode(mode).blocked_capabilities:
            ctx.fail_reason = "The active mode blocks workflow authoring writes."
            return CreateWorkflowState.FAILED
        ctx.command_outcomes.clear()
        root = self._workspace_root()
        run_id = ctx.run_id or self._run_id
        if not run_id:
            ctx.fail_reason = "Canonical workflow authoring requires a durable run ID."
            return CreateWorkflowState.FAILED

        if ctx.authoring_lease is None:
            try:
                snapshot = await asyncio.to_thread(
                    inspect_existing_target,
                    root,
                    run_id=run_id,
                    workflow_name=ctx.workflow_name,
                )
                replace_existing = False
                if snapshot.exists:
                    ctx.previous_authored_digest = await asyncio.to_thread(
                        AuthoredArtifactStore(root).workflow_update_digest, snapshot
                    )
                    replace_existing = ctx.previous_authored_digest is not None
                if snapshot.exists and not replace_existing:
                    approval_svc = self._cfg.approval_svc
                    if approval_svc is None:
                        raise AuthoringError(
                            "an existing workflow occupies the canonical target; interactive "
                            "replacement approval is required before any files are changed"
                        )
                    from agenthicc.tools.approval import ApprovalRequest

                    response = await approval_svc.request_approval(
                        ApprovalRequest(
                            tool_name="Replace Existing Workflow",
                            tool_use_id=uuid.uuid4().hex,
                            tool_input={
                                "workflow_name": ctx.workflow_name,
                                "target_path": self._target_path(ctx.workflow_name),
                                "existing_fingerprint": snapshot.fingerprint,
                                "decision": "replace the existing workflow package",
                            },
                            capabilities=frozenset(),
                            event=asyncio.Event(),
                            kind="plan_review",
                        )
                    )
                    if not response.allowed:
                        raise AuthoringError(
                            "replacement was not approved; the existing workflow was left unchanged"
                        )
                    replace_existing = True
                lease = await asyncio.to_thread(
                    prepare_authoring,
                    root,
                    run_id=run_id,
                    workflow_name=ctx.workflow_name,
                    expected_original_fingerprint=snapshot.fingerprint,
                    replace_existing=replace_existing,
                )
                ctx.authoring_lease = lease
                ctx.generated_path = lease.target_path
                handle = self._cfg.workflow_handle
                if handle is not None:
                    handle.attach_context(ctx)
                    handle.save_checkpoint(reason="canonical_authoring_prepared")
                await asyncio.to_thread(begin_authoring, lease)
                if handle is not None:
                    handle.attach_context(ctx)
                    handle.save_checkpoint(reason="canonical_authoring_active")
            except (AuthoringError, OSError, ValueError) as exc:
                ctx.fail_reason = (
                    f"Cannot claim canonical workflow target: {type(exc).__name__}: {exc}"
                )
                return CreateWorkflowState.FAILED
        else:
            lease = ctx.authoring_lease
            if lease.run_id != run_id or lease.workflow_name != ctx.workflow_name:
                ctx.fail_reason = "Checkpoint authoring lease does not match this workflow run."
                return CreateWorkflowState.FAILED
            try:
                await asyncio.to_thread(verify_authoring, lease)
            except AuthoringError as exc:
                lock = await asyncio.to_thread(read_authoring_lease, root, ctx.workflow_name)
                marker_exists = await asyncio.to_thread(os.path.lexists, lease.marker_path)
                if lock is None and not marker_exists:
                    try:
                        await asyncio.to_thread(begin_authoring, lease)
                    except (AuthoringError, OSError, ValueError) as begin_exc:
                        ctx.fail_reason = (
                            "Cannot resume canonical workflow authoring: "
                            f"{type(begin_exc).__name__}: {begin_exc}"
                        )
                        return CreateWorkflowState.FAILED
                elif lock is not None and lock.status == "preparing" and not marker_exists:
                    try:
                        await asyncio.to_thread(restore_authoring, lease)
                        snapshot = await asyncio.to_thread(
                            inspect_existing_target,
                            root,
                            run_id=run_id,
                            workflow_name=ctx.workflow_name,
                        )
                        if snapshot.fingerprint != lease.original_fingerprint:
                            raise AuthoringError(
                                "interrupted setup did not recover the approved original bytes"
                            )
                        lease = await asyncio.to_thread(
                            prepare_authoring,
                            root,
                            run_id=run_id,
                            workflow_name=ctx.workflow_name,
                            expected_original_fingerprint=snapshot.fingerprint,
                            replace_existing=lease.replacing,
                        )
                        ctx.authoring_lease = lease
                        ctx.generated_path = lease.target_path
                        handle = self._cfg.workflow_handle
                        if handle is not None:
                            handle.attach_context(ctx)
                            handle.save_checkpoint(reason="canonical_authoring_recovered")
                        await asyncio.to_thread(begin_authoring, lease)
                        if handle is not None:
                            handle.attach_context(ctx)
                            handle.save_checkpoint(reason="canonical_authoring_active")
                    except (AuthoringError, OSError, ValueError) as recovery_exc:
                        ctx.fail_reason = (
                            "Cannot recover interrupted canonical authoring setup: "
                            f"{type(recovery_exc).__name__}: {recovery_exc}"
                        )
                        return CreateWorkflowState.FAILED
                else:
                    ctx.fail_reason = (
                        "Canonical workflow ownership could not be verified; "
                        f"resume or restore run {lease.run_id} explicitly: {exc}"
                    )
                    return CreateWorkflowState.FAILED

        lease = ctx.authoring_lease
        if lease is None:
            ctx.fail_reason = "Canonical workflow authoring lease was not recorded."
            return CreateWorkflowState.FAILED
        target_path = lease.target_path

        canonical_relative = self._target_path(ctx.workflow_name)
        system_prompt = (
            PHASE_PROMPTS["generate"]
            + f"\n\n[USER REQUEST]\n{ctx.intent}"
            + f"\n\n[WORKFLOW DESIGN]\n{ctx.design}"
            + f"\n\n[WORKFLOW NAME]\n{ctx.workflow_name}"
            + f"\n\n[TARGET PATH]\n{canonical_relative}"
            + f"\n\n[RUN-OWNED CANONICAL TARGET]\n{target_path}"
            + "\n\n[GENERATION BOUNDARY]\nOnly package-relative paths are accepted by the scoped file tools. "
            "The package is pending and undiscoverable until validation approval and finalization."
        )
        if ctx.rejection_reason:
            system_prompt += (
                f"\n\n[VALIDATION REJECTED THE PREVIOUS ATTEMPT]\n{ctx.rejection_reason}"
            )
            if ctx.validation_report:
                system_prompt += (
                    f"\n\n[PREVIOUS DETERMINISTIC VALIDATION REPORT]\n{ctx.validation_report}"
                )
        if ctx.package_manifest is not None:
            system_prompt += f"\n\n[PREVIOUS PACKAGE MANIFEST]\n{ctx.package_manifest.render()}"

        first_text = (
            f"Write the approved {ctx.workflow_name} workflow directly inside "
            f"{canonical_relative}. Use only package-relative paths and call "
            "mark_generation_complete(summary) when complete."
            if not ctx.rejection_reason
            else (
                f"Fix the package at {canonical_relative}, revising the files already on "
                f"disk in place. What must change: {ctx.rejection_reason}"
            )
        )

        for attempt in range(1, self._max_attempts + 1):
            ctx.command_outcomes.clear()
            generate_event = asyncio.Event()
            generate_data: dict[str, object] = {}
            tools: _ToolList = self._with_session_tools(
                generation_toolset(
                    lease,
                    ctx.phase_plan,
                    generate_event,
                    generate_data,
                    # Read per call: _run_turn records the summary for each turn.
                    available_integrations=lambda: ctx.dependency_summary,
                ),
                phase_name="generate",
                mode=mode,
            )
            text = first_text if attempt == 1 else PHASE_REMINDERS["generate"]

            try:
                await self._run_turn(
                    text,
                    tools=tools,
                    mode=mode,
                    system_prompt=system_prompt,
                    max_turns=self._max_phase_turns,
                    ctx=ctx,
                    phase_name="generate",
                    model_override=self._phase_model("generate"),
                )
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except Exception as exc:
                ctx.fail_reason = f"{type(exc).__name__}: {exc}"
                log.error("_generate turn error on attempt %d: %s", attempt, exc)
                return CreateWorkflowState.FAILED

            if generate_event.is_set():
                summary = generate_data.get("summary", "")
                ctx.generation_summary = summary if isinstance(summary, str) else ""
                try:
                    manifest = await asyncio.to_thread(scan_package, lease)
                except (AuthoringError, OSError, ValueError) as exc:
                    ctx.fail_reason = (
                        f"Canonical package changed or became unsafe after completion: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    return CreateWorkflowState.FAILED
                ctx.package_manifest = manifest
                ctx.generated_path = lease.target_path
                ctx.add_artifact(
                    PhaseArtifact(
                        phase="generate",
                        kind="workflow_file",
                        content=ctx.generation_summary,
                        metadata={
                            "path": canonical_relative,
                            "target_path": lease.target_path,
                            "package_fingerprint": manifest.fingerprint,
                            "file_count": len(manifest.files),
                            "workflow_name": ctx.workflow_name,
                            "attempts": attempt,
                            "repair_cycle": ctx.repair_budget.used,
                        },
                    )
                )
                return CreateWorkflowState.VALIDATE

        ctx.fail_reason = (
            f"Generation phase exhausted {self._max_attempts} attempts without calling "
            "mark_generation_complete(summary). The canonical package remains pending and "
            "undiscoverable; resume this run or restore its original workflow."
        )
        return CreateWorkflowState.FAILED

    async def _validate(self, ctx: CreateWorkflowContext) -> CreateWorkflowState:
        """Check the generated package, then loop until the agent votes.

        Returns SUMMARIZE (approved and the deterministic check passed), GENERATE
        (rejected, or approved against a failing check), or FAILED.
        """
        from agenthicc.workflows.create_workflow.authoring import (
            AuthoringError,
            scan_package,
        )
        from agenthicc.workflows.create_workflow.smoke import (
            run_generated_workflow_smoke,
        )
        from agenthicc.workflows.create_workflow.validation import (
            validate_workflow_file,
        )

        self._set_phase("validate", _PHASE_INDEX["validate"], ctx)
        ctx.command_outcomes.clear()
        mode = self._declared_mode("validate")

        # Keep publication provenance complete even for embedders that replace
        # _run_turn with a deterministic test/headless adapter.  The normal
        # turn path records a richer snapshot immediately before the provider
        # call; this fallback still records the live, redacted session contract.
        if not ctx.authoring_snapshot:
            snapshot = self._authoring_snapshot(
                phase_name="validate",
                phase_role="auto",
                tools=self._base_tools(mode),
                active_mode=self._phase_mode(mode),
            )
            ctx.authoring_snapshot = snapshot.checkpoint_reference()
            ctx.selected_tools = [entry.name for entry in snapshot.tools if entry.available]
            ctx.dependency_summary = {
                "browser": dict(snapshot.browser),
                "mcp": [dict(item) for item in snapshot.mcp],
                "unavailable_optional": [dict(item) for item in snapshot.unavailable],
            }

        lease = ctx.authoring_lease
        expected_manifest = ctx.package_manifest
        if lease is None or expected_manifest is None:
            ctx.fail_reason = (
                "Canonical workflow validation requires its checkpointed lease and manifest."
            )
            return CreateWorkflowState.FAILED
        if (
            lease.run_id != (ctx.run_id or self._run_id)
            or lease.workflow_name != ctx.workflow_name
            or expected_manifest.run_id != lease.run_id
            or expected_manifest.workflow_name != lease.workflow_name
            or expected_manifest.target_path != lease.target_path
        ):
            ctx.fail_reason = (
                "Canonical workflow checkpoint identity does not match its package manifest."
            )
            return CreateWorkflowState.FAILED

        try:
            manifest = await asyncio.to_thread(scan_package, lease)
        except (AuthoringError, OSError, ValueError) as exc:
            ctx.fail_reason = (
                f"Canonical package ownership check failed: {type(exc).__name__}: {exc}"
            )
            return CreateWorkflowState.FAILED
        if manifest.fingerprint != expected_manifest.fingerprint:
            if ctx.validation_summary:
                return self._revalidate_changed_package(ctx, manifest)
            ctx.fail_reason = "Canonical package changed after generation was marked complete."
            return CreateWorkflowState.FAILED

        root = Path(lease.workspace_root)
        report: PackageValidationReport = await asyncio.to_thread(
            validate_workflow_file,
            lease.target_path,
            expected_name=ctx.workflow_name,
            root=root,
            available_integrations=ctx.dependency_summary,
            authored=True,
            phase_plan=ctx.phase_plan,
        )
        smoke = await asyncio.to_thread(
            run_generated_workflow_smoke,
            lease.target_path,
            expected_name=ctx.workflow_name,
            root=root,
        )
        try:
            after_checks = await asyncio.to_thread(scan_package, lease)
        except (AuthoringError, OSError, ValueError) as exc:
            ctx.fail_reason = (
                "Canonical package changed or became unsafe during deterministic validation: "
                f"{type(exc).__name__}: {exc}"
            )
            return CreateWorkflowState.FAILED
        if after_checks.fingerprint != manifest.fingerprint:
            ctx.fail_reason = (
                "Canonical package changed while deterministic validation was running."
            )
            return CreateWorkflowState.FAILED
        if not smoke.ok:
            report = dataclasses.replace(
                report,
                ok=False,
                errors=(*report.errors, *smoke.errors),
                warnings=(*report.warnings, *smoke.warnings),
                categories={**report.categories, "smoke": "fail", "result": "fail"},
            )
        else:
            merged = (*report.warnings, *smoke.warnings)
            report = dataclasses.replace(
                report,
                warnings=merged,
                categories={
                    **report.categories,
                    "smoke": "static_only"
                    if smoke.validation == "static_only"
                    else "warning"
                    if smoke.warnings
                    else "pass",
                    "result": "warning" if merged else "pass",
                },
            )
        findings = tuple(
            Finding(
                f"workflow.{category}",
                "error",
                ".",
                None,
                f"The package failed the {category} check.",
            )
            for category, outcome in sorted(report.categories.items())
            if outcome == "fail" and category != "result"
        )
        if (report.errors or not report.ok) and not findings:
            findings = (
                Finding(
                    "workflow.validation_failed",
                    "error",
                    ".",
                    None,
                    "The package failed validation.",
                ),
            )
        if report.warnings:
            findings += (
                Finding(
                    "workflow.validation_warning",
                    "warning",
                    ".",
                    None,
                    "See the detailed deterministic report for advisories.",
                ),
            )
        verdict = ValidationReport(manifest.fingerprint, findings)
        ctx.package_manifest = manifest
        ctx.validation_evidence = {
            "categories": dict(report.categories),
            "evidence": dict(report.evidence),
            "errors": list(report.errors),
            "warnings": list(report.warnings),
            "smoke": smoke.to_dict(),
            "validation": report.validation,
            "package_fingerprint": verdict.digest,
        }
        ctx.validation_evidence["evidence_id"] = _evidence_fingerprint(ctx.validation_evidence)
        ctx.validation_report = report.render()
        ctx.add_artifact(
            PhaseArtifact(
                phase="validate",
                kind="validation_report",
                content=ctx.validation_report,
                metadata={
                    "ok": report.ok,
                    "path": report.path,
                    "package_fingerprint": manifest.fingerprint,
                    "errors": list(report.errors),
                    "warnings": list(report.warnings),
                    "plugin_names": list(report.plugin_names),
                    "phase_names": list(report.phase_names),
                    "categories": dict(report.categories),
                    "evidence": dict(report.evidence),
                    "smoke": smoke.to_dict(),
                },
            )
        )

        if ctx.validation_summary:
            if not report.ok:
                ctx.fail_reason = (
                    "Checkpointed validation approval no longer passes deterministic checks: "
                    + " ".join(report.errors)
                )
                return CreateWorkflowState.FAILED
            raw_categories = ctx.validation_evidence.get("categories", {})
            validation_categories = (
                {str(key): str(value) for key, value in raw_categories.items()}
                if isinstance(raw_categories, dict)
                else {}
            )
            return await self._stage_approved_package(ctx, validation_categories)

        system_prompt: str = (
            PHASE_PROMPTS["validate"]
            + f"\n\n[USER REQUEST]\n{ctx.intent}"
            + f"\n\n[WORKFLOW DESIGN]\n{ctx.design}"
            + f"\n\n{ctx.validation_report}"
        )

        for attempt in range(1, self._max_attempts + 1):
            validate_event: asyncio.Event = asyncio.Event()
            validate_data: dict[str, object] = {}

            tools: _ToolList = validation_toolset(lease, validate_event, validate_data)
            text: str = (
                (
                    f"The generated workflow is at {report.path or ctx.generated_path}. "
                    f"Deterministic validation says: {report.result}. "
                    "Decide with approve_workflow() or reject_workflow()."
                )
                if attempt == 1
                else PHASE_REMINDERS["validate"]
            )

            try:
                await self._run_turn(
                    text,
                    tools=tools,
                    mode=mode,
                    system_prompt=system_prompt,
                    max_turns=self._max_phase_turns,
                    ctx=ctx,
                    phase_name="validate",
                    model_override=self._phase_model("validate"),
                )
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except Exception as exc:
                ctx.fail_reason = f"{type(exc).__name__}: {exc}"
                log.error("_validate turn error on attempt %d: %s", attempt, exc)
                return CreateWorkflowState.FAILED

            if not validate_event.is_set():
                continue

            action: Literal["approve", "reject"] = (
                "approve" if validate_data.get("action") == "approve" else "reject"
            )

            if decide(verdict, action) == "approve":
                summary = validate_data.get("summary", "")
                ctx.validation_summary = summary if isinstance(summary, str) else ""
                ctx.rejection_reason = ""
                raw_categories = ctx.validation_evidence.get("categories", {})
                validation_categories = (
                    {str(key): str(value) for key, value in raw_categories.items()}
                    if isinstance(raw_categories, dict)
                    else {}
                )
                return await self._stage_approved_package(ctx, validation_categories)

            if action == "approve":
                # Ground truth wins: the agent approved a file that does not load.
                reason = (
                    "Deterministic validation failed, so the approval was overridden. "
                    + " ".join(report.errors)
                )
                log.warning("create_workflow: approval overridden by failing validation")
            else:
                raw_reason = validate_data.get("reason", "")
                reason = raw_reason if isinstance(raw_reason, str) else ""
                if not report.ok:
                    reason = f"{reason} {' '.join(report.errors)}".strip()

            return self._route_repair(ctx, reason)

        ctx.fail_reason = (
            f"Validation phase exhausted {self._max_attempts} attempts without calling "
            "approve_workflow() or reject_workflow()."
        )
        return CreateWorkflowState.FAILED

    async def _stage_approved_package(
        self,
        ctx: CreateWorkflowContext,
        validation_categories: dict[str, str],
    ) -> CreateWorkflowState:
        """Seal the approved candidate for the session-owned publish step."""
        from agenthicc.plugins.authored_types import PublishedArtifact
        from agenthicc.workflows.create_workflow.authoring import (
            AuthoringError,
            scan_package,
            validated_package_digest,
        )

        lease = ctx.authoring_lease
        manifest = ctx.package_manifest
        raw_fingerprint = ctx.validation_evidence.get("package_fingerprint")
        evidence_id = ctx.validation_evidence.get("evidence_id")
        if (
            lease is None
            or manifest is None
            or not isinstance(raw_fingerprint, str)
            or raw_fingerprint != manifest.fingerprint
            or not isinstance(evidence_id, str)
            or not evidence_id
            or not ctx.validation_summary
        ):
            ctx.fail_reason = (
                "Validation approval is not bound to a complete canonical package manifest."
            )
            return CreateWorkflowState.FAILED
        try:
            current = await asyncio.to_thread(scan_package, lease)
        except (AuthoringError, OSError, ValueError) as exc:
            ctx.fail_reason = f"Cannot stage canonical workflow: {type(exc).__name__}: {exc}"
            return CreateWorkflowState.FAILED

        if current.fingerprint != raw_fingerprint:
            return self._revalidate_changed_package(ctx, current)

        try:
            digest = await asyncio.to_thread(validated_package_digest, lease, manifest)
            path = self._target_path(ctx.workflow_name)
            artifact = PublishedArtifact(
                "workflow",
                ctx.workflow_name,
                tuple(f"{path}/{item.path}" for item in manifest.files),
                digest,
                "staged",
                validation=(
                    "static_only"
                    if ctx.validation_evidence.get("validation") == "static_only"
                    else "passed"
                ),
                supersedes=ctx.previous_authored_digest,
            )
        except (AuthoringError, OSError, ValueError) as exc:
            ctx.fail_reason = f"Validated workflow staging failed: {type(exc).__name__}: {exc}"
            return CreateWorkflowState.FAILED

        ctx.generated_path = lease.target_path
        ctx.publication = {
            "status": "staged",
            "path": path,
            "target_path": lease.target_path,
            "package_fingerprint": manifest.fingerprint,
            "package_manifest": manifest.to_dict(),
            "validation_evidence_id": evidence_id,
            "artifact": artifact.to_dict(),
            "session_id": self._cfg.conversation_id,
            "model": self._phase_model("validate") or self._model_id,
            "catalog_snapshot": dict(ctx.authoring_snapshot),
            "catalog_snapshot_id": str(ctx.authoring_snapshot.get("snapshot_id", "")),
            "catalog_version": str(ctx.authoring_snapshot.get("catalog_version", "")),
            "validation_categories": validation_categories,
            "accepted_warnings": self._accepted_warnings(ctx),
        }
        validation_artifact = ctx.artifacts.get("validate")
        if validation_artifact is not None:
            validation_artifact.metadata["publication"] = dict(ctx.publication)
        handle = self._cfg.workflow_handle
        if handle is not None:
            handle.attach_context(ctx)
            handle.save_checkpoint(reason="canonical_validation_approved")
        return CreateWorkflowState.SUMMARIZE

    @staticmethod
    def _accepted_warnings(ctx: CreateWorkflowContext) -> list[str]:
        """The advisory findings the approved package carried (PRD-276), in report order."""
        raw = ctx.validation_evidence.get("warnings", [])
        return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []

    async def _summarize(self, ctx: CreateWorkflowContext) -> CreateWorkflowState:
        """Run a read-only summary turn, returning FAILED if that turn errors."""
        self._set_phase("summarize", _PHASE_INDEX["summarize"], ctx)
        ctx.command_outcomes.clear()

        text: str = (
            f"Request: {ctx.intent}\n\n"
            f"Candidate workflow: {ctx.workflow_name or '(unnamed)'}\n"
            f"Directory: {ctx.generated_path or '(unknown)'}\n"
            f"What was generated: {ctx.generation_summary or '(see conversation)'}\n"
            f"Validation verdict: {ctx.validation_summary or 'approved'}"
        )
        accepted = self._accepted_warnings(ctx)
        if accepted:
            text += (
                f"\n\nWarnings accepted at publication ({len(accepted)}); list every one in "
                "your summary so the user sees what was accepted:\n"
                + "\n".join(f"- {warning}" for warning in accepted)
            )
        try:
            mode = self._declared_mode("summarize")
            await self._run_turn(
                text,
                tools=summary_toolset(),
                mode=mode,
                system_prompt=PHASE_PROMPTS["summarize"] + f"\n\n[USER REQUEST]\n{ctx.intent}",
                max_turns=min(4, self._max_phase_turns),
                ctx=ctx,
                phase_name="summarize",
                model_override=self._phase_model("summarize"),
            )
        except (asyncio.CancelledError, KeyboardInterrupt):
            raise
        except Exception as exc:
            log.error("_summarize error: %s", exc)
            ctx.fail_reason = f"{type(exc).__name__}: {exc}"
            return CreateWorkflowState.FAILED

        ctx.add_artifact(
            PhaseArtifact(
                phase="summarize",
                kind="summary",
                content=ctx.validation_summary or ctx.generation_summary,
                metadata={
                    "workflow_name": ctx.workflow_name,
                    "path": ctx.generated_path,
                    "publication": dict(ctx.publication),
                    "accepted_warnings": self._accepted_warnings(ctx),
                    "repair_count": ctx.repair_budget.used,
                },
            )
        )
        return CreateWorkflowState.COMPLETE

    # ── phase helpers ─────────────────────────────────────────────────────────

    async def _finalize_unsuccessful_run(
        self, ctx: CreateWorkflowContext
    ) -> Literal["failed", "paused"]:
        handle = self._cfg.workflow_handle
        if handle is not None and not ctx.repair_exhausted:
            from agenthicc.runners.workflow_handle import classify_workflow_failure

            failure = ctx.fail_reason or "create_workflow phase failed"
            checkpoint = handle.finalize_failure(
                failure, kind=classify_workflow_failure(failure).kind
            )
            if checkpoint is not None:
                return "paused"

        if ctx.authoring_lease is not None:
            from agenthicc.workflows.create_workflow.authoring import restore_authoring

            await asyncio.to_thread(restore_authoring, ctx.authoring_lease)
        if handle is not None and ctx.repair_exhausted:
            handle.failure_kind = "repair_budget_exhausted"
            handle.mark_terminal("failed", error="Authoring repair budget exhausted")
            if handle.checkpoint_supported:
                handle.save_checkpoint(reason="repair_budget_exhausted")
        return "failed"

    def _revalidate_changed_package(
        self, ctx: CreateWorkflowContext, manifest: PackageManifest
    ) -> CreateWorkflowState:
        """Discard an approval tied to different bytes and validate the new candidate."""
        ctx.package_manifest = manifest
        ctx.validation_evidence.clear()
        ctx.artifacts.pop("validate", None)
        next_state = self._route_repair(ctx, "Workflow package changed after validation approval.")
        if next_state is CreateWorkflowState.FAILED:
            return next_state
        return CreateWorkflowState.VALIDATE

    def _route_repair(self, ctx: CreateWorkflowContext, reason: str) -> CreateWorkflowState:
        """Send the run back to GENERATE, or FAIL when the repair budget is spent."""
        ctx.rejection_reason = reason.strip()
        ctx.validation_summary = ""
        ctx.publication.clear()
        try:
            ctx.repair_budget = ctx.repair_budget.charge()
        except RepairBudgetExhausted as exc:
            ctx.repair_exhausted = True
            ctx.fail_reason = (
                f"{exc}. {ctx.rejection_reason}\n{ctx.validation_report}\n"
                "Review the candidate and start a new authoring run."
            )
            return CreateWorkflowState.FAILED
        return CreateWorkflowState.GENERATE

    def _workspace_root(self) -> Path:
        """Return the directory generated workflow files must live inside."""
        scope = self._cfg.workspace_scope
        return scope.primary_root if scope is not None else Path.cwd()

    def _target_path(self, workflow_name: str) -> str:
        """Return the conventional project-local path for *workflow_name*."""
        return f"{WORKFLOW_DIR}/{workflow_name or 'my_workflow'}"

    def _phase_model(self, phase_name: str) -> str:
        """Return the model override for *phase_name*, or '' for the global default.

        Priority: ``WorkflowParams.model_for_phase()`` (TOML/CLI) → the static
        class attribute → empty string.
        """
        if self._cfg.params is not None:
            configured = self._cfg.params.model_for_phase(phase_name, "")
            if configured:
                return configured
        attr = _PHASE_MODEL_ATTR.get(phase_name, "")
        if not attr:
            return ""
        value = getattr(self, attr, "")
        return value if isinstance(value, str) else ""

    def _authoring_snapshot(
        self,
        *,
        phase_name: str,
        phase_role: str,
        phase_capabilities: Iterable[object] | None = None,
        tools: _ToolList,
        active_mode: RuntimeMode | None = None,
    ) -> AuthoringSnapshot:
        """Return the cached effective catalog for one authoring turn."""
        return self._authoring_snapshot_cache.get_or_build(
            self._cfg,
            phase_name=phase_name,
            phase_role=phase_role,
            phase_capabilities=phase_capabilities,
            tools=tools,
            active_mode=active_mode,
        )

    def _with_session_tools(
        self,
        tools: _ToolList,
        *,
        phase_name: str,
        mode: str | None,
    ) -> _ToolList:
        """Return *tools* plus the two tools that report their effective snapshot.

        The snapshot is built from the phase's complete list, so the session
        tools can only be made after it; ``_run_turn`` rebuilds the turn-level
        snapshot with them included.
        """
        snapshot = self._authoring_snapshot(
            phase_name=phase_name,
            phase_role="auto",
            tools=tools,
            active_mode=self._phase_mode(mode),
        )
        return [*tools, *make_session_tools(snapshot)]

    def _set_phase(self, phase_name: str, phase_index: int, ctx: CreateWorkflowContext) -> None:
        """Update all workflow TUI state for the current phase in one call."""
        ctx.state = CreateWorkflowState[phase_name.upper()]
        ctx.phase_iteration += 1
        ctx.phase_attempts[phase_name] = ctx.phase_attempts.get(phase_name, 0) + 1
        publish_phase_annotation(
            self._cfg,
            PhaseAnnotation(
                workflow_name=self.workflow_name,
                phase_name=phase_name,
                phase_index=phase_index,
                total_phases=self.total_phases,
                run_id=ctx.run_id,
                intent=ctx.intent,
                model_id=self._phase_model(phase_name) or self._model_id,
                phase_iteration=ctx.phase_iteration,
                phase_attempt=ctx.phase_attempts[phase_name],
                plan_version=ctx.plan_version,
            ),
            ctx,
        )

    def _checkpoint_boundary(
        self,
        ctx: CreateWorkflowContext,
        completed_phase: str,
        next_state: CreateWorkflowState,
    ) -> None:
        """Commit one phase result before the outer loop advances."""
        next_phase = None if next_state.is_terminal else next_state.name.lower()
        next_index = (
            _PHASE_INDEX.get(next_phase, _PHASE_INDEX.get(completed_phase, 0))
            if next_phase is not None
            else _PHASE_INDEX.get(completed_phase, 0)
        )
        outcome = "failed" if next_state is CreateWorkflowState.FAILED else "completed"
        if next_state.is_terminal and next_state is not CreateWorkflowState.FAILED:
            outcome = "terminal"
        elif ctx.rejection_reason and next_state in {
            CreateWorkflowState.GENERATE,
            CreateWorkflowState.VALIDATE,
        }:
            outcome = "rejected"
        existing = ctx.last_boundary
        boundary_key = "|".join(
            (
                completed_phase[:128],
                next_phase[:128] if next_phase is not None else "",
                str(next_index),
                str(ctx.phase_iteration),
                outcome,
            )
        )
        if existing.get("boundary_key") == boundary_key and existing.get("durable") is True:
            return
        ctx.last_boundary = {
            "completed_phase": completed_phase,
            "next_state": next_state.name,
            "next_phase": next_phase,
            "outcome": outcome,
            "phase_iteration": ctx.phase_iteration,
            "boundary_key": boundary_key,
            "durable": False,
        }
        if completed_phase not in ctx.completed_phases:
            ctx.completed_phases.append(completed_phase)
        ctx.phase_history.append(dict(ctx.last_boundary))
        checkpoint_phase_boundary(
            self._cfg,
            ctx,
            completed_phase=completed_phase,
            next_phase=next_phase,
            phase_index=next_index,
            phase_iteration=ctx.phase_iteration,
            outcome=outcome,
        )

    # ── turn helpers ──────────────────────────────────────────────────────────

    async def _run_turn(
        self,
        text: str,
        *,
        tools: _ToolList,
        mode: str | None,
        system_prompt: str,
        max_turns: int,
        ctx: CreateWorkflowContext,
        phase_name: str = "",
        model_override: str = "",
    ) -> None:
        """Run one agent turn, optionally switching mode for its duration.

        When *model_override* is non-empty a modified copy of ``exec_cfg`` is built
        with ``model=model_override`` so the per-phase model is picked up.
        """
        from agenthicc.runners.agent_turn import _run_agent_turn
        from agenthicc.workflows.plugin import phase_transition_instruction
        from agenthicc.runners.prompt_contract import build_workflow_prompt_contract
        from agenthicc.tools.base import tool_name
        from agenthicc.tools.capabilities import ToolCapability, get_tool_capabilities

        original_mode = self._cfg.app_state.active_mode()
        if mode is not None and self._mode_manager is not None:
            # A phase override is executable configuration: never fall back to
            # the caller's mode when the declaration is unknown or internal.
            override_name = self._mode_manager.resolve_name(mode)
            self._mode_manager.set_by_name(override_name)

        _base_exec = self._cfg.cfg.execution
        exec_cfg = (
            dataclasses.replace(_base_exec, model=model_override)
            if model_override and dataclasses.is_dataclass(_base_exec)
            else _base_exec
        )

        if self._cfg.approval_svc is not None and ctx.shared_memory is not None:
            ctx.shared_memory.ensure_valid()

        from agenthicc.background.terminals import (
            reset_current_terminal_wait_policy,
            set_current_terminal_wait_policy,
        )

        policy = self._cfg.terminal_wait_policies.get(phase_name, "foreground")
        policy_token = set_current_terminal_wait_policy(policy)
        try:
            stable_tools: _ToolList = []
            phase_tools: _ToolList = []
            for tool in tools:
                is_transition = ToolCapability.CONTROL in get_tool_capabilities(tool)
                (phase_tools if is_transition else stable_tools).append(tool)
            from agenthicc.workflows.create_workflow.definition import CreateWorkflow

            phase_spec = next(
                (spec for spec in CreateWorkflow.phases if spec.name == phase_name),
                None,
            )
            phase_role = phase_spec.agent_type if phase_spec is not None else "auto"
            phase_capabilities = (
                phase_spec.resolved_allowed_caps if phase_spec is not None else None
            )

            snapshot = self._authoring_snapshot(
                phase_name=phase_name,
                phase_role=phase_role,
                phase_capabilities=phase_capabilities,
                tools=tools,
            )
            ctx.authoring_snapshot = snapshot.checkpoint_reference()
            ctx.selected_tools = [entry.name for entry in snapshot.tools if entry.available]
            ctx.dependency_summary = {
                "browser": dict(snapshot.browser),
                "mcp": [dict(item) for item in snapshot.mcp],
                "unavailable_optional": [dict(item) for item in snapshot.unavailable],
            }
            dynamic_prompt = (
                f"{system_prompt}\n\n"
                f"{snapshot.render()}\n\n"
                f"{phase_transition_instruction(tools, phase_name=phase_name)}"
            )
            prompt_contract = build_workflow_prompt_contract(
                workflow_name="create_workflow",
                stable_system_prefix=CACHE_CONTRACT,
                phase_prompt=dynamic_prompt,
                stable_tools=stable_tools,
                phase_tools=phase_tools,
                execution=exec_cfg,
            )
            diagnostic = prompt_contract.diagnostics()
            diagnostic["regions"] = [
                "stable_system_prefix",
                "dynamic_context",
                "stable_tools",
                "phase_tools",
            ]
            diagnostic["authoring_snapshot_id"] = snapshot.snapshot_id
            diagnostic["authoring_catalog_version"] = snapshot.catalog_version
            ctx.cache_diagnostic = diagnostic
            record_contract = getattr(self._cfg.workflow_handle, "record_prompt_contract", None)
            if callable(record_contract):
                record_contract(prompt_contract)
            await _run_agent_turn(
                text,
                runner=self._cfg.agent_runner,
                processor=self._cfg.processor,
                session_memory=ctx.shared_memory,
                conversation_id=self._cfg.conversation_id,
                max_agent_turns=max_turns,
                conv_store=self._cfg.conv_store,
                app_state=self._cfg.app_state,
                exec_cfg=exec_cfg,
                skills=self._cfg.skills,
                skill_permissions=self._cfg.cfg.agents.skill_permissions_for("auto"),
                mention_cache=self._cfg.mention_cache,
                extra_tools=tools,
                tool_surface_generation=self._cfg.tool_surface.current().generation,
                allowed_tool_names=frozenset(tool_name(item) for item in tools),
                mcp_registry=self._cfg.mcp_registry,
                subagent_registry=self._cfg.subagent_registry,
                instructions=self._cfg.cfg.instructions,
                active_agent="auto",
                completed_turns=self._cfg.completed_turns,
                approval_svc=self._cfg.approval_svc,
                workspace_access=self._cfg.workspace_access,
                output_collector=[],
                command_outcomes=ctx.command_outcomes,
                system_prompt_suffix=dynamic_prompt,
                prompt_contract=prompt_contract,
                memory_router=self._cfg.memory_router,
                semantic_index=self._cfg.semantic_index,
                next_queued_message=self._cfg.next_queued_message,
                usage_ledger=self._cfg.usage_ledger,
                browser_manager=self._cfg.browser_manager,
            )
        finally:
            reset_current_terminal_wait_policy(policy_token)
            if mode is not None and self._mode_manager is not None:
                self._mode_manager.restore(original_mode)

    @staticmethod
    def _declared_mode(phase_name: str) -> str | None:
        """Return the mode override ``CreateWorkflow`` declares for *phase_name*."""
        from agenthicc.workflows.create_workflow.definition import CreateWorkflow

        spec = next((spec for spec in CreateWorkflow.phases if spec.name == phase_name), None)
        if spec is None:
            raise KeyError(f"create_workflow declares no phase named {phase_name!r}")
        return spec.mode_override

    def _phase_mode(self, mode: str | None) -> RuntimeMode:
        """Return the mode a phase declaring override *mode* runs under."""
        from agenthicc.tui.runtime.mode_manager import phase_mode

        return phase_mode(self._cfg.app_state.active_mode(), self._mode_manager, mode)

    def _base_tools(self, mode: str | None = None) -> _ToolList:
        """Return the project tools a phase running under *mode* may use.

        *mode* is the phase's mode override, as passed to ``_run_turn``;
        ``None`` means the active mode.  The override is resolved, not
        activated, so building a bundle never publishes a mode change.
        """
        from agenthicc.tools.capabilities import get_tool_capabilities
        from agenthicc.tools.cloakbrowser import is_browser_tool
        from agenthicc.workflows.memory_tools import make_memory_tools

        mode_blocked = self._phase_mode(mode).blocked_capabilities
        all_tools: _ToolList = list(self._cfg.extension_tools())
        if self._cfg.mcp_registry is not None:
            try:
                all_tools = all_tools + list(self._cfg.mcp_registry.all_tools())
            except Exception:  # noqa: BLE001
                pass

        filtered: _ToolList = [
            tool
            for tool in all_tools
            if not is_browser_tool(tool) and not (get_tool_capabilities(tool) & mode_blocked)
        ]
        # Memory tools carry no capability restrictions — always available.
        filtered = filtered + make_memory_tools(self._cfg.memory_router, self._cfg.semantic_index)
        return filtered
