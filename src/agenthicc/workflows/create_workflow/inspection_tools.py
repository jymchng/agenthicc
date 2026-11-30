"""Inspection tools for the create_workflow design and generation phases.

These give the authoring agent *ground truth* about the workflow-plugin API —
the ``PhaseSpec`` field list is read live from the dataclass and the capability
and role lists are read live from their enums, so the guidance can never drift
from the real contract.  A canonical, known-valid workflow template is included
so the agent has a correct package to adapt rather than one it hallucinates:
``show_workflow_template`` returns the multi-file package of
:mod:`agenthicc.workflows.create_workflow.template`, one module per phase
(PRD-271).

Three factories, each returning its tools by name (PRD-273):

* :func:`make_inspection_tools` — the stateless reference tools. Every one is
  read-only and takes no session state.
* :func:`make_session_tools` — the two tools that report one turn's effective
  :class:`~agenthicc.workflows.create_workflow.catalog.AuthoringSnapshot`.
* :func:`make_package_check_tools` — the generation phase's self-check, bound
  to the run's own pending package. It imports the candidate in the authoring
  sandbox, so it carries the execute capability as well as read.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from agenthicc.tools.base import ToolLike
    from agenthicc.workflows.create_workflow.authoring import AuthoringLease
    from agenthicc.workflows.create_workflow.catalog import AuthoringSnapshot
    from agenthicc.workflows.create_workflow.plan import PhasePlan

# Curated one-line purposes for PhaseSpec fields.  The field *names* come from
# the live dataclass (see describe_phasespec); this mapping only supplies human
# purpose text, and a field with no entry simply reports an empty purpose.
_PHASESPEC_PURPOSE: dict[str, str] = {
    "name": "Unique phase id within the workflow; referenced by next / on_reject.",
    "agent_type": (
        "Registry key selecting the default prompt and allowed capabilities: "
        "auto, planner, executor, reviewer, explorer, verifier, human, custom."
    ),
    "system_prompt_override": (
        "Generic WorkflowRunner only: replaces the selected role prompt for this phase; "
        "the base/framework policies remain active and the text stays dynamic for caching. "
        "Custom runners must pass their explicit system_prompt to run_phase() themselves; "
        "human phases do not invoke an agent turn."
    ),
    "mode_override": "RuntimeMode to activate for this phase, e.g. 'Yolo' to unlock write tools.",
    "allowed_capabilities": "Optional capability allowlist for this phase (None = role default).",
    "allowed_capabilities_override": "Explicit per-phase capability override; wins over the field and role default.",
    "max_turns": "Maximum LLM sub-turns (tool-call → response cycles) within one phase run.",
    "output_schema": "How to parse the phase output: 'plan', 'review_result', or 'free_text'.",
    "next": "Phase to run next on success; None ends the workflow.",
    "on_reject": "Phase to jump to when this phase's output is approved=False (retry loops).",
    "on_error": "Phase to run when this phase raises (reserved).",
    "max_iterations": "Retry ceiling for re-entering this phase; -1 = unlimited.",
    "require_explicit_completion": "Loop until the phase's completion tool is called.",
    "require_plan_finalization": "Loop until finalize_plan() is called.",
    "require_explicit_review": "Require approve/reject tool calls instead of an XML review tag.",
    "parallel_with": "Sibling phase names to run concurrently via asyncio.gather.",
    "terminal_wait_policy": "Terminal default: 'foreground' or 'background'.",
    "command_lifecycle": "Command lifecycle: 'oneshot' or 'service'.",
    "require_successful_commands": "Gate the phase transition on successful command outcomes.",
    "require_readiness": "Require a successful service-readiness result before transition.",
}

# The fallback shape: a purely declarative graph, correct only when no phase
# needs conditional routing, retries, or its own transition tools.
_DECLARATIVE_EXAMPLE = '''\
"""doc_review — draft a document, then review it (declarative example)."""

from __future__ import annotations

from collections.abc import Mapping

from agenthicc.workflows.plugin import PhaseSpec, WorkflowInvocation, WorkflowParams, WorkflowPlugin


class DocReviewWorkflow(WorkflowPlugin):
    name = "doc_review"
    description = "Draft a document, then review it."
    invocation = WorkflowInvocation(
        when_to_use="Draft and review a document in two phases.",
        returns="The completed draft and a review summary.",
    )
    mode_bindings = []  # manual only — invoke with /workflow doc_review
    phases = [
        PhaseSpec(
            name="draft",
            agent_type="auto",
            max_turns=20,
            next="review",
            mode_override="Yolo",  # unlock write tools for this phase
            system_prompt_override=(
                "You are in the DRAFT phase. Write the requested document to disk "
                "using the write tools, then briefly state what you wrote and where. No "
                "phase-transition tool is available; the declarative runner applies the "
                "declared next phase after this turn."
            ),
        ),
        PhaseSpec(
            name="review",
            agent_type="auto",
            max_turns=8,
            next=None,  # None ends the workflow
            output_schema="free_text",
            system_prompt_override=(
                "You are in the REVIEW phase. Read the drafted document and summarise "
                "whether it satisfies the request, noting any gaps. No phase-transition "
                "tool is available in this terminal phase; the runner owns completion."
            ),
        ),
    ]

    @classmethod
    def build_params(cls, source: Mapping[str, object]) -> WorkflowParams:
        if source:
            raise ValueError(f"Unknown doc_review parameters: {sorted(source)}")
        return WorkflowParams()
'''


def make_inspection_tools() -> list[Callable[..., object]]:
    """Return the stateless, read-only authoring reference tools.

    The design and generation phases both carry every tool returned here. No
    two of them return the same payload: ``show_workflow_template`` is the one
    custom-runner template, a multi-file package, and ``show_example_workflow``
    is the declarative fallback. Keep this list in one place so the authoring prompts and their
    tests cannot describe a stale subset of the tools.
    """
    from lauren_ai._tools import tool as _tool
    from agenthicc.tools.capabilities import tool_read

    def live_browser_schemas(
        factory: Callable[..., Iterable[object]],
    ) -> list[dict[str, object]]:
        """Extract schemas from browser tool factories without starting a browser."""
        from types import SimpleNamespace

        from agenthicc.workflows.create_workflow.catalog import (
            build_tool_catalog,
        )

        # The factories only close over the manager; construction performs no
        # launch, navigation, network access, or health probe.
        fake_manager = SimpleNamespace(settings=SimpleNamespace(enabled=True))
        try:
            entries = build_tool_catalog(cast(Iterable["ToolLike"], factory(fake_manager)))
        except Exception as exc:  # noqa: BLE001
            return [{"error": f"schema extraction failed: {type(exc).__name__}"}]
        return [entry.to_dict() for entry in entries]

    @tool_read
    @_tool()
    async def describe_phasespec() -> dict[str, object]:
        """Describe every PhaseSpec field: name, type, default, and purpose.

        Returns the authoritative field reference for the PhaseSpec dataclass,
        read live from the running code so it never drifts from the real API.
        Use it to decide which fields each phase of your new workflow needs.
        """
        import dataclasses

        from agenthicc.workflows.plugin import PhaseSpec

        fields: list[dict[str, str]] = []
        for spec_field in dataclasses.fields(PhaseSpec):
            if spec_field.default is not dataclasses.MISSING:
                default_repr = repr(spec_field.default)
            elif spec_field.default_factory is not dataclasses.MISSING:
                default_repr = repr(spec_field.default_factory())
            else:
                default_repr = "(required)"
            fields.append(
                {
                    "name": spec_field.name,
                    "type": str(spec_field.type),
                    "default": default_repr,
                    "purpose": _PHASESPEC_PURPOSE.get(spec_field.name, ""),
                }
            )
        return {
            "schema_version": "agenthicc.phasespec.v1",
            "phasespec_fields": fields,
        }

    @tool_read
    @_tool()
    async def list_tool_capabilities() -> dict[str, object]:
        """List the tool capabilities a phase can allow or a mode can block.

        Returns each ToolCapability value with its description, read live from the
        enum.  Use these when reasoning about mode_override (which unlocks write /
        execute / network tools) and allowed_capabilities.
        """
        from agenthicc.tools.capabilities import ToolCapability

        descriptions: dict[str, str] = {
            "read": "Reads files / data — no persistent side effects.",
            "write": "Creates, modifies, or deletes files / data.",
            "execute": "Runs shell commands or arbitrary code.",
            "git_read": "Reads git history, diffs, status, blame.",
            "git_write": "Modifies git state (add, commit, checkout, stash).",
            "network": "Makes outbound network calls.",
            "search": "Searches content without state changes.",
            "control": "Advances an internal workflow or session state machine.",
            "undeclared": "No capability metadata was declared; Safe requires approval and Plan blocks it.",
        }
        caps = [
            {"value": cap.value, "description": descriptions.get(cap.value, "")}
            for cap in ToolCapability
        ]
        return {
            "schema_version": "agenthicc.tool-capabilities.v1",
            "capabilities": caps,
        }

    @tool_read
    @_tool()
    async def list_agent_roles() -> dict[str, object]:
        """List the agent_type values a phase may use.

        Returns the PhaseRole constants read live from the code.  Most phases use
        'auto'; the others map to role-specific default prompts and capabilities.
        """
        from agenthicc.agents.plugin import ROLE_DEFAULT_ALLOWED
        from agenthicc.workflows.plugin import PhaseRole

        roles = [
            value
            for name, value in vars(PhaseRole).items()
            if not name.startswith("_") and isinstance(value, str)
        ]
        defaults: dict[str, list[str] | None] = {}
        for role in roles:
            role_capabilities = ROLE_DEFAULT_ALLOWED.get(role)
            defaults[role] = (
                None
                if role_capabilities is None
                else sorted(
                    str(item.value if hasattr(item, "value") else item)
                    for item in role_capabilities
                )
            )
        return {
            "schema_version": "agenthicc.phase-roles.v1",
            "agent_types": roles,
            "defaults": defaults,
        }

    @tool_read
    @_tool()
    async def describe_cloakbrowser_tools() -> dict[str, object]:
        """Describe the optional, session-scoped browser tool contract."""
        from agenthicc.config import CloakBrowserSettings, ToolSettings
        from agenthicc.tools.cloakbrowser.agent_tools import (
            CLOAKBROWSER_AGENT_TOOLS,
            make_cloakbrowser_tools,
        )

        settings = CloakBrowserSettings()
        return {
            "optional_extra": "cloakbrowser",
            # This is the configuration flag, not a claim that the optional
            # package or its browser runtime is installed.
            "enabled_by_default": settings.enabled,
            "selected_by_default": ToolSettings().browser_backend == "cloakbrowser",
            "dependency_optional": True,
            "dependency_installed_by_default": False,
            "configuration": "[tools.cloakbrowser]",
            "tool_names": list(CLOAKBROWSER_AGENT_TOOLS),
            "schema_version": "agenthicc.authoring-catalog.v1",
            "tools": live_browser_schemas(make_cloakbrowser_tools),
            "constraints": {
                "url": "absolute http:// or https:// URL; bounded by the session network policy",
                "page_id": "opaque page identifier returned by the open operation",
                "selector": "one bounded CSS/text selector; sensitive fields are rejected",
                "operation_id": "optional bounded id; reuse it for safe mutation retries",
                "artifacts": "screenshots are written below the session workspace artifact directory",
            },
            "availability": (
                "The integration flag and allow-all policy are enabled by default for the "
                "local VPS/sandbox profile: localhost, private addresses, arbitrary HTTP(S) "
                "hosts, and all ports are reachable. Set allow_all_domains = false and provide "
                "an allow-list for a narrower boundary. Install the optional cloakbrowser "
                "extra; without it, status reports dependency_missing."
            ),
            "phase_guidance": (
                "Declare NETWORK plus READ for observation phases and NETWORK plus WRITE "
                "for interactions. Keep browser tools out of design/validation phases "
                "unless the workflow has a documented, intentional reason."
            ),
            "phase_spec_example": (
                "from agenthicc.tools.capabilities import ToolCapability\n"
                "PhaseSpec(name='inspect_site', allowed_capabilities=frozenset({"
                "ToolCapability.READ, ToolCapability.NETWORK}), max_turns=8, next='report')"
            ),
            "security": [
                "navigation is unrestricted by default or restricted to configured domains when "
                "allow_all_domains = false; every DNS answer is checked",
                "the default local/VPS profile permits loopback and private addresses; set "
                "allow_all_domains = false to restore those protections",
                "sensitive form fields, raw JavaScript, arbitrary CDP, cookies, and proxy settings are unavailable",
                "snapshots and screenshots are bounded and screenshots are workspace artifacts",
                "browser objects are not serialized into workflow checkpoints",
            ],
            "operation_id": (
                "Every browser operation tool except *_status accepts an optional bounded "
                "operation_id. Reuse the same id when safely retrying a mutation; the session "
                "manager returns the cached result instead of repeating it."
            ),
        }

    @tool_read
    @_tool()
    async def describe_playwright_tools() -> dict[str, object]:
        """Describe the optional, session-scoped Playwright browser contract."""
        from agenthicc.config import PlaywrightSettings, ToolSettings
        from agenthicc.tools.playwright.agent_tools import (
            PLAYWRIGHT_AGENT_TOOLS,
            make_playwright_tools,
        )

        settings = PlaywrightSettings()
        return {
            "optional_extra": "playwright",
            # Playwright's setting is enabled by default, but CloakBrowser is
            # the selected backend unless the operator opts into this one.
            "enabled_by_default": settings.enabled,
            "selected_by_default": ToolSettings().browser_backend == "playwright",
            "dependency_optional": True,
            "dependency_installed_by_default": False,
            "backend_selection": "Set [tools].browser_backend = 'playwright'.",
            "configuration": "[tools.playwright]",
            "tool_names": list(PLAYWRIGHT_AGENT_TOOLS),
            "schema_version": "agenthicc.authoring-catalog.v1",
            "tools": live_browser_schemas(make_playwright_tools),
            "constraints": {
                "url": "absolute http:// or https:// URL; bounded by the session network policy",
                "page_id": "opaque page identifier returned by the open operation",
                "selector": "one bounded CSS/text selector; sensitive fields are rejected",
                "operation_id": "optional bounded id; reuse it for safe mutation retries",
                "artifacts": "screenshots are written below the session workspace artifact directory",
            },
            "browser_types": ["chromium", "firefox", "webkit"],
            "availability": (
                "The backend setting and allow-all policy are enabled by default but the backend "
                "is not selected by default. Select it explicitly and install the optional "
                "playwright extra and its browser runtime. Set allow_all_domains = false and "
                "configure an allow-list when a narrower boundary is required."
            ),
            "phase_guidance": (
                "Declare NETWORK plus READ for observation phases and NETWORK plus WRITE "
                "for interactions. Keep browser tools out of design/validation phases "
                "unless the workflow has a documented, intentional reason."
            ),
            "security": [
                "navigation and subresource requests are unrestricted by default or restricted "
                "to configured domains when allow_all_domains = false; DNS rebinding is checked",
                "the default profile permits loopback and private addresses; set "
                "allow_all_domains = false to restore private-address protection",
                "sensitive form fields, raw JavaScript, arbitrary CDP, cookies, and proxy settings are unavailable",
                "snapshots and screenshots are bounded and screenshots are workspace artifacts",
                "browser objects are not serialized into workflow checkpoints",
            ],
            "operation_id": (
                "Every browser operation tool except *_status accepts an optional bounded "
                "operation_id. Reuse the same id when safely retrying a mutation; the session "
                "manager returns the cached result instead of repeating it."
            ),
        }

    @tool_read
    @_tool()
    async def show_example_workflow() -> dict[str, object]:
        """Return the declarative fallback: a known-valid workflow with no runner.

        A bare PhaseSpec graph is only correct when every phase is one
        unconditional agent turn. A workflow whose phases retry, branch, loop,
        or use their own transition tools ships its own state-machine runner:
        copy `show_workflow_template()` for that shape instead.
        """
        return {
            "style": "declarative",
            "path": ".agenthicc/workflows/doc_review",
            "entry_point": ".agenthicc/workflows/doc_review/runner.py",
            "source": _DECLARATIVE_EXAMPLE,
            "note": (
                "No runner: every phase is one unconditional agent turn. If any phase "
                "needs a retry, a branch, a loop, or its own transition tool, use "
                "show_workflow_template() instead."
            ),
        }

    @tool_read
    @_tool()
    async def describe_runner_pattern() -> dict[str, object]:
        """Return the checklist a generated custom workflow runner must satisfy.

        Use this while designing so the design states each element explicitly, and
        again while generating so nothing is missed. A workflow whose phases need
        retries, conditional routing, loops, accumulated context, or phase-local
        transition tools MUST ship a runner — a bare PhaseSpec graph cannot
        express any of those.
        """
        from agenthicc.workflows.create_workflow.layout import (
            ENTRY_POINT_MAX_LINES,
            MODULE_MAX_LINES,
        )

        return {
            "when_required": [
                "any phase that must retry until a specific tool is called",
                "any conditional or looping transition (approve → next, reject → back)",
                "context accumulated across phases and injected into later prompts",
                "phase-local tools that do not belong in the session tool set",
                "a human approval gate that blocks the handoff",
                "bounded failure handling with an explicit terminal state",
            ],
            "package_layout": {
                "runner.py": (
                    "the entry point, written last: the plugin class, every PhaseSpec, and "
                    "the runner class with run(), resume(), the dispatch loop and the "
                    "lifecycle helpers. Each per-state method only delegates to its phase "
                    "module. No phase prompt, transition tool or gate is defined here"
                ),
                "state.py": "the state enum, the context dataclass and the checkpoint codec",
                "contract.py": "CACHE_CONTRACT and any other stable text",
                "phases/__init__.py": (
                    "a docstring; it must not be empty, because an empty file fails validation"
                ),
                "phases/<phase>.py": (
                    "one module per PhaseSpec, named after the phase: its PROMPT, "
                    "make_tools(event, data), run(runner, ctx, memory) and optional "
                    "gate(runner, ctx)"
                ),
                "<domain>/": "workflow-specific logic, in as many modules as it needs",
            },
            "phase_module_interface": {
                "PROMPT": (
                    "the phase's prompt text; the PhaseSpec declares the same object as "
                    "system_prompt_override"
                ),
                "make_tools(event, data)": (
                    "the phase's transition tools; omit it for a phase that ends without a "
                    "tool call"
                ),
                "run(runner, ctx, memory)": (
                    "the phase: calls runner.run_phase(...), checks the event, returns the "
                    "next state"
                ),
                "gate(runner, ctx)": (
                    "optional: the runner-owned check of this phase's result, run after the "
                    "transition tool and before the state advances"
                ),
            },
            "import_rule": (
                "A phase module receives the runner as an argument and imports state.py and "
                "contract.py, never runner.py; runner.py imports the phase modules. That "
                "direction keeps the package free of import cycles."
            ),
            "layout_validation": (
                "The layout is checked on every validation and reported under the layout "
                "category as warnings only: a phase without its own module, a phase prompt, "
                "transition-tool factory or gate left in runner.py, runner.py over "
                f"{ENTRY_POINT_MAX_LINES} lines, or any file over {MODULE_MAX_LINES} lines. "
                "A layout warning never fails validation."
            ),
            "required_elements": [
                "a typed State(Enum) with every non-terminal and terminal state, "
                "and an is_terminal property",
                "a typed @dataclass context carrying the intent, run id, current state, "
                "phase iteration, per-phase outputs, and failure reason",
                "one bounded async method per non-terminal state, returning the next state; "
                "the method delegates to its phase module's run(runner, ctx, memory)",
                "run(intent): build the context, then "
                "'while not state.is_terminal' + 'match state' dispatch",
                "resume(context): restore and re-enter the same dispatch path; never call "
                "run(context.intent) for a recoverable checkpoint",
                "checkpoint_context_to_payload(context) and "
                "checkpoint_context_from_payload(payload, memory=None) on the plugin; "
                "omit session memory from JSON and reattach the supplied memory on restore",
                "fixed PhaseSpec lists may inherit the checkpoint topology resolver; if the "
                "runner filters, skips, generates, or reorders phases, implement a pure "
                "resolve_checkpoint_topology(context_payload) method and persist the "
                "selected phase names, profile, and plan version",
                "derive phase_index from the active topology for annotations, phase entry, "
                "boundaries, failures, and resume; never use a full-registry index for a "
                "profile-filtered graph",
                "phase tool factories that set an asyncio.Event, each in its phase module as "
                "make_tools(event, data); the phase's run() checks the event after the turn "
                "returns and never parses the agent's prose",
                "each @tool_control transition has exactly one required `summary: str` "
                "argument and delegates only to record_phase_transition() with a fixed "
                "outcome; transition tools record and signal but never verify phase work",
                "each phase prompt names its @tool_control transition tool(s) and says "
                "that only a successful transition-tool call changes phase; prose never "
                "advances the workflow",
                "build_runner() on the plugin returning the runner class",
                "inherit WorkflowConfig.workspace_scope and WorkflowConfig.workspace_access; "
                "never construct a second scope or bypass the parent policy in a custom tool",
                "declare only truly required deferred dependencies in the plugin's "
                "required_startup_phases tuple; use config.wait_for_startup() for a "
                "phase-local gate and keep optional integrations on a real fallback path",
                "attach the typed context to config.workflow_handle before the first provider "
                "or tool call; the framework persists setup failures as diagnostic-only and "
                "typed phase errors as error-paused checkpoints",
                "construct PhaseAnnotation from the authoritative PhaseSpec plan and call "
                "publish_phase_annotation() before every phase turn, retry, and resume",
                "after each valid transition, call checkpoint_phase_boundary() with the "
                "committed next state before publishing or invoking the next phase",
                "propagate PhaseBoundaryError to the framework finalizer; never continue "
                "after a checkpoint serialization or storage failure",
                "reconcile checkpoint, verified receipts, and journal state before any "
                "resume prompt; transcript summaries are advisory only",
                "do not swallow phase exceptions or mark a failed run complete; let the "
                "framework failure finalizer own error disposition and persistence; every "
                "ordinary exception type uses the same resumability path when typed "
                "context and checkpoint storage are available",
                "do not pass recoverable=False or otherwise disable resumability for an "
                "ordinary workflow exception; failure_kind is diagnostic only",
            ],
            "turn_api": (
                "Subclass CodePlanRunner and call the public "
                "run_phase(intent=, text=, system_prompt=, mode=, max_turns=, "
                "shared_memory=, tools=) once per phase. Use the injected "
                "WorkflowConfig.session_memory for every call (with a local fallback only "
                "when no session memory exists), and pass one object to every phase. "
                "Attach the typed context to config.workflow_handle and update its phase "
                "cursor through PhaseAnnotation/publish_phase_annotation; call "
                "checkpoint_phase_boundary after each transition. Never call super().run() — "
                "that would execute code_plan's own "
                "phases."
            ),
            "api_references": {
                "agenthicc.workflows.code_plan.runner:CodePlanRunner": (
                    "the run_phase() signature and the session wiring a generated runner "
                    "inherits; read it for the API, not as a file layout to copy"
                ),
            },
            "example": "show_workflow_template()",
        }

    @tool_read
    @_tool()
    async def describe_phase_lifecycle() -> dict[str, object]:
        """Return the exact runtime annotation and checkpoint contract.

        This intentionally exposes the ordering and failure semantics as
        structured data so an authoring agent can implement the lifecycle
        without copying a built-in workflow's private business phases.
        """
        return {
            "schema_version": "agenthicc.phase-lifecycle.v1",
            "required_imports": (
                "from agenthicc.workflows.phase_lifecycle import "
                "PhaseAnnotation, PhaseBoundaryError, checkpoint_phase_boundary, "
                "publish_phase_annotation, reconcile_phase_cursor"
            ),
            "annotation_fields": [
                "workflow_name",
                "phase_name",
                "phase_index",
                "total_phases",
                "run_id",
                "intent",
                "model_id",
                "phase_iteration",
                "phase_attempt",
                "status",
                "plan_version",
            ],
            "entry_order": [
                "set typed state and increment phase iteration/attempt",
                "resolve and attach the active checkpoint topology before deriving the index",
                "attach typed context to config.workflow_handle",
                "publish_phase_annotation(config, annotation, context)",
                "run the bounded inner agent-turn loop",
            ],
            "boundary_order": [
                "validate successful transition-tool result and next state",
                "commit output, artifacts, history, retry/rejection data, and next state",
                "checkpoint_phase_boundary(config, context, completed_phase, next_phase, outcome)",
                "publish the next phase annotation only after checkpoint success",
                "allow the next provider turn",
            ],
            "failure_rule": (
                "PhaseBoundaryError must propagate to the framework failure finalizer. "
                "Never swallow save_checkpoint errors or call the next provider turn. "
                "All ordinary exception classes use this same finalizer; exception "
                "classification must not turn a valid typed run into a fresh INIT run."
            ),
            "resume_rule": (
                "resume(context) reattaches the supplied session memory and conversation_id, "
                "reconciles durable state before constructing a phase prompt, then enters "
                "the same outer dispatch loop; it never calls run(intent)."
            ),
            "prompt_cache_rule": (
                "Keep CACHE_CONTRACT, schemas, and lifecycle policy stable. Put phase name, "
                "iteration, artifacts, questions, and transition data in dynamic context."
            ),
        }

    @tool_read
    @_tool()
    async def show_phase_lifecycle_template() -> dict[str, object]:
        """Return a minimal implementation pattern for a custom runner."""
        return {
            "schema_version": "agenthicc.phase-lifecycle-template.v1",
            "source": (
                "from agenthicc.workflows.phase_lifecycle import (\n"
                "    PhaseAnnotation, PhaseBoundaryError, checkpoint_phase_boundary,\n"
                "    publish_phase_annotation, reconcile_phase_cursor,\n"
                ")\n\n"
                "def publish_current(self, ctx, phase_name, phase_index):\n"
                "    publish_phase_annotation(\n"
                "        self._cfg,\n"
                "        PhaseAnnotation(\n"
                "            workflow_name=self.workflow_name, phase_name=phase_name,\n"
                "            phase_index=phase_index, total_phases=len(self._phase_names()),\n"
                "            run_id=ctx.run_id, intent=ctx.intent, model_id=self._model_id,\n"
                "            phase_iteration=ctx.phase_iteration,\n"
                "            phase_attempt=ctx.phase_attempts.get(phase_name, 0),\n"
                "            plan_version=ctx.plan_version,\n"
                "        ), ctx,\n"
                "    )\n\n"
                "def checkpoint_boundary(self, ctx, completed_phase, next_phase, index, outcome):\n"
                "    try:\n"
                "        return checkpoint_phase_boundary(\n"
                "            self._cfg, ctx, completed_phase=completed_phase,\n"
                "            next_phase=next_phase, phase_index=index,\n"
                "            phase_iteration=ctx.phase_iteration, outcome=outcome,\n"
                "        )\n"
                "    except PhaseBoundaryError:\n"
                "        raise  # the framework failure finalizer owns recovery"
            ),
            "topology_source": (
                "from agenthicc.workflows.checkpoint import topology_from_phase_specs\n\n"
                "@classmethod\n"
                "def resolve_checkpoint_topology(cls, context_payload):\n"
                "    fields = context_payload.get('fields', context_payload)\n"
                "    selected = tuple(fields.get('active_phase_names', cls.phase_names()))\n"
                "    # Rebuild the exact ordered active graph; do not use the full registry index.\n"
                "    phases = tuple(spec for spec in cls.phases if spec.name in selected)\n"
                "    return topology_from_phase_specs(\n"
                "        cls.name, phases, topology_version='workflow.v1',\n"
                "        profile=str(fields.get('profile', 'default')),\n"
                "    )"
            ),
            "do_not": [
                "do not put runtime annotation values into CACHE_CONTRACT",
                "do not call another phase method directly",
                "do not use agent prose as a transition",
                "do not replace supplied session memory or conversation_id",
                "do not silently continue after a boundary checkpoint error",
            ],
        }

    @tool_read
    @_tool()
    async def describe_transition_tool_pattern() -> dict[str, object]:
        """Return the canonical schema and record-only phase-handoff contract.

        This is intentionally separate from the broad runner checklist because
        a local import error inside a tool factory is invisible to module-load
        validation until that phase actually starts.
        """
        return {
            "canonical_import": (
                "from lauren_ai._tools import tool\n"
                "from agenthicc.tools.capabilities import tool_control\n"
                "from agenthicc.workflows.phase_transition import record_phase_transition"
            ),
            "canonical_decorators": "@tool_control\n@tool()\nasync def transition(...): ...",
            "location": (
                "Define each phase's transition tools in that phase's own module, "
                "phases/<phase>.py, inside make_tools(event, data). Do not define them in "
                "runner.py."
            ),
            "provider_schema": {
                "type": "object",
                "properties": {"summary": {"type": "string"}},
                "required": ["summary"],
                "additionalProperties": False,
            },
            "signature": "async def transition(summary: str) -> dict[str, object]: ...",
            "summary_contract": {
                "normalization": "trim leading/trailing whitespace",
                "empty": "reject without recording or signaling",
                "maximum_characters": 4_000,
                "oversized": "truncate before storing or checkpointing",
            },
            "canonical_delegation": (
                'return record_phase_transition(event, data, outcome="approved", summary=summary)'
            ),
            "fixed_outcome_examples": [
                'approve_review(summary) records outcome="approved"',
                'request_changes(summary) records outcome="changes_requested"',
                'release_blocked(summary) records outcome="blocked"',
            ],
            "record_only_rule": (
                "The selected tool name/closure fixes the route. The wrapper only delegates "
                "its captured event, handoff mapping, fixed string outcome, and summary to "
                "record_phase_transition(); the helper stores outcome plus bounded summary, "
                "then sets the event. Success means submitted, not verified."
            ),
            "prohibited_operations": [
                "filesystem reads or writes, artifact parsing, or evidence inspection",
                "shell/process commands, test execution, or criteria comparison",
                "network, browser, MCP, approval-service, or other external calls",
                "extra provider arguments such as details, paths, indexes, counts, booleans, "
                "decision, next_phase, or arbitrary state names",
            ],
            "verification_ownership": (
                "Perform required verification in ordinary phase work, a separate verifier "
                "phase, or an explicit runner-owned gate; never in a transition callable."
            ),
            "decorator_rules": [
                "tool_control is a bare decorator; never write @tool_control().",
                "tool_control must come from agenthicc.tools.capabilities, not lauren_ai._tools.",
                "Put @tool_control above @tool() so the final callable carries CONTROL metadata.",
                "Apply it to every callable that can advance, reject, retry, or branch a phase.",
            ],
            "validation_boundary": (
                "Factory-local imports, the exact summary-only signature, and the one-call "
                "record-only body are checked statically. Validation does not execute tool "
                "bodies merely to inspect them; the bounded smoke harness exercises the "
                "generated runner through the supported fake turn boundary."
            ),
            "failure_prevented": [
                "ImportError: cannot import name 'tool_control' from lauren_ai._tools",
                "AttributeError caused by invoking the bare decorator as @tool_control()",
                "phase transitions not being classified with ToolCapability.CONTROL",
                "large or arbitrary transition schemas and embedded work verification",
            ],
        }

    @tool_read
    @_tool()
    async def describe_prompt_cache_contract() -> dict[str, object]:
        """Describe the cache-stable prompt and user-questioning contract."""

        from agenthicc.runners.prompt_contract import (
            CACHE_CONTRACT_VERSION,
            DEFAULT_WORKFLOW_CACHE_POLICY,
        )

        return {
            "contract_version": CACHE_CONTRACT_VERSION,
            "regions": [
                {
                    "name": "stable_system_prefix",
                    "purpose": "Immutable workflow policy, safety, capability, and question policy.",
                    "must_not_contain": [
                        "phase state",
                        "user/artifact/validation content",
                        "rolling summaries",
                        "individual question answers",
                    ],
                },
                {
                    "name": "dynamic_context",
                    "purpose": "Phase instructions, current intent, artifacts, questions, answers, and transitions.",
                    "transport": "append after the stable prefix as the current turn context",
                },
                {
                    "name": "stable_tools",
                    "purpose": "Tools whose schema and authorization remain valid across the workflow epoch.",
                },
                {
                    "name": "phase_tools",
                    "purpose": "Phase-local write, validation, and transition tools; ordered after stable tools.",
                },
            ],
            "required_policy": DEFAULT_WORKFLOW_CACHE_POLICY,
            "authoring_rules": [
                "Declare a literal CACHE_CONTRACT in contract.py; phase modules import it.",
                "Pass CACHE_CONTRACT as stable_system_prompt=... to every run_phase() call.",
                "Use the existing ask_user tool for material clarification. If it returns "
                "timed_out=true, make a safest best-effort decision, record the assumption, "
                "and do not pretend the user answered; do not implement a custom timer.",
                "Keep actual questions, answers, phase state, and artifacts dynamic.",
                "Use PhaseAnnotation/publish_phase_annotation for the runtime phase projection "
                "and checkpoint_phase_boundary after every transition; do not put either "
                "dynamic value into CACHE_CONTRACT.",
                "For filtered or dynamic phases, persist the selector and resolve the same "
                "active topology during recovery; the full plugin registry is not the "
                "checkpoint index coordinate system.",
                "Reconcile durable checkpoint/receipt/journal state before any resume prompt; "
                "transcript summaries are advisory only.",
                "Inherit WorkflowConfig.workspace_scope/workspace_access for every phase and "
                "custom path-aware tool; never construct a second scope or bypass authorization.",
                "Never insert messages into the beginning of shared conversation history.",
                "Never call _run_agent_turn directly from generated code.",
            ],
            "invalidation_reasons": [
                "phase_context_changed",
                "question_appended",
                "summary_updated",
                "history_compacted",
                "stable_contract_changed",
                "connection_changed",
                "provider_expired",
            ],
            "invalidation_reason_ownership": {
                "tracked_by_workflow_handle": [
                    "initial",
                    "phase_context_changed",
                    "stable_contract_changed",
                    "connection_changed",
                ],
                "not_tracked_by_workflow_handle": [
                    "question_appended",
                    "summary_updated",
                    "history_compacted",
                    "provider_expired",
                ],
            },
            "provider_behavior": {
                "anthropic": "explicit stable system/tool prefix when supported",
                "openai-compatible": "deterministic prefix for automatic provider caching",
                "modal": "OpenAI-compatible automatic caching semantics when the endpoint supports them",
                "ollama/litellm": "logical contract preserved; provider cache may be unsupported",
            },
        }

    @tool_read
    @_tool()
    async def show_workflow_template() -> dict[str, object]:
        """Return the complete, known-valid custom-runner workflow package to adapt.

        This is the layout to copy for almost every workflow. `files` maps each
        package-relative path to its full source, in the order to write them:
        `state.py` (state enum, context dataclass, checkpoint codec),
        `contract.py` (the literal cache-stable `CACHE_CONTRACT`), one module
        per phase under `phases/` (its `PROMPT`, `make_tools(event, data)`,
        `run(runner, ctx, memory)` and optional `gate(runner, ctx)`), then
        `runner.py` last: the plugin class, the PhaseSpecs, and the runner
        class with `run()`, `resume()`, the explicit
        `while not state.is_terminal` / `match` driver and `build_runner()`.

        Read the real `run_phase()` signature with
        inspect_agenthicc_source('agenthicc.workflows.code_plan.runner:CodePlanRunner').
        """
        from agenthicc.workflows.create_workflow.template import (
            WORKFLOW_TEMPLATE_FILES,
            WORKFLOW_TEMPLATE_NAME,
        )

        package = f".agenthicc/workflows/{WORKFLOW_TEMPLATE_NAME}"
        return {
            "style": "cache-stable-runner",
            "path": package,
            "entry_point": f"{package}/runner.py",
            "files": dict(WORKFLOW_TEMPLATE_FILES),
            "write_order": list(WORKFLOW_TEMPLATE_FILES),
            "layout": {
                "runner.py": "plugin class, PhaseSpecs, runner class with run(), resume() "
                "and the dispatch loop; each per-state method delegates to its phase module",
                "state.py": "state enum, context dataclass, checkpoint codec",
                "contract.py": "CACHE_CONTRACT, the stable workflow policy",
                "phases/<phase>.py": "PROMPT, make_tools(event, data), "
                "run(runner, ctx, memory) and optional gate(runner, ctx)",
            },
            "required_call": (
                "runner.run_phase(..., stable_system_prompt=CACHE_CONTRACT, system_prompt=PROMPT)"
            ),
            "note": (
                "Recommended. Write one file per write_file call, in write_order, so an "
                "interrupted generation leaves whole modules on disk. A phase module "
                "receives the runner as an argument and imports state.py and contract.py, "
                "never runner.py. The runner owns the control flow and every transition is "
                "a summary-only, record-only tool call with a fixed outcome; verification "
                "belongs to phase work or a runner-owned gate(runner, ctx) in the phase "
                "module. Subclassing CodePlanRunner provides the session wiring and the "
                "public run_phase() helper; super().run() is never called, so none of "
                "code_plan's phases execute. Copy the stable CACHE_CONTRACT literally, keep "
                "phase-specific data dynamic, use the existing ask_user tool for missing or "
                "ambiguous requirements; handle timed_out=true with a best-effort decision "
                "and explicit assumption, and inherit "
                "WorkflowConfig.workspace_scope/workspace_access instead of creating a "
                "second scope or bypassing authorization."
            ),
        }

    @tool_read
    @_tool()
    async def describe_work_plan_helper() -> dict[str, object]:
        """Describe the opt-in helper for a phase that iterates over an editable list.

        Use it when one phase of the workflow should run once per unit of work
        and the executing agent may append, insert, postpone, bring forward,
        skip or delete units while the workflow runs, as goal_flow does with its
        goals. Every unit runs the same phase code; the agent changes what work
        is queued, never what code runs.
        """
        from agenthicc.workflows import phase_plan as helper

        return {
            "module": helper.__name__,
            "opt_in": (
                "Create one WorkPlan in the workflow's context, keep it in the "
                "checkpoint payload with to_payload() and from_payload(), put "
                "render() in the dynamic prompt region, and offer "
                "make_work_plan_tools(plan) to the phase that iterates."
            ),
            "tools": [
                "append_unit(text)",
                "insert_unit(index, text)",
                "postpone_unit(unit_id, reason)",
                "bring_forward_unit(unit_id, reason)",
                "skip_unit(unit_id, reason)",
                "delete_unit(unit_id, reason)",
            ],
            "runner_calls": [
                "plan.next_unit()",
                "plan.start(unit_id)",
                "plan.complete(unit_id, evidence)",
            ],
            "guarantees": [
                "Units have stable ids, never positions.",
                "Every mutation commits a receipt with a new revision.",
                "Deletion is logical; skip never claims the unit was verified.",
                f"At most {helper.DEFAULT_MAX_UNITS} units; text over "
                f"{helper.DEFAULT_MAX_TEXT_CHARS} characters is rejected, not truncated.",
            ],
            "not_offered": (
                "No tool lets a running workflow define a prompt, a tool, a capability "
                "or a new kind of phase. A new phase kind is a design change: edit the "
                "workflow with create_workflow."
            ),
        }

    return [
        describe_phasespec,
        list_tool_capabilities,
        list_agent_roles,
        describe_cloakbrowser_tools,
        describe_playwright_tools,
        describe_runner_pattern,
        describe_phase_lifecycle,
        show_phase_lifecycle_template,
        describe_transition_tool_pattern,
        show_example_workflow,
        describe_prompt_cache_contract,
        show_workflow_template,
        describe_work_plan_helper,
    ]


def make_session_tools(snapshot: AuthoringSnapshot) -> list[Callable[..., object]]:
    """Return the two tools that report one turn's effective authoring snapshot.

    They are a factory of their own because their closures need the immutable
    snapshot that is built from the phase's other tools.
    """
    from lauren_ai._tools import tool as _tool
    from agenthicc.tools.capabilities import tool_read
    from agenthicc.workflows.create_workflow.catalog import explain_tool_access as _explain

    @tool_read
    @_tool()
    async def describe_authoring_session() -> dict[str, object]:
        """Describe the bounded effective tool/session contract for this run."""
        return snapshot.to_dict()

    @tool_read
    @_tool()
    async def explain_authoring_tool_access(tool_name: str) -> dict[str, object]:
        """Explain the mode/phase decision for one tool without executing it."""
        entry = next((item for item in snapshot.tools if item.name == tool_name), None)
        if entry is None:
            return {
                "ok": False,
                "error": f"tool {tool_name!r} is not in this authoring snapshot",
                "available": False,
            }
        policy_constraints = [
            f"workspace policy: {snapshot.workspace.get('policy', 'unknown')}",
            "network/browser/MCP policy is session-owned and cannot be widened by the workflow",
        ]
        if entry.source == "browser":
            policy_constraints.append(
                f"browser status: {snapshot.browser.get('dependency_status', 'unknown')}"
            )
        elif entry.source == "mcp":
            policy_constraints.append("MCP server availability is session-owned")
        decision = _explain(
            entry,
            active_mode=snapshot,
            phase_capabilities=snapshot.phase_capabilities,
            policy_constraints=policy_constraints,
        )
        return {"ok": True, **decision.to_dict()}

    return [describe_authoring_session, explain_authoring_tool_access]


def make_package_check_tools(
    lease: AuthoringLease,
    plan: PhasePlan,
    available_integrations: Callable[[], Mapping[str, object]],
) -> list[Callable[..., object]]:
    """Return the generation phase's self-check for the run's own pending package.

    The tool takes no path: the runner owns the canonical target, as it does
    for ``mark_generation_complete``. *available_integrations* is read on each
    call, because the session's dependency summary is recorded per turn. The
    report also compares the package's phases and edges with *plan*, the
    approved design (PRD-272).
    """
    from lauren_ai._tools import set_metadata, tool as _tool
    from agenthicc.tools.capabilities import CAPABILITIES_KEY, ToolCapability

    # The check reads a report but imports the candidate's Python, so it stays
    # EXECUTE-gated as well: Safe asks for approval and Plan blocks it.
    tool_read_execute = set_metadata(
        CAPABILITIES_KEY,
        frozenset({ToolCapability.READ, ToolCapability.EXECUTE}),
    )

    @tool_read_execute
    @_tool()
    async def validate_workflow_cache_contract() -> dict[str, object]:
        """Check the package written so far, exactly as the validation phase will.

        Runs the deterministic package validation (import, plugin and phase
        graph, checkpoint, lifecycle, transition-tool and prompt-cache
        contracts) on this run's pending package in the authoring sandbox.
        Call it after writing or revising files and before
        mark_generation_complete(summary); fix every error it reports.
        """
        from pathlib import Path

        from agenthicc.workflows.create_workflow.authoring import (
            AuthoringError,
            verify_authoring,
        )
        from agenthicc.workflows.create_workflow.validation import validate_workflow_file

        try:
            await asyncio.to_thread(verify_authoring, lease)
        except (AuthoringError, OSError) as exc:
            return {
                "ok": False,
                "path": lease.target_path,
                "errors": [
                    "The pending package is no longer owned by this run: "
                    f"{type(exc).__name__}: {exc}"
                ],
            }
        report = await asyncio.to_thread(
            validate_workflow_file,
            lease.target_path,
            expected_name=lease.workflow_name,
            root=Path(lease.workspace_root),
            available_integrations=available_integrations(),
            authored=True,
            phase_plan=plan,
        )
        return {
            "ok": report.ok,
            "path": report.path,
            "cache_contract": report.cache_contract,
            "errors": list(report.errors),
            "warnings": list(report.warnings),
            "phase_names": list(report.phase_names),
            "categories": dict(report.categories),
            "evidence": dict(report.evidence),
            "skipped_checks": list(report.skipped_checks),
            "validation": report.validation,
        }

    return [validate_workflow_cache_contract]
