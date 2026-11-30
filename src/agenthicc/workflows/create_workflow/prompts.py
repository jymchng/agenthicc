"""The one definition of every create_workflow phase prompt (PRD-273).

``CreateWorkflow`` declares these strings as each ``PhaseSpec``'s
``system_prompt_override`` and ``CreateWorkflowRunner`` sends the same objects
to the model, so the prompt a reader of the plugin sees is the prompt the
authoring agent gets. Change a prompt here and nowhere else.

A prompt names only tools its phase carries: the tool lists are built in
:mod:`agenthicc.workflows.create_workflow.toolsets`, and
``tests/unit/test_create_workflow_tool_surface.py`` compares the two.

The design and generation prompts both carry ``_LAYOUT_CONTRACT`` (PRD-271): a
generated workflow keeps ``runner.py`` as its entry point and puts each phase in
a module of its own. No prompt here tells the author to put phases, tools or
prompts in ``runner.py``. The two file-size numbers the contract quotes are the
limits of :mod:`agenthicc.workflows.create_workflow.layout`; this module does
not import them, so that the layout checker loads only when a package is
validated, and ``tests/unit/test_create_workflow_layout.py`` compares the two.

The stable ``CACHE_CONTRACT`` prefix is not a phase prompt and stays in
:mod:`agenthicc.workflows.create_workflow.runner`.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

__all__ = [
    "PHASE_PROMPTS",
    "PHASE_REMINDERS",
    "WORKFLOW_DIR",
]

#: Conventional directory for project-local workflow plugins.
WORKFLOW_DIR: Final[str] = ".agenthicc/workflows"

# The package layout a generated workflow is asked for. One paragraph, used by
# the design and the generation prompt, so the two cannot describe two layouts.
# It names no file tool: the design phase carries none.
_LAYOUT_CONTRACT: str = (
    "PACKAGE LAYOUT: ONE MODULE PER PHASE. runner.py is the entry point and stays small. "
    "It holds the WorkflowPlugin subclass with every PhaseSpec, and the runner class with "
    "run(), resume(), the dispatch loop and the lifecycle helpers. Nothing that belongs to "
    "one phase is defined in it. The package is:\n"
    "  runner.py           plugin class, PhaseSpecs, runner class (the entry point)\n"
    "  state.py            state enum, context dataclass, checkpoint codec functions\n"
    "  contract.py         CACHE_CONTRACT and any other stable text\n"
    "  phases/__init__.py  a docstring (an empty file fails validation)\n"
    "  phases/<phase>.py   one module per phase, named after the phase\n"
    "  <domain>/           workflow-specific logic, in as many modules as it needs\n"
    "Each phase module exports a fixed, small interface: PROMPT (the phase's prompt text); "
    "make_tools(event, data) (its transition tools; omit it for a phase that ends without "
    "a tool call); run(runner, ctx, memory) (the phase itself: it calls "
    "runner.run_phase(...), checks the event, and returns the next state); and optionally "
    "gate(runner, ctx) (the runner-owned verification of this phase's result). The "
    "runner's per-state method only delegates to its phase module, and each PhaseSpec "
    "declares that module's PROMPT as its system_prompt_override, so the declared prompt "
    "is the prompt sent. A phase module receives the runner as an argument and imports "
    "state.py and contract.py, never runner.py; runner.py imports the phase modules. Do "
    "not define a phase prompt, a transition-tool factory, a gate or a phase body in "
    "runner.py. Validation checks this layout every time and reports what it finds as "
    "warnings under the `layout` category, never as errors: a phase with no module of its "
    "own, phase code left in runner.py, runner.py over 600 lines, or any file over 800 "
    "lines."
)

_RUNNER_GUIDE: str = (
    "GIVE THE WORKFLOW ITS OWN STATE-MACHINE RUNNER. This is the default and strongly "
    "preferred shape: it is the only one that can express retries, branches, loops, "
    "accumulated context, or phase-local transition tools. The runner is the package "
    "described above, not one file.\n"
    "A custom runner contains:\n"
    "  1. a typed State(Enum) with every non-terminal and terminal state, plus an "
    "is_terminal property, in state.py\n"
    "  2. a typed @dataclass context carrying the intent, each phase's output, and the "
    "failure reason, in state.py\n"
    "  3. one bounded async method per non-terminal state, returning the next state; the "
    "method delegates to its phase module's run(runner, ctx, memory), which holds the "
    "phase's bounded turn loop\n"
    "  4. run(intent): build the context, then drive "
    "'while not state.is_terminal' + 'match state'\n"
    "  5. resume(context): re-enter the same dispatch path; never implement a "
    "checkpoint resume as `return await self.run(context.intent)` or any fresh-run restart\n"
    "  6. one make_tools(event, data) factory per phase, in that phase's module, whose "
    "@tool() closures set an asyncio.Event, and whose transition callables are also "
    "marked @tool_control — the phase's run() checks the event after the turn and NEVER "
    "parses the agent's prose. Every transition tool has "
    "exactly one required provider-facing parameter, `summary: str`; its name/closure "
    "encodes a fixed outcome. Its body only returns "
    "record_phase_transition(event, data, outcome=<fixed literal>, summary=summary) from "
    "agenthicc.workflows.phase_transition. The helper trims, rejects empty text, bounds it "
    "to 4,000 characters, records outcome and summary, then sets the event. It performs no "
    "work inspection or verification; put required verification in a separate phase or "
    "the phase module's runner-owned gate(runner, ctx). Import `tool` from "
    "lauren_ai._tools`, import the bare `tool_control` decorator from "
    "agenthicc.tools.capabilities`, and write `@tool_control` (never "
    "`@tool_control()`) above `@tool()`\n"
    "  7. every phase's PROMPT, in its phase module, MUST explicitly name the "
    "phase-transition tool(s) "
    "available in that phase, explain which tool advances or branches the state, and "
    "tell the phase agent that prose such as 'done' never advances the workflow; only "
    "a successful transition-tool call does\n"
    "  8. build_runner() on the plugin returning that runner\n"
    "  9. checkpoint_context_to_payload(context) and "
    "checkpoint_context_from_payload(payload, memory=None) on the plugin, delegating to "
    "the codec functions in state.py. The context "
    "must carry run_id, current state, phase_iteration, completed artefacts, and all "
    "workflow-specific resume data; omit asyncio.Events, locks, clients, and session "
    "memory from the payload, then attach the supplied memory object during restore. "
    "The payload must contain only bounded JSON-compatible values.\n"
    "  9a. Expose resolve_checkpoint_topology(context_payload) when the workflow can "
    "filter, skip, generate, or reorder phases. Persist the selected phase names, "
    "profile, and plan/topology version in the typed context, and derive the active "
    "phase index from that resolver. A fixed PhaseSpec list may use the inherited "
    "resolver. Never compare a profile-local index with the full registry list.\n"
    "  10. run() and resume(context) must use config.session_memory when it is supplied, "
    "use config.conversation_id unchanged for every phase and resume, and must never "
    "create a second conversation for a resumed run. Use "
    "config.workflow_handle to attach context and publish the current phase.\n"
    "  10a. Use the shared phase lifecycle contract: import PhaseAnnotation, "
    "publish_phase_annotation(), and checkpoint_phase_boundary() from "
    "agenthicc.workflows.phase_lifecycle. Build the annotation from the exact "
    "PhaseSpec plan (phase name/index/total, run ID, intent, effective model, "
    "iteration/attempt, and plan version), and publish it before every phase turn, "
    "including retries and resume. After a transition tool succeeds, commit the "
    "next typed state and output, call checkpoint_phase_boundary(), and only then "
    "enter/publish the next phase. A PhaseBoundaryError must propagate; never "
    "silently continue after checkpoint failure. Use describe_phase_lifecycle() "
    "and show_phase_lifecycle_template() for the exact call shape.\n"
    "  11. inherit config.workspace_scope and config.workspace_access unchanged. Never "
    "construct a second WorkspaceScope, bypass the policy with a raw filesystem call, "
    "or treat a custom runner as permission to access a parent directory. Use the "
    "standard CodePlanRunner.run_phase() path so every phase, retry, and subagent "
    "turn receives the same live Safe/Plan/Yolo policy; custom path-aware tools must "
    "use current_workspace_access() or an explicitly authorized adapter.\n"
    "Subclass CodePlanRunner for the session wiring and its public run_phase(intent=, "
    "text=, system_prompt=, mode=, max_turns=, shared_memory=, tools=) helper; use the "
    "injected session memory for every call (create a local fallback only when no session "
    "memory was supplied). Never "
    "call super().run() — that would execute code_plan's own phases.\n"
    "  12. Add a module-level CACHE_CONTRACT stable system prompt in contract.py. It "
    "MUST tell the workflow agent to ask the user clarifying questions "
    "through the existing ask_user tool whenever required information is missing, "
    "ambiguous, or materially changes the result, and to wait for the answer instead "
    "of guessing. Pass it as stable_system_prompt=CACHE_CONTRACT to run_phase(); keep "
    "phase instructions, artifacts, questions, and answers in the dynamic phase text.\n"
    "  13. Keep stable tools separate from phase-local transition/write tools and use "
    "the deterministic tool ordering inherited from run_phase(). Never insert messages "
    "into the beginning of shared memory or put a rolling summary into CACHE_CONTRACT.\n"
    "  14. The framework creates a durable run identity before setup and attaches a "
    "bootstrap context before build_params()/build_runner(). Attach the typed context "
    "to config.workflow_handle before the first provider or tool call. Do not swallow "
    "exceptions or mark a failed run complete; let the framework's failure finalizer "
    "persist an error-paused checkpoint or a diagnostic-only fallback.\n"
    "  15. Every ordinary exception — provider, transport, tool, timeout, ValueError, "
    "OSError, cancellation, or an unknown workflow exception — must use the same "
    "resumability path. Exception labels are diagnostic only. When typed context and "
    "checkpoint storage are available, preserve the current state, phase iteration, "
    "artefacts, and run_id. resume(context) must use the supplied context and the "
    "same session memory, and must be safe to repeat after another error. Never pass "
    "recoverable=False or otherwise disable resume for an ordinary workflow failure.\n"
    "  16. If a workflow truly requires a deferred session resource, declare its "
    "readiness phase names in the plugin's required_startup_phases tuple and let "
    "the framework await them. Keep optional integrations out of that tuple; use "
    "a real fallback so optional failure does not block local work. The runner may "
    "also call config.wait_for_startup() for a phase-local dependency, but it must "
    "never construct a second MCP/browser/provider resource.\n"
    "  17. Resume reconciliation must happen before any phase prompt, provider call, "
    "or recovery question: verified checkpoint/receipt/journal state outranks a "
    "transcript summary, and a stale INIT cursor must advance to the earliest verified "
    "incomplete phase.\n"
    "Call describe_runner_pattern(), describe_phase_lifecycle(), "
    "show_phase_lifecycle_template(), and describe_transition_tool_pattern() for the "
    "full checklist and canonical decorator/import pattern, then "
    "show_workflow_template() for the complete working package to adapt. Omit the runner "
    "ONLY when every single phase is one unconditional agent turn with no retry and no "
    "branch."
)

# Every read-only reference tool the design and generation phases both carry.
# One paragraph, used by both prompts, so the two cannot name different tools.
_REFERENCE_TOOLS: str = (
    "Use describe_authoring_session() for the effective live session catalog and "
    "explain_authoring_tool_access(tool_name) for a decision trace. Use "
    "describe_phasespec(), list_tool_capabilities(), list_agent_roles(), "
    "describe_cloakbrowser_tools(), describe_playwright_tools(), "
    "describe_runner_pattern(), describe_phase_lifecycle(), "
    "show_phase_lifecycle_template(), describe_transition_tool_pattern(), "
    "describe_prompt_cache_contract(), and show_workflow_template() to read the real API "
    "instead of guessing at it. show_workflow_template() returns the complete working "
    "custom-runner workflow to adapt, as a package with one module per phase: its `files` "
    "map each path to its source; show_example_workflow() returns only the declarative "
    "fallback that ships no runner. list_agenthicc_docs(), read_agenthicc_doc(), "
    "search_agenthicc_docs(), inspect_agenthicc_source(), and search_agenthicc_source() "
    "read the installed agenthicc source and documentation directly. These five "
    "exploratory tools are read-only; use them when the live source, schema, or "
    "documentation is needed instead of guessing."
)

_AUTHORING_GUIDE: str = (
    "A custom workflow is a directory at "
    f"{WORKFLOW_DIR}/<name>/ with runner.py as its entry point and one module per phase "
    "beside it. runner.py defines the WorkflowPlugin subclass:\n"
    "  - name: lower_snake_case identifier, unique and not a builtin\n"
    "  - description: one line shown in the workflow picker\n"
    "  - mode_bindings: list of mode names that auto-select it ([] = manual only)\n"
    "  - optional integration declarations: use required_integrations, optional_integrations, "
    "and integration_fallbacks (a mapping keyed by integration name) when the workflow uses "
    "CloakBrowser, Playwright, MCP, or another optional service; a required unavailable "
    "integration must have a working fallback or validation will reject the package\n"
    "  - readiness dependencies: declare only truly required deferred session phases in "
    "required_startup_phases (for example ('mcp',) or ('browser',)); optional resources "
    "must remain on a real fallback path and must not block unrelated local turns\n"
    "  - phases: ordered list of PhaseSpec objects wired with next / on_reject — this is "
    "the declarative metadata the registry and the TUI phase counter read\n"
    "  - build_runner(): returns the workflow's own runner (see below)\n"
    "  - checkpoint codecs: required for a custom runner/context so the generated "
    "workflow can pause and resume after Esc or a process restart\n"
    "  - phase prompts: each prompt must list its available transition tool(s), mark "
    "those callables with @tool_control, and state that only a successful call to one "
    "of them changes phase; every transition callable accepts exactly one required "
    "`summary: str`, with a fixed outcome encoded by the selected tool. It delegates only "
    "to `record_phase_transition()`; never inspect or verify work in the transition body. "
    "Required verification is a separate phase or explicit runner-owned gate\n"
    "  - workspace policy: inherit WorkflowConfig.workspace_scope and "
    "WorkflowConfig.workspace_access unchanged; custom path-aware tools must use the "
    "same policy and must never create a second scope or raw unrestricted sandbox\n"
    "  - build_params(): typed WorkflowParams when [workflows.<name>] config is needed\n\n"
    + _LAYOUT_CONTRACT
    + "\n\n"
    + _RUNNER_GUIDE
    + "\n"
    + _REFERENCE_TOOLS
)

_DESIGN_PROMPT: str = (
    "You are in the DESIGN phase of create_workflow. The user wants a NEW custom "
    "workflow. Your job in this phase is to design it — do not write any files yet.\n\n"
    "Work out, concretely: the workflow's lower_snake_case name; what it is for; the "
    "ordered phases; each phase's objective, agent_type, mode, and max_turns; and the "
    "transition graph (which phase follows which, and where a rejection loops back to). "
    "Explore only what you actually need — inspect the authoring API with the inspection "
    "tools, and read an existing built-in workflow's source with "
    "inspect_agenthicc_source() only if the request depends on it.\n\n"
    "The complete read-only self-inspection surface is "
    "list_agenthicc_docs(), read_agenthicc_doc(), search_agenthicc_docs(), "
    "inspect_agenthicc_source(), and search_agenthicc_source(). The effective-session "
    "catalog is authoritative for this run; the five source/documentation tools are "
    "exploratory and must be used only when their detail is needed.\n\n"
    "Your design MUST also state the workflow's own runner: the state enum members, the "
    "context dataclass fields, the checkpoint payload fields and memory reattachment rule, "
    "one method per state, and the transition tool that ends each phase. State the package "
    "layout too: the module each phase lives in, and any module that holds logic several "
    "phases share. For every phase "
    "name the exact transition tool(s) available to its agent and state that only a "
    "successful call changes phase; prose such as 'done' never advances the workflow. "
    "For each transition, specify its fixed outcome and one required `summary: str` "
    "argument. The selected tool defines the branch; its body only records that summary "
    "and signals the event, never verifying work. Place independent verification in a "
    "separate phase or explicit runner-owned gate. Call describe_runner_pattern() and "
    "follow it. Inspect describe_prompt_cache_contract() and show_workflow_template() "
    "before specifying the runner. No file exists in this phase, so nothing can be "
    "validated here; the generation phase checks the written package itself. Only if "
    "every phase is a single unconditional turn may you propose a declarative graph with "
    "no runner — and then say so explicitly and justify it.\n\n"
    "Include an explicit WorkflowInvocation, with a short when_to_use and returns. "
    "Set agent_callable only when the request calls for agent entry. Declare interactive "
    "when a human gate is required. Define build_params to reject unknown keys.\n\n"
    "Record the complete design with finalize_design(design, workflow_name).\n\n"
    "If the request is NOT about creating a new workflow — a question, an explanation "
    "request, or a task an existing workflow already covers — call "
    "exit_create_workflow(suggestion) immediately instead of designing anything.\n\n"
    + _AUTHORING_GUIDE
)
_DESIGN_REMINDER: str = (
    "You have not yet finalized the design. The user's request is in your system prompt. "
    "Complete or revise the workflow design and call finalize_design(design, workflow_name)."
)

_GENERATE_PROMPT: str = (
    "You are in the GENERATION phase of create_workflow. The finalized design is in your "
    "system prompt. Write the complete workflow package directly inside the canonical "
    "target directory in your system prompt using only the package-scoped write tools — "
    "Use the design provided for this run. The runner has created the target "
    "under a run-owned pending marker; never write to another directory or copy the package.\n\n"
    "The package must import cleanly through its runner.py entry point: runner.py includes "
    "the module docstring, 'from __future__ import annotations', the imports it uses, and "
    "the full WorkflowPlugin subclass with every PhaseSpec from the approved design. Every "
    "next / on_reject value must name a phase that exists in the same workflow.\n\n"
    + _LAYOUT_CONTRACT
    + "\n\n"
    "Every phase's PROMPT, which its PhaseSpec declares as system_prompt_override, must "
    "name its exact transition tool(s) and "
    "say that only a successful transition-tool call changes phase; prose never advances "
    "the workflow. Mark custom transition callables with the bare @tool_control imported "
    "from agenthicc.tools.capabilities (never @tool_control()) so the runtime can "
    "advertise them automatically. Each transition callable has exactly one required "
    "provider-facing argument, `summary: str`; make one transition tool per fixed "
    "outcome/branch, and encode the outcome in the selected tool, never in model-supplied "
    "state or decision arguments. Import `record_phase_transition` from "
    "agenthicc.workflows.phase_transition and make each wrapper's only operation a direct "
    "delegation with its captured event/data, a fixed string outcome, and `summary`. The "
    "helper trims the summary, rejects blank text, bounds it to 4,000 characters, records "
    "the outcome/summary, then signals the event; it does not inspect or verify phase work. "
    "Perform required verification in ordinary phase work, a distinct verifier phase, or "
    "an explicit runner-owned gate—not in a transition callable. For a custom state-machine runner, this field is "
    "metadata only unless the phase method explicitly reads it; pass the authoritative "
    "phase prompt through run_phase(system_prompt=...). The generic inherited runner "
    "consumes system_prompt_override automatically.\n\n"
    "Checkpoint topology is part of the generated workflow contract. For a fixed "
    "PhaseSpec list, the inherited resolver is sufficient. If the runner filters, "
    "skips, generates, or reorders phases, add a pure "
    "resolve_checkpoint_topology(context_payload) method that reconstructs the same "
    "active ordered names and edges from persisted profile/plan/selection fields. "
    "Persist those fields in the checkpoint codec. Use the resolved active name-to-index "
    "mapping for annotations, phase entry, boundaries, failures, and resume; the full "
    "plugin registry is not the active cursor coordinate system.\n\n"
    "Add a module-level CACHE_CONTRACT string to contract.py and pass it as the "
    "stable_system_prompt argument on every CodePlanRunner.run_phase() call. It must "
    "include this policy verbatim in substance: ask the user a focused question through "
    "the existing ask_user tool whenever a missing or ambiguous requirement could change "
    "the result; wait for the answer and do not guess. The current question and answer "
    "are dynamic context, not part of CACHE_CONTRACT. Use the parent session's "
    "WorkflowConfig.conversation_id and injected session memory unchanged across every "
    "phase, retry, and resume; never create a second conversation.\n\n"
    "If the workflow depends on an optional integration, declare it on the plugin with "
    "required_integrations, optional_integrations, and/or integration_fallbacks. Use "
    "exact names such as 'cloakbrowser', 'playwright', 'mcp', or 'mcp:<server>'. Do not "
    "claim an unavailable integration is usable; a declared fallback must be a real "
    "degraded path that works without the missing service. If a required integration "
    "maps to a deferred session phase, also declare that exact phase in "
    "required_startup_phases; use config.wait_for_startup() for a phase-local gate, "
    "and never construct a second client, browser, or MCP manager.\n\n"
    "The generated runner must inherit WorkflowConfig.workspace_scope and "
    "WorkflowConfig.workspace_access unchanged. Every phase must call the public "
    "CodePlanRunner.run_phase() helper so the same live Safe/Plan/Yolo policy reaches "
    "all turns and subagents. Custom filesystem/Git/mention/command tools must use "
    "current_workspace_access() or an authorized built-in adapter; never construct a "
    "second scope, add an implicit parent root, parse around the policy, or use raw "
    "filesystem I/O for a convenience check.\n\n"
    "Implement the runtime lifecycle with the shared "
    "agenthicc.workflows.phase_lifecycle helpers. Centralize a publish_phase(context, "
    "phase_spec) operation that constructs a validated PhaseAnnotation and calls "
    "publish_phase_annotation() before every first turn, retry, and resume. Centralize "
    "checkpoint_boundary(context, completed_phase, next_state, outcome) and call "
    "checkpoint_phase_boundary() after the transition tool commits state/output and "
    "before the outer loop can publish or invoke the next phase. Include terminal "
    "boundaries. Propagate PhaseBoundaryError to the framework finalizer; do not "
    "swallow it. Inspect describe_phase_lifecycle() and "
    "show_phase_lifecycle_template() before coding.\n\n"
    "Write the runner the design specified as that package: the state enum, the context "
    "dataclass and the checkpoint codec functions in state.py; each phase's PROMPT, "
    "make_tools(event, data) and run(runner, ctx, memory) in its own phase module; and in "
    "runner.py the runner class with one delegating method per state, the "
    "'while not state.is_terminal' + 'match state' driver, run() and resume(), and on the "
    "plugin checkpoint_context_to_payload(), "
    "checkpoint_context_from_payload(payload, memory=None), and build_runner() returning "
    "the runner. Do not leave the runner, a phase module or the checkpoint codecs as a "
    "comment, a stub, or a TODO: write the working implementation. Use "
    "show_workflow_template() for the complete working package to adapt, and "
    "inspect_agenthicc_source('agenthicc.workflows.code_plan.runner:CodePlanRunner') when "
    "you need the real signatures.\n\n"
    "WRITE THE PACKAGE ONE MODULE AT A TIME. One tool call carrying a whole workflow can "
    "exceed the response limit — if that happens the call is discarded and nothing reaches "
    "disk — and one large file costs its whole length to repair. So write small, whole "
    "modules, in this order:\n"
    "  1. the canonical package directory already exists; use package-relative paths. "
    "write_file(path, content) creates the directories its path needs, and "
    "make_directory(path) creates an empty one; never select a different root or write "
    "outside this package;\n"
    "  2. write state.py, then contract.py, each with one write_file(path, content) call;\n"
    "  3. write phases/__init__.py with a docstring, then one phase module at a time, in "
    "phase order, each with one write_file(path, content) call;\n"
    "  4. write workflow-specific logic in modules or subpackages of its own; keep imports "
    "relative to the package;\n"
    "  5. write runner.py last, importing the modules that are already on disk;\n"
    "  6. call list_files() and read_file(path) at the end to confirm the canonical package "
    "is complete.\n"
    "A module that does not fit in one call holds more than one thing: split it into two "
    "modules. Only when a single definition is itself too long for one call, write the "
    "first part of its file with write_file(path, content) and continue with "
    "append_file(path, content), splitting between top-level definitions. Written this "
    "way, an interrupted generation leaves whole modules on disk and you continue with "
    "the next missing one.\n\n"
    "REVISE IN PLACE. list_files() returns every file the package holds on disk, with its "
    "size. To change part of a file that is already written, call "
    "replace_in_file(path, old, new) with the exact text to replace instead of writing the "
    "file again; the text must occur once, or pass replace_all=true. delete_file(path) "
    "removes a module that was written by mistake or that a redesign made obsolete, so it "
    "is not published with the package; runner.py is the entry point and cannot be "
    "deleted. Before you hand over, call validate_workflow_cache_contract() — it takes no "
    "argument, because the runner owns the target, and it runs the same deterministic "
    "package check the validation phase runs. Validation has one mode and it advises: a "
    "finding is a warning, and only a package that cannot be loaded fails (no runner.py, "
    "a syntax error, a symlink, an import that raises, no plugin of the approved name, a "
    "runner that cannot be built, or a custom runner whose checkpoint codec does not "
    "round-trip its context). Fix every failure it reports. Read each warning; fix the "
    "resume and checkpoint warnings now, because they mean a run cannot be resumed "
    "reliably. The `layout` warnings are advice about the layout above: act on them now, "
    "while each file is small, or say in your summary why you did not.\n\n"
    "The reference tools from the design phase stay available while you write. "
    + _REFERENCE_TOOLS
    + "\n\n"
    "The generated runner must use the WorkflowConfig.session_memory supplied by the "
    "session, including on resume; use WorkflowConfig.conversation_id unchanged for "
    "every phase and retry; never instantiate a fresh ShortTermMemory or a second "
    "conversation when an injected session object exists. The restore hook must attach "
    "its memory argument to the context. Every ordinary exception must be allowed to "
    "reach the framework failure finalizer; do not convert provider/tool/timeout, "
    "ValueError, OSError, cancellation, or unknown exceptions into rejected output, "
    "successful completion, or a fresh run. Do not pass recoverable=False.\n\n"
    "When the complete package is on disk, call mark_generation_complete(summary) — no path "
    "argument is accepted because the runner owns the canonical target. Do not edit after calling it."
)
_GENERATE_REMINDER: str = (
    "You have not yet called mark_generation_complete(summary). The approved design and "
    "canonical target are in your system prompt.\n\n"
    "If a previous write produced no result, the response was too long and was discarded — "
    "write less per call: one module per write_file(path, content). Use list_files() to "
    "see which modules are on disk, then write the next missing one; do not write again "
    "the modules that are already complete. Write runner.py last. If one module is still "
    "too long for one call, write its first part and continue it with "
    "append_file(path, content). Call mark_generation_complete(summary) once the whole "
    "package is on disk."
)

_VALIDATE_PROMPT: str = (
    "You are in the VALIDATION phase of create_workflow. The generated canonical package has "
    "already been imported and checked automatically; the deterministic report and exact "
    "package fingerprint are in your system prompt. The package is still pending and cannot "
    "be discovered by normal workflow loading. You have read-only access to the package through "
    "read_file(path); do not try to edit or publish it.\n\n"
    "Read the report first. If it lists an unloadable finding, call reject_workflow(reason) "
    "naming the concrete fix — the generation phase will run again. Otherwise read the "
    "generated package and confirm its phases and prompts match the approved design, then "
    "call approve_workflow(summary). Only the runner can finalize the exact validated "
    "fingerprint and pass the approved candidate to the session's publication policy.\n\n"
    "A warning is advice and never fails the report. That includes every `layout` warning: "
    "a phase without a module of its own, phase code left in runner.py, or a large file. "
    "You may approve a package that has warnings, and the runner records the warnings you "
    "accepted in the publication receipt and shows them to the user. Reject for a "
    "warning when you judge it serious enough for the generation phase to fix now; "
    "resume and checkpoint warnings (a resume() that restarts the run, a missing or "
    "weak checkpoint resolver, a runner that does not attach its context) should be "
    "fixed before you approve.\n\n"
    "You MUST call exactly one of these two tools."
)
_VALIDATE_REMINDER: str = (
    "You have not yet called approve_workflow() or reject_workflow(). The validation report "
    "and the approved design are in your system prompt. Decide now: reject_workflow(reason) "
    "if the report shows an unloadable finding, a warning serious enough to fix now, or "
    "the file does not match the design, otherwise "
    "approve_workflow(summary)."
)

_SUMMARIZE_PROMPT: str = (
    "You are in the SUMMARY phase of create_workflow. Write a short summary for the user: "
    "the candidate's name, package path, phases, and deterministic validation outcome, "
    "followed by every warning the request lists as accepted, one per line. "
    "The session reports the publication outcome after this turn. Keep the package unchanged."
)

#: Phase name → the system prompt that phase's agent receives, in phase order.
PHASE_PROMPTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "design": _DESIGN_PROMPT,
        "generate": _GENERATE_PROMPT,
        "validate": _VALIDATE_PROMPT,
        "summarize": _SUMMARIZE_PROMPT,
    }
)

#: Phase name → the user text sent when an attempt ended without a transition.
#: The summary phase is one turn with no transition, so it has no reminder.
PHASE_REMINDERS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "design": _DESIGN_REMINDER,
        "generate": _GENERATE_REMINDER,
        "validate": _VALIDATE_REMINDER,
    }
)
