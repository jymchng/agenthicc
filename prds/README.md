# Product requirements index

This directory contains the project's product requirements and implementation
notes. Many documents are historical design records; verify their status
against the current source before implementing them.

## Current repository roadmap

- [PRD-138 — Repository Improvement Roadmap](prd-138-repository-improvement-roadmap.md)
- [PRD-139 — OpenCode-Inspired Product Expansion and Privacy-First Advertisements](prd-139-opencode-inspired-features-and-privacy-first-ads.md)
- [PRD-140 — Type-Safety and Static Contract Hardening](prd-140-type-safety-and-static-contract-hardening.md)
- [PRD-141 — Background Sessions and Session Manager TUI](prd-141-background-sessions-and-session-manager-tui.md)
- [PRD-142 — Dollar-Prefixed Skill Triggers](prd-142-dollar-prefixed-skill-triggers.md)
- [PRD-143 — Safe Commands During Active LPM Runs](prd-143-safe-commands-during-active-runs.md)
- [PRD-144 — Resize-Safe Waiting Modals and Pause-Aware Display Timing](prd-144-resize-safe-waiting-modals.md)
- [PRD-145 — CLI Skill Installation](prd-145-cli-skill-installation.md)
- [PRD-146 — CLI MCP Server Registration](prd-146-cli-mcp-server-registration.md)
- [PRD-147 — Workflow-Native Extension Authoring](prd-147-workflow-native-extension-authoring.md)
- [PRD-148 — Unified Interrupt and Graceful Cancellation](prd-148-unified-interrupt-and-graceful-cancellation.md)
- [PRD-149 — Background Terminals and Responsive Wait Control](prd-149-background-terminals-and-responsive-wait-control.md)
- [PRD-150 — Client-Neutral Session Service and Multi-Client Event Projection](prd-150-client-neutral-session-service-and-event-projection.md)
- [PRD-151 — Reliable Command Execution and Build/Development-Server Lifecycle](prd-151-reliable-command-execution-and-build-server-lifecycle.md)
- [PRD-152 — Agent-Executable create_* Authoring](prd-152-self-contained-workflow-phase-authoring.md)
- [PRD-153 — Reliable Agent-Owned Workflow Authoring](prd-153-reliable-agent-owned-workflow-authoring.md)
- [PRD-155 — Consolidated Safe, Plan, and Yolo Modes](prd-155-three-mode-operational-model.md)
- [PRD-156 — Resumable Plan-Mode Interrupts and Workflow Continuation](prd-156-resumable-plan-interrupts.md)
- [PRD-157 — Canonical Usage Accounting and TUI Token Observability](prd-157-usage-accounting-and-tui-token-observability.md)
- [PRD-158 — Display Resumed TUI Transcript](prd-158-resumed-tui-transcript.md)
- [PRD-159 — Specialized CloakBrowser Agent Tools](prd-159-cloakbrowser-agent-tools.md)
- [PRD-160 — Playwright Browser Agent Tools](prd-160-playwright-browser-agent-tools.md)
- [PRD-161 — Exploratory Tool-Call Consolidation in the TUI](prd-161-exploratory-tool-call-consolidation.md)
- [PRD-162 — Provider Connection Profiles and OpenAI-Compatible Endpoints](prd-162-provider-connection-profiles-and-modal-endpoints.md)
- [PRD-163 — Cache-Stable Workflow Prompts and Generated Workflows](prd-163-cache-stable-workflow-prompts-and-generated-workflows.md)
- [PRD-164 — Suppress Repeated Idle TUI Status Frames](prd-164-repeated-idle-status-frames.md)
- [PRD-165 — Suppress Approval-Wait Redraw Loops](prd-165-approval-wait-redraw-suppression.md)
- [PRD-166 — Terminal-Safe Active Animation Rendering](prd-166-terminal-safe-active-animation.md)
- [PRD-167 — Workspace-Scoped @Mentions and Cross-Repository Target Consistency](prd-167-workspace-scoped-mentions.md)
- [PRD-168 — Mode-Aware Parent-Workspace Access](prd-168-mode-aware-parent-workspace-access.md)
- [PRD-169 — Transaction-Safe Tool-Call Conversations Across agenthicc and lauren-ai](prd-169-tool-call-transaction-integrity.md)
- [PRD-170 — Reliable `/workflow resume` and Durable Workflow Recovery](prd-170-workflow-resume-recovery.md)
- [PRD-171 — Single Live Owner for Resumed Sessions](prd-171-single-owner-session-lease.md)
- [PRD-172 — Production MCP Integration for agenthicc](prd-172-mcp-integration-research-and-architecture.md)
- [PRD-173 — Recoverable Workflow Errors and Failure Checkpoints](prd-173-recoverable-workflow-errors.md)
- [PRD-174 — Tool-Aware create_workflow Authoring and Safe Publication](prd-174-create-workflow-tool-aware-authoring.md)
- [PRD-175 — Runtime AGENTS.md Integration](prd-175-agents-md-runtime-integration.md)
- [PRD-176 — Fast, Progressive agenthicc Startup](prd-176-fast-progressive-startup.md)
- [PRD-177 — Efficient, Evidence-Driven reconstruct_site Workflow](prd-177-reconstruct-site-optimization-and-evidence.md)
- [PRD-178 — Evidence-Complete UI and Interaction Research for reconstruct_site](prd-178-reconstruct-site-ui-fidelity-research.md)
- [PRD-179 — Phase Annotations and Boundary Checkpoints for Generated Workflows](prd-179-create-workflow-phase-annotations-and-boundary-checkpoints.md)
- [PRD-180 — Subagent Artifact Writing and Reliable Research Handoffs](prd-180-subagent-artifact-writing-and-research-handoffs.md)
- [PRD-181 — Simplified make_book Phase Transition Tools](prd-181-simplified-make-book-phase-transitions.md)
- [PRD-182 — Durable Preservation of Failed Mid-Turn Conversation State](prd-182-durable-mid-turn-preservation.md)
- [PRD-183 — Idempotent reconstruct_site Research-Gate Decisions](prd-183-reconstruct-site-idempotent-research-gate.md)
- [PRD-184 — Preserve the Active Workflow Phase After Transient Errors](prd-184-preserve-workflow-phase-after-errors.md)
- [PRD-185 — Dynamic goal-list mutation for goal_flow](prd-185-goal-flow-dynamic-goal-list.md)
- [PRD-186 — Profile-aware workflow checkpoint topology](prd-186-profile-aware-workflow-checkpoint-topology.md)
- [PRD-187 — OpenCode Go session identity propagation](prd-187-opencode-go-session-identity.md)
- [PRD-188 — Resume the latest recoverable workflow run](prd-188-workflow-resume-latest-run.md)
- [PRD-189 — Scrollable Ask User Questions](prd-189-scrollable-ask-user-questions.md)
- [PRD-190 — OpenAI-compatible reasoning_content round-trip](prd-190-opencode-go-reasoning-content-roundtrip.md)
- [PRD-191 — Idempotent interrupted-tool recovery and MCP startup isolation](prd-191-idempotent-interrupted-tool-recovery-and-mcp-startup-isolation.md)
- [PRD-192 — Configurable Ask User timeout and best-effort agent fallback](prd-192-configurable-ask-user-timeout-and-agent-fallback.md)
- [PRD-193 — Session-scoped recurring `/loop` prompts and idle-safe scheduling](prd-193-session-scoped-recurring-loops.md)
- [PRD-194 — Runtime phase control for `goal_flow`](prd-194-goal-flow-runtime-phase-control.md)
- [PRD-195 — Enforced lauren-ai compatibility for reasoning replay](prd-195-lauren-ai-reasoning-compatibility.md)
- [PRD-196 — Resume workflows after permanent provider errors](prd-196-resume-after-permanent-provider-errors.md)
- [PRD-197 — Inherit the effective runtime policy in subagent workers](prd-197-subagent-runtime-policy-inheritance.md)
- [PRD-198 — Bounded recovery retries for irrecoverable provider errors and extended `ask_user` timeout](prd-198-bounded-irrecoverable-error-retries-and-ask-user-timeout.md)
- [PRD-199 — Dynamic turn budgets for `goal_flow`](prd-199-goal-flow-dynamic-turn-budget.md)
- [PRD-200 — Beautified goal-list mutation notices](prd-200-beautified-goal-mutation-notices.md)
- [PRD-201 — Context-aware `@`-mention tokenization](prd-201-context-aware-mention-tokenization.md)
- [PRD-202 — Paginated `/ps` background-terminal overlay](prd-202-paginated-ps-terminal-overlay.md)

- [PRD-203 — Parallel coding with isolated Git worktrees](prd-203-parallel-coding-git-worktree-isolation.md)
- [PRD-204 — Goal runner and detached orchestration](prd-204-goal-runner-and-detached-orchestration.md)
- [PRD-205 — Self-terminating detached goal runs and PID reporting](prd-205-goal-detached-process-lifecycle.md)
- [PRD-206 — Paginated, low-latency `agents` session manager](prd-206-paginated-agents-session-manager.md)
- [PRD-207 — Async-first runtime and non-blocking operations](prd-207-async-first-runtime-conversion.md)
- [PRD-208 — Reliable, responsive `CTRL+X` deletion in `agenthicc agents`](prd-208-reliable-ctrl-x-session-deletion.md)
- [PRD-209 — Low-latency, non-blocking `agenthicc agents` TUI](prd-209-low-latency-agents-tui.md)
- [PRD-210 — Preserve explicit modes in detached background runs](prd-210-preserve-explicit-mode-in-detached-runs.md)
- [PRD-211 — Keep resumed session status and activity attempt-consistent](prd-211-session-attempt-status-and-activity-consistency.md)
- [PRD-212 — Make detached goal mode authoritative before execution](prd-212-authoritative-mode-before-detached-goal-execution.md)
- [PRD-213 — Select the resumed workflow as the active workflow](prd-213-select-resumed-workflow-as-active.md)
- [PRD-214 — Reliable Subagent Findings and File-Backed Handoff](prd-214-reliable-subagent-findings-handoff.md)
- [PRD-215 — Send Input to a Selected Background Session from its Details View](prd-215-targeted-input-from-agents-session-details.md)
- [PRD-216 — Send New Input to Completed Background Sessions](prd-216-input-to-completed-background-sessions.md)
- [PRD-217 — Forward Agents Session Input Without Interpretation](prd-217-opaque-agents-session-input-forwarding.md)
- [PRD-218 — Detach a foreground session after a completed background attempt](prd-218-detach-completed-session.md)
- [PRD-219 — Drive and observe per-session progression in `agenthicc agents`](prd-219-per-session-progression-in-agents.md)
- [PRD-220 — Server-Side Agent Execution API](prd-220-server-side-agent-execution-api.md)
- [PRD-221 — Remote TUI Attach and Reconnect](prd-221-remote-tui-attach-and-reconnect.md)
- [PRD-222 — Scoped Server Authentication and Authorization](prd-222-scoped-server-authentication-and-authorization.md)
- [PRD-223 — Agenthicc Server Process Supervisor and Deployment](prd-223-server-process-supervisor-and-deployment.md)
- [PRD-224 — Versioned Server API Schema and Client SDK](prd-224-versioned-server-api-and-client-sdk.md)
- [PRD-225 — Durable Background Queue and Fair Scheduling](prd-225-durable-background-queue-and-fair-scheduling.md)
- [PRD-226 — Background Run Notifications and Webhook Delivery](prd-226-background-run-notifications-and-webhooks.md)
- [PRD-227 — Unified Background Approval and Input Inbox](prd-227-background-approval-and-input-inbox.md)
- [PRD-228 — Repository-Scoped Scheduled Workflow Automations (implemented)](prd-228-repository-scheduled-workflow-automations.md)
- [PRD-229 — Reproducible Worktree Environments and Actions (implemented)](prd-229-reproducible-worktree-environments-and-actions.md)
- [PRD-230 — Pluggable Remote Worker Execution Backends](prd-230-remote-worker-execution-backends.md)
- [PRD-231 — Reviewed Worktree-to-Pull-Request Handoff](prd-231-reviewed-worktree-to-pull-request-handoff.md)
- [PRD-232 — Durable Agent-Team Task Graph and Communication](prd-232-durable-agent-team-coordination.md)
- [PRD-233 — Declarative Agent Profiles and Per-Agent Policy](prd-233-declarative-agent-profiles-and-policy.md)
- [PRD-234 — Deterministic Session Lifecycle Hooks](prd-234-deterministic-session-lifecycle-hooks.md)
- [PRD-235 — Project-Scoped Language Server Integration](prd-235-project-scoped-language-server-integration.md)
- [PRD-236 — Private Incremental Repository Index](prd-236-private-incremental-repository-index.md)
- [PRD-237 — Provider Routing, Budgets, and Fallback Policies](prd-237-provider-routing-budgets-and-fallback.md)
- [PRD-238 — Reversible Turn Checkpoints and Session Branches](prd-238-reversible-turn-checkpoints-and-session-branches.md)
- [PRD-239 — Trusted Extension Bundles and Catalog](prd-239-trusted-extension-bundles-and-catalog.md)
- [PRD-240 — Reliable Agents-Page Input: Provider Identity and Turn Recovery](prd-240-consistent-agent-input-session-recovery.md)
- [PRD-241 — Deliver Agents-Page Input Through Conflicting Recovery State](prd-241-agents-input-with-conflicting-recovery-state.md)
- [PRD-242 — Fail-Safe Conversation Compaction for Detached Sessions (implemented)](prd-242-resilient-detached-session-compaction.md)
- [PRD-243 — Protocol-Safe Reasoning History and Deterministic Recovery](prd-243-reasoning-history-protocol-recovery.md)
- [PRD-244 — Fast Live-Session Attach with On-Demand Transcript History (implemented)](prd-244-fast-live-session-attach.md)
- [PRD-245 — Recoverable Background Handoff After Abrupt Process Exit (implemented)](prd-245-recoverable-background-handoff-after-process-kill.md)
- [PRD-246 — Actionable Recovery When Conversation Compaction Has No Summary (implemented)](prd-246-actionable-empty-summary-compaction-recovery.md)
- [PRD-247 — Recover and Open Sessions When Tool-History Repair Fails (implemented)](prd-247-recover-session-when-tool-history-repair-fails.md)
- [PRD-248 — Make Workflow Recovery Context-Identity Checks Schema-Aware (implemented)](prd-248-workflow-context-identity-semantics.md)
- [PRD-249 — Resolve Workflow Checkpoint Phases Through Typed Context Semantics (proposed)](prd-249-workflow-phase-cursor-context-state-semantics.md)
- [PRD-250 — Code Quality Evaluation and Improvement Programme (in progress: WS-1, WS-2 and WS-3.1–3.3 implemented)](prd-250-code-quality-evaluation-and-improvement-programme.md)
- [PRD-258 — Lightweight, Record-Only Phase Transitions for Generated Workflows (implemented)](prd-258-create-workflow-lightweight-phase-transitions.md)
- [PRD-259 — Deterministic Validation for `make_agenthicc_tool`](prd-259-make-agenthicc-tool-deterministic-validation.md)
- [PRD-260 — Scoped Generation and Reviewed Publication for `make_agenthicc_tool`](prd-260-make-agenthicc-tool-scoped-generation-and-publication.md)
- [PRD-261 — Bounded Repair and Provider-Turn Budgets for `make_agenthicc_tool`](prd-261-make-agenthicc-tool-bounded-repair-budget.md)
- [PRD-262 — Author `create_workflow` Packages at Their Canonical Project Path](prd-262-create-workflow-canonical-package-authoring.md)
- [PRD-263 — Patch-Oriented Repair and Lifetime-Correct Smoke Imports for `create_workflow`](prd-263-create-workflow-patch-repair-and-smoke-import-lifetime.md)
- [PRD-267 — An `--effort` Flag, an `/effort` Command, and an Ordered Effort Ladder (implemented)](prd-267-effort-cli-flag-and-slash-command.md)
- [PRD-268 — Use a ChatGPT Plan (Including Its Codex Allowance) Through Sign in with ChatGPT (implemented, steps 0-5; Phase 0 passed 2026-11-30; real-account agent loop not yet verified)](prd-268-chatgpt-plan-sign-in-provider.md)
- [PRD-269 — Run Claude on Anthropic Profile Credentials, and State What a Claude Subscription Can and Cannot Do (proposed)](prd-269-claude-profile-credentials-and-subscription-policy.md)
- [PRD-270 — A Finished Background Terminal Reaches the Foreground Agent, and the Agent Is Told It Will (implemented)](prd-270-background-terminal-completion-contract.md)
- [PRD-271 — create_workflow Authors One Module per Phase, Not One Large runner.py (implemented)](prd-271-create-workflow-phase-module-layout.md)
- [PRD-272 — Editable Phase Plans, at Design Time in create_workflow and at Run Time in Generated Workflows (implemented, in part)](prd-272-editable-phase-plans.md)
- [PRD-273 — Bring the create_workflow Tool Surface Up to Date (implemented, core)](prd-273-create-workflow-tool-surface-audit.md)
- [PRD-274 — Say Why a Workflow Stopped When a Phase Runs Out of Attempts (implemented, core)](prd-274-visible-workflow-attempt-exhaustion.md)
- [PRD-275 — What goal_flow Should Do When a Phase Keeps Ending Without Its Transition (implemented)](prd-275-goal-flow-attempt-policy.md)
- [PRD-276 — create_workflow Validation Has One Mode, and It Advises (implemented)](prd-276-create-workflow-single-mode-advisory-validation.md)
- [PRD-277 — Fold Provider Retries into One Live, Animated Line (implemented)](prd-277-live-retry-line.md)
- [PRD-278 — Show the Reasoning Effort in the Status Line When One Is in Force (implemented)](prd-278-effort-indicator.md)
- [PRD-279 — Close the Gaps in Workflow and Turn Resumability (implemented, core)](prd-279-resumability-gaps.md)

### AGX series — Agents experience (in progress)

The AGX PRDs (prefix `agx-`, separate from the numbered sequence) come from a
study of `agenthicc agents` and of how OpenCode, Claude Code, Codex and Grok
Build present their agents. AGX-00 holds the measurements, the comparison and
the roadmap; the others each own one improvement.

- [AGX-00 — Agents Experience Programme: study, measurements and roadmap](agx-00-agents-experience-programme.md)
- [AGX-01 — Lazy CLI command manifest and import budgets (implemented)](agx-01-lazy-cli-command-manifest.md)
- [AGX-02 — Fast interactive startup: time to first prompt (implemented)](agx-02-fast-interactive-startup.md)
- [AGX-03 — Indexed session registry for O(page) open and search (implemented)](agx-03-indexed-session-registry.md)
- [AGX-04 — Event-driven live updates and targeted maintenance (implemented)](agx-04-event-driven-agents-updates.md)
- [AGX-05 — Agents hub: one surface for running work, attention, history and library (implemented)](agx-05-agents-hub-information-architecture.md)
- [AGX-06 — Agents list redesign: status-first rows, attention grouping, search (implemented)](agx-06-agents-list-redesign.md)
- [AGX-07 — Agent detail, live transcript and actions (implemented)](agx-07-agent-detail-and-live-transcript.md)
- [AGX-08 — Subagent panel and child-session navigation (implemented: phase 1)](agx-08-subagent-panel-and-navigation.md)
- [AGX-09 — Agent library: Markdown definitions, management and switching](agx-09-agent-library-and-switching.md)
- [AGX-10 — Attention routing: badges, notifications and cross-session approvals](agx-10-attention-routing-and-notifications.md)
- [AGX-11 — TUI render pipeline: frame scheduling, render caches and synchronized output (implemented)](agx-11-tui-render-pipeline.md)
- [AGX-12 — Agent-turn hot path: copy-on-write memory and incremental validation (implemented: agenthicc side)](agx-12-agent-turn-hot-path.md)
- [AGX-13 — Unified keymap, generated help, mouse and accessibility (implemented)](agx-13-unified-keymap-and-accessibility.md)
- [AGX-14 — CPU-time performance budgets in CI and perf diagnostics](agx-14-performance-budgets-and-diagnostics.md)

### AGI series — answering, resuming and typing to an agent (proposed)

The AGI PRDs (in `agents-interaction/`) fix three reported failures. The hub
cannot answer an `ask_user` question; `R`/`r` end in an HTTP 401; and the
`ask_user` overlay's input lacks `/`, `@` and paste. AGI-00 is the study,
with the evidence from the operator's store and the reproductions.

- [AGI-00 — Study: answering, resuming and typing to an agent](agents-interaction/AGI-00-study-answering-resuming-and-composing.md)
- [AGI-01 — Answer an agent's questions in the agents hub](agents-interaction/AGI-01-answer-questions-in-the-agents-hub.md)
- [AGI-02 — Background questions wait for the operator](agents-interaction/AGI-02-background-questions-wait-for-the-operator.md)
- [AGI-03 — Background direct turns get the session tools](agents-interaction/AGI-03-background-turns-get-the-session-tools.md)
- [AGI-04 — Resume and retry keep the launch configuration](agents-interaction/AGI-04-resume-and-retry-keep-the-launch-configuration.md)
- [AGI-05 — One composer for every answer](agents-interaction/AGI-05-one-composer-for-every-answer.md)

### TUX series — a sleek, ergonomic TUI (proposed)

The TUX PRDs (in `tui-sleek/`) redesign the interactive screen. They come from a study of agenthicc run live beside Claude Code, Codex and OpenCode, plus Qoder's and DeepSeek Harness's documentation. TUX-00 holds the screenshots, the 21 findings with their evidence, and the routing. TUX-06 and TUX-08 supersede BEAU-2/3/4's render blocks.

- [TUX-00 — Study: making agenthicc's TUI sleek and ergonomic](tui-sleek/TUX-00-study-sleek-ergonomic-tui.md)
- [TUX-01 — Design tokens, themes and glyphs](tui-sleek/TUX-01-design-tokens-and-themes.md)
- [TUX-02 — Screen layout and one status line](tui-sleek/TUX-02-layout-and-status-line.md)
- [TUX-03 — Welcome header and first run](tui-sleek/TUX-03-welcome-and-first-run.md)
- [TUX-04 — Composer ergonomics](tui-sleek/TUX-04-composer-ergonomics.md)
- [TUX-05 — Pickers and command palette](tui-sleek/TUX-05-pickers-and-command-palette.md)
- [TUX-06 — Transcript density and tool rows](tui-sleek/TUX-06-transcript-density-and-tool-rows.md)
- [TUX-07 — One dialog component for approvals, plans and questions](tui-sleek/TUX-07-unified-dialogs.md)
- [TUX-08 — Errors, notices and diagnostics](tui-sleek/TUX-08-errors-notices-and-diagnostics.md)
- [TUX-09 — Navigation: transcript view, search and fullscreen mode](tui-sleek/TUX-09-navigation-and-transcript-view.md)
- [TUX-10 — Motion, feedback and terminal integration](tui-sleek/TUX-10-motion-feedback-and-terminal-integration.md)

Order: TUX-01 first (tokens), then TUX-04 and TUX-02, then TUX-08 with TUX-06, then TUX-07, TUX-05 and TUX-03, and TUX-09 and TUX-10 last.

### SUBAGENT series — subagent management

The SUBAGENT documents (prefix `SUBAGENT-`, separate from the numbered sequence)
come from a cross-harness study of how coding agents define, run and govern
subagents. The research report locks nine capability areas and the house format;
SUBAGENT-01…09 each own one area; SUBAGENT-10 records how the shipped code
measures against them and the decisions and work packages that close the gaps;
SUBAGENT-11 adds the model-facing half of background and lifecycle control.
Statuses below are as of the evaluation at `0a63bfb` (2026-11-03); each document
carries an implementation-status section with per-goal evidence.

- [SUBAGENT research — how coding-agent harnesses manage subagents (historical)](SUBAGENT-research-harness-comparison.md)
- [SUBAGENT-01 — Declarative subagent type definitions and discovery (implemented, pending merge of #7–#13)](SUBAGENT-01-declarative-subagent-types.md)
- [SUBAGENT-02 — Per-type model, reasoning-effort and context routing (implemented)](SUBAGENT-02-per-type-model-and-context-routing.md)
- [SUBAGENT-03 — Structured result contracts and schema-validated findings (implemented)](SUBAGENT-03-structured-result-contracts.md)
- [SUBAGENT-04 — Nesting depth and fan-out governance (implemented, pending merge of #7–#13)](SUBAGENT-04-nesting-depth-and-fan-out.md)
- [SUBAGENT-05 — Per-type permission narrowing (implemented)](SUBAGENT-05-per-type-permission-narrowing.md)
- [SUBAGENT-06 — Pool budgets and limits (implemented, pending merge of #7–#13)](SUBAGENT-06-pool-budgets-and-limits.md)
- [SUBAGENT-07 — Background and non-blocking orchestration (implemented, pending merge of #7–#13)](SUBAGENT-07-background-orchestration.md)
- [SUBAGENT-08 — Worker lifecycle controls (implemented, pending merge of #7–#13)](SUBAGENT-08-worker-lifecycle-controls.md)
- [SUBAGENT-09 — Observability and the transcript/event contract (implemented, pending merge of #7–#13)](SUBAGENT-09-observability-and-transcript-contract.md)
- [SUBAGENT-10 — Gap remediation for the SUBAGENT series (implemented, pending merge of #7–#13)](SUBAGENT-10-gap-remediation.md)
- [SUBAGENT-11 — Model-facing background spawn, collection and worker control (implemented, pending merge of #7–#13)](SUBAGENT-11-model-facing-pool-control.md)
- [SUBAGENT-12 — Subagents behave like the main agent, and report truthfully (implemented)](SUBAGENT-12-truthful-worker-outcomes.md)
- [SUBAGENT-13 — Tool surfaces that match the role, and a capability-aware type catalog (implemented)](SUBAGENT-13-role-complete-tool-surfaces.md)
- [SUBAGENT-14 — Parent-verifiable worker evidence in the spawn digest (implemented)](SUBAGENT-14-parent-verifiable-worker-evidence.md)
- [SUBAGENT-15 — Parallel implementation in isolated git worktrees (implemented)](SUBAGENT-15-worktree-isolated-parallel-implementation.md)
- [SUBAGENT-16 — Non-blocking subagents by default (implemented)](subagents-nov/SUBAGENT-16-non-blocking-subagents-by-default.md)
- [SUBAGENT-17 — Non-blocking subagents in workflow phases](subagents-nov/SUBAGENT-17-non-blocking-workflow-subagents.md)
- [SUBAGENT-18 — Parent tool parity for all subagent types](subagents-nov/SUBAGENT-18-parent-tool-parity-for-all-subagent-types.md)
- [SUBAGENT-19 — Background session handoff with live subagents](subagents-nov/SUBAGENT-19-live-subagent-background-handoff.md)
- [SUBAGENT-20 — Capability gaps and proposed enhancements, with evidence from five other harnesses (study)](subagents-nov/SUBAGENT-20-capability-gaps-and-enhancements.md)
- [SUBAGENT-21 — A role's own timeout applies when a spawn call gives none (superseded by SUBAGENT-31)](subagents-nov/SUBAGENT-21-role-timeout-when-a-spawn-gives-none.md)
- [SUBAGENT-22 — A worker's default context is the model's usable window](subagents-nov/SUBAGENT-22-default-worker-context-is-the-models-usable-window.md)
- [SUBAGENT-23 — Tell a worker how much nesting depth it has left](subagents-nov/SUBAGENT-23-tell-a-worker-its-remaining-nesting-depth.md)
- [SUBAGENT-24 — A retried file-changing worker gets a fresh worktree (implemented)](subagents-nov/SUBAGENT-24-fresh-worktree-for-a-retried-worker.md)
- [SUBAGENT-25 — Git-ignored files and a trusted setup step in pool worktrees (implemented)](subagents-nov/SUBAGENT-25-pool-worktree-bootstrap.md)
- [SUBAGENT-26 — A pool's and a worker's token and cost total in the subagent panel](subagents-nov/SUBAGENT-26-pool-token-and-cost-total-in-the-subagent-panel.md)
- [SUBAGENT-27 — Continue a finished worker with its history (implemented)](subagents-nov/SUBAGENT-27-continue-a-finished-worker.md)
- [SUBAGENT-28 — Per-task model and effort (issue #61)](subagents-nov/SUBAGENT-28-per-task-model-and-effort.md)
- [SUBAGENT-29 — Task dependencies inside one pool (issue #62)](subagents-nov/SUBAGENT-29-task-dependencies-in-a-pool.md)
- [SUBAGENT-30 — Run a worker on another provider profile (issue #66)](subagents-nov/SUBAGENT-30-worker-on-another-provider.md)
- [SUBAGENT-31 — No subagent time cap (implemented; supersedes SUBAGENT-21)](subagents-nov/SUBAGENT-31-no-subagent-time-cap.md)
- [SUBAGENT series — coverage and scope audit (historical)](SUBAGENT-series-audit.md)
- [SUBAGENT series — closure audit, criterion by criterion (2026-11-04)](SUBAGENT-series-closure-audit.md)

Recommended implementation order, from SUBAGENT-10 §7: redact worker text
before every sink (WP-1, a security fix), thread definition descriptions
(WP-2), settle the concurrency criterion and the armed operator ceilings
(WP-3, WP-4), fix the background delivery defects (WP-5, WP-6), then per-pool
accounting (WP-7, completing SUBAGENT-06), then SUBAGENT-11, and SUBAGENT-09's
event contract last.

### COMM series — agent communication across boundaries

An audit of where work and messages cannot cross a boundary: operator to a
running tool, background work to the agent, the foreground agent and its
subagents, subagents among themselves, and agenthicc sessions. Each row of the
audit names the source that proves it.

- [COMM-00 — Agent communication audit and programme](agent-comms-nov/COMM-00-agent-communication-audit-and-programme.md)
- [COMM-01 — Move a running foreground command to the background (implemented, Ctrl+B)](agent-comms-nov/COMM-01-foreground-work-to-background.md)
- [COMM-02 — Tell the agent when a background terminal finishes (implemented)](agent-comms-nov/COMM-02-background-terminal-completion-notices.md)
- [COMM-03 — Deliver parent and peer mail to a worker at a tool boundary (implemented)](agent-comms-nov/COMM-03-tool-boundary-delivery-to-workers.md)
- [COMM-04 — Address workers across pools and nesting levels (implemented)](agent-comms-nov/COMM-04-cross-pool-and-nested-worker-addressing.md)
- [COMM-05 — Let an agent message another agenthicc session (implemented; on by default)](agent-comms-nov/COMM-05-model-facing-inter-session-messaging.md)

### MCP series — MCP capabilities in agenthicc (proposed)

An audit of agenthicc's MCP support read against `lauren-mcp` and the MCP
specification (current revision `2026-07-28`), and the PRDs that close the gaps.
Start with the audit: it lists every finding with the file that proves it, what
was observed by running and what was only read, the order to do the work in, what
`lauren-mcp` must provide, and the decisions the maintainer has to make.

- [MCP-00 — MCP audit and programme](mcp-nov/MCP-00-mcp-audit-and-programme.md)
- [MCP-01 — MCP works out of the box, or says exactly why it does not (P0)](mcp-nov/MCP-01-mcp-works-or-says-why-not.md)
- [MCP-02 — One typed client adapter, and the contract agenthicc needs from lauren-mcp (P0)](mcp-nov/MCP-02-typed-client-adapter-and-lauren-mcp-contract.md)
- [MCP-03 — A conformance harness: the real client against real servers, in CI](mcp-nov/MCP-03-mcp-conformance-harness-and-ci.md)
- [MCP-04 — In-flight MCP calls can be cancelled, bounded and observed](mcp-nov/MCP-04-in-flight-call-control-and-server-telemetry.md)
- [MCP-05 — A repository cannot start or feed an MCP server on its own](mcp-nov/MCP-05-trust-and-isolation-of-mcp-servers.md)
- [MCP-06 — MCP tool metadata, classification and approval](mcp-nov/MCP-06-tool-metadata-classification-and-approval.md)
- [MCP-07 — Skills, agents and workflows declare the MCP servers they need](mcp-nov/MCP-07-declared-mcp-dependencies.md)
- [MCP-08 — MCP resources and prompts, usable by the operator and the model](mcp-nov/MCP-08-resources-and-prompts.md)
- [MCP-09 — Servers can ask the operator, through one host-side input model](mcp-nov/MCP-09-server-initiated-requests.md)
- [MCP-10 — OAuth for remote MCP servers](mcp-nov/MCP-10-oauth-for-remote-servers.md)
- [MCP-11 — Many MCP tools without spending the whole context window on them](mcp-nov/MCP-11-catalog-scale-and-context-budget.md)
- [MCP-12 — Configure MCP servers completely from the CLI, and import from other hosts](mcp-nov/MCP-12-configuration-ux-and-interop.md)
- [MCP-13 — Speak the current MCP revision (2026-07-28) as well as the legacy one (P1)](mcp-nov/MCP-13-the-current-protocol-revision.md)
- [MCP-14 — agenthicc as an MCP server (proposal, needs a decision)](mcp-nov/MCP-14-agenthicc-as-an-mcp-server.md)

### TOOLR series — tool robustness and effectiveness

A review of every tool agenthicc offers its agents (60 built-in tools and the
browser, web, MCP, workflow and control-plane tools), with findings reproduced
against the shipped code, and ten PRDs that act on them; see
[`tools-review/`](tools-review/README.md).

- [TOOLR-00 — Review of every tool agenthicc gives its agents](tools-review/TOOLR-00-tool-review.md)
- [TOOLR-01 — Lossless, exact and atomic file edits (proposed)](tools-review/TOOLR-01-lossless-file-edits.md)
- [TOOLR-02 — Command execution hygiene (proposed)](tools-review/TOOLR-02-command-execution-hygiene.md)
- [TOOLR-03 — Git tool correctness (proposed)](tools-review/TOOLR-03-git-tool-correctness.md)
- [TOOLR-04 — One tool result contract (proposed)](tools-review/TOOLR-04-one-tool-result-contract.md)
- [TOOLR-05 — Network tools under one policy (proposed)](tools-review/TOOLR-05-network-tools-under-one-policy.md)
- [TOOLR-06 — MCP results, schemas and reconnection (proposed)](tools-review/TOOLR-06-mcp-results-and-schemas.md)
- [TOOLR-07 — Gates fail closed (proposed)](tools-review/TOOLR-07-gates-fail-closed.md)
- [TOOLR-08 — A smaller, accurate tool surface (proposed)](tools-review/TOOLR-08-tool-surface-curation.md)
- [TOOLR-09 — Tool I/O off the event loop (proposed)](tools-review/TOOLR-09-tool-io-off-the-event-loop.md)
- [TOOLR-10 — Search and read effectiveness (proposed)](tools-review/TOOLR-10-search-and-read-effectiveness.md)

### TUIR series — TUI responsiveness while subagents run

A measured study of the frozen TUI reported while six subagents searched a
33,000-file project, and the PRDs that fix it. The dominant cause is
per-candidate path authorization on the event loop (a 93.7 s stall); see
[`tui-responsiveness/`](tui-responsiveness/README.md).

- [TUIR-00 — Study: why the TUI stops responding while subagents run](tui-responsiveness/TUIR-00-study-tui-unresponsive-with-subagents.md)
- [TUIR-01 — Discovered-path authorization off the event loop (proposed)](tui-responsiveness/TUIR-01-discovered-path-authorization-off-the-loop.md)
- [TUIR-02 — Bounded filesystem discovery (proposed)](tui-responsiveness/TUIR-02-bounded-filesystem-discovery.md)
- [TUIR-03 — Journal work off the event loop (proposed)](tui-responsiveness/TUIR-03-journal-work-off-the-loop.md)
- [TUIR-04 — An event-loop lag budget (proposed)](tui-responsiveness/TUIR-04-event-loop-lag-budget.md)
- [TUIR-05 — The attention badge says what it counts (proposed)](tui-responsiveness/TUIR-05-attention-badge-says-what-it-counts.md)

### WFC series — workflow composition and agent self-extension

Agents that enter a workflow and return from it, spawn subagents that run a
workflow, and create workflows, tools and skills that are validated and reloaded
in the same session. See
[`workflow-composition/`](workflow-composition/README.md). Start with
[WFC-00](workflow-composition/WFC-00-programme-and-study.md).

- [WFC-01 — A workflow call stack (implemented)](workflow-composition/WFC-01-workflow-call-stack.md)
- [WFC-02 — Model-facing workflow tools (implemented)](workflow-composition/WFC-02-model-facing-workflow-tools.md)
- [WFC-03 — A durable stack: kernel events, checkpoint links, exactly-once return (implemented)](workflow-composition/WFC-03-durable-stack-events-and-resume.md)
- [WFC-04 — Subagents that run a workflow (implemented)](workflow-composition/WFC-04-workflow-running-subagents.md)
- [WFC-05 — One session reload service (implemented)](workflow-composition/WFC-05-session-reload-service.md)
- [WFC-06 — `create_workflow`: activate, complete, trust, reload, use (implemented)](workflow-composition/WFC-06-create-workflow-activate-complete-reload.md)
- [WFC-07 — `create_tools` (implemented)](workflow-composition/WFC-07-create-tools-workflow.md)
- [WFC-08 — A live tool surface (implemented)](workflow-composition/WFC-08-live-tool-surface.md)
- [WFC-09 — `create_skills` (implemented)](workflow-composition/WFC-09-create-skills-workflow.md)
- [WFC-10 — Model-invocable skills (implemented)](workflow-composition/WFC-10-model-invocable-skills.md)
- [WFC-11 — Automatic trust, provenance and rollback for authored extensions (implemented)](workflow-composition/WFC-11-authored-extension-trust-and-provenance.md)
- [WFC-12 — A capability catalog and operator visibility (implemented)](workflow-composition/WFC-12-capability-catalog-and-operator-visibility.md)
- [WFC-13 — End-to-end acceptance suite (implemented)](workflow-composition/WFC-13-end-to-end-acceptance-suite.md)
- [WFC-14 — A shared authoring contract: runner-owned validation, scoped generation, bounded repair (implemented)](workflow-composition/WFC-14-shared-authoring-contract.md)

### PRD-220–239 — OpenCode, Claude Code, and Codex feature study

These 20 PRDs originated as proposals from an evidence-based comparison of the
three products and define Agenthicc-specific implementation scopes. Their
current status is recorded in each document's metadata. OpenCode's server/client architecture and
permission-aware tools, Claude Code's lifecycle hooks, schedules, remote/cloud
work, and Codex's app-server, isolated worktrees, reusable environment setup,
and cloud workers informed the proposals. The designs retain Agenthicc's
kernel/session-service ownership, durable background store, checkpoint and
lease rules, worktree manager, and capability gates instead of copying another
product's runtime.

| Product | Official patterns reviewed | Agenthicc PRDs informed |
|---|---|---|
| OpenCode | [Headless server/OpenAPI and client architecture](https://docs.opencode.ai/docs/server/); [agent profiles and scoped permissions](https://docs.opencode.ai/docs/agents/); [tool/LSP surface](https://docs.opencode.ai/docs/tools/) | 220–224, 233, 235–236 |
| Claude Code | [Lifecycle hooks](https://code.claude.com/docs/en/hooks-guide); [subagents](https://code.claude.com/docs/en/sub-agents); [scheduled tasks](https://code.claude.com/docs/en/scheduled-tasks); [checkpointing](https://code.claude.com/docs/en/checkpointing); [remote control](https://code.claude.com/docs/en/remote-control) and [cloud work](https://code.claude.com/docs/en/claude-code-on-the-web) | 226–228, 230, 232, 234, 238 |
| Codex | [App-server protocol](https://learn.chatgpt.com/docs/app-server); [worktrees](https://learn.chatgpt.com/docs/environments/git-worktrees); [local environment setup/actions](https://learn.chatgpt.com/docs/environments/local-environment); [cloud environments](https://learn.chatgpt.com/docs/environments/cloud-environments); [plugins](https://learn.chatgpt.com/docs/plugins) | 221, 223–231, 239 |

The inspiration is a product-pattern comparison, not a request to clone
provider-specific account systems or cloud infrastructure. The proposals keep
local-first execution, explicit trust, and Agenthicc's existing session and
workflow state authoritative.

The recommended dependency order is PRD-220/222 for authenticated execution;
PRD-223/224 for operating and consuming that service; PRD-225–229 for durable
background scheduling, operator attention, and reproducible workspaces; then
PRD-230/231 for remote worker and review handoff. PRD-232–239 add team
coordination, agent configuration, safe automation, code intelligence,
routing, recoverability, and extension distribution. Individual PRDs specify
their prerequisites and acceptance tests.

PRD-226 is implemented: lifecycle transitions are journaled with redacted
descriptors, delivered through a durable SQLite outbox with signed HTTPS
webhooks and optional local notices, and inspectable through
`agenthicc jobs notifications`. See its implementation evidence and tests in
[PRD-226](prd-226-background-run-notifications-and-webhooks.md).

PRD-138 is the current cross-cutting roadmap for documentation truth,
packaging, state boundaries, security, workflow correctness, persistence,
observability, extension APIs, and release gates.

PRD-205 is implemented by the existing background worker/supervisor and goal
run projections: detached starts retain the child PID, persist idempotent
terminal exit metadata/events, and return only after finalization. Attached
`--goal` runs deliberately do not install that lifecycle finalizer.

PRD-219 documents why `agenthicc agents` can appear passive: background workers
execute finite attempts, the manager has no per-session Resume/Retry actions
despite CLI equivalents, goal-run worker rows are not individually selectable,
and heartbeat activity is currently easier to see than meaningful phase
progress. It proposes explicit, checkpoint-safe per-session controls and
separate liveness/progress telemetry without automatic prompt injection.

PRD-139 is the product-expansion roadmap layered on top of PRD-138. It compares
the current repository with OpenCode-inspired product surfaces and defines the
privacy, lifecycle, and rendering contract for advertisements.

PRD-140 is the typing-focused companion to PRD-138. It records the measured
static-analysis debt and defines the phased contract, toolchain, and CI ratchet
for stricter type checking without changing runtime ownership boundaries.

PRD-250 is the current code-quality evaluation. It measures the repository at
`2d66765`, records which PRD-138 and PRD-140 items are still open or have
regressed, lists the verified defects and security gaps found during the
study, and defines enforced fitness functions and a sequenced improvement
programme.

PRD-141 defines the local-first background-session lifecycle and the TUI/CLI
control plane for observing, cancelling, retrying, and resuming durable agent
work without creating a second execution or persistence architecture.

PRD-142 implements the source-aware input cutover that uses `$` for explicit
skill invocation while keeping `/` for commands. Legacy `/skill-name` input is
not an executable compatibility path.

PRD-143 evaluates a typed busy-state policy so safe read-only and run-control
commands can remain responsive while the LPM is responding, while mutating and
agent-starting commands remain queued.

PRD-144 defines a pause-aware display clock and resize-safe Live rendering for
approval, plan-review, and question modals. It preserves wall-clock turn
telemetry while preventing a resize from changing otherwise static waiting UI.

PRD-145 adds `agenthicc skills add` for validated project- or user-global
`SKILL.md` installation without overwriting existing skills.

PRD-146 adds `agenthicc mcp add` for validated, persistent MCP server
registration using the existing `[[tools.mcp_servers]]` configuration format.

PRD-147 proposes converting the default `$create-*` authoring skills into
first-class workflows that stage, validate, approve, and publish workflows,
tools, and commands through their existing extension contracts.

PRD-148 defines the missing unified interrupt contract across the foreground
TUI, `lauren-ai` agent turns, workflows, durable journals, headless execution,
and the PRD-141 background-session lifecycle. It distinguishes user
cancellation from failure and successful completion while preserving partial
work and idempotency evidence.

PRD-149 extends the background-session control plane to owned terminal
subprocesses. It defines responsive foreground waiting, live `/ps` inspection,
`/stop` control, Esc interruption, bounded output, process-group cleanup, and
recovery semantics for long-running `run_bash` and `run_command` calls.

PRD-150 defines and implements the client-neutral session service and versioned
event projection needed for the TUI, headless runner, CLI, web, and IDE clients
to observe and control one session without creating parallel state or execution
paths. It selects an explicit loopback-first HTTP/SSE adapter, depends on the
state/API boundary decisions in PRD-138, and aligns the HTTP direction in
PRD-121 with the existing kernel and session ownership boundaries. See the
implementation evidence at the end of the PRD.

PRD-151 implements the reliable command outcome and lifecycle contract behind
long-running builds and development servers. It adds canonical result states,
seconds-based deadlines, cancellation cleanup, explicit service/readiness mode,
and workflow completion gates so `next build` failures are visible and
`npm run dev` is manageable through PRD-149's owned terminals.

PRD-152 implements a direct-source authoring contract for `create_workflow`,
`create_tools`, and `create_commands`. Generated workflow phase prompts contain
runtime implementation instructions, tool and command modules carry explicit
artifact metadata, the inherited generic runner is valid without wrapper
boilerplate, and custom runner `super()` delegation is conditional on
intentional composition.

PRD-153 addresses the remaining reliability gap in agent-owned
`create_workflow` authoring by separating the read-only design handoff from the
write-capable execute phase, with capability filtering, a successful-write
receipt, and bounded failure recovery.

PRD-154 is the current reference for `create_workflow`. It records the clean-slate
rebuild that models the meta-workflow directly on `code_plan`: an outer loop
evolving typed phase state, one bounded async method per phase as the inner loop,
transitions only via tool calls, a typed context capturing each phase's artefact,
and a `design → generate → validate → summarize` graph whose validate phase
imports the generated file deterministically and overrides an agent approval that
contradicts the result. It supersedes the `create_workflow` portions of PRD-147,
PRD-152, and PRD-153.

PRD-155 is the implemented specification for consolidating the user-facing
mode catalogue into Safe, Plan, and Yolo. It treats Yolo as the current Auto
mode, keeps Plan hard-blocked, moves approval semantics into Safe, and makes
Safe the default for new sessions while defining compatibility for legacy Auto,
Guard, and other mode names. Its implementation record and verification plan
are authoritative for the current source tree.

PRD-156 proposes the workflow-specific continuation contract for Esc during
Plan-mode thinking. It preserves the active run in a durable checkpoint,
attaches queued follow-up input to the same run, and makes reset explicit so a
paused workflow can never silently restart from its first phase.

PRD-157 implements a canonical, session-scoped usage ledger so `/usage`, the
TUI token/cost display, direct turns, workflows, subagents, compaction, session
restore, and session inspection all use one idempotent durable accounting
source. It revises the live-token assumptions recorded in PRD-82 and PRD-83;
verification evidence is the PRD-157 test matrix and the repository quality
gates.

PRD-159 proposes an opt-in, policy-gated CloakBrowser integration with bounded
browser tools, an optional `cloakbrowser` packaging extra, session-owned
lifecycle management, safe artifacts, workflow capability/approval integration,
and checkpoint-aware rehydration. It keeps raw Playwright/CDP access,
model-controlled stealth settings, and persistent profiles outside the initial
trust boundary.

PRD-161 implements consolidation of contiguous exploratory tool calls into a
derived `Explored` TUI block while preserving every individual tool event,
result, journal record, checkpoint, and replay path. The presentation marker
is separate from `ToolCapability`, because the current capability enum controls
permission and phase filtering as well as metadata.

PRD-163 proposes a shared structured prompt/cache contract for every workflow
runner. It keeps stable system and tool regions reusable while phase state,
artifacts, summaries, questions, and transition details remain dynamic. It
also makes `CreateWorkflowRunner` teach, template, inspect, and validate
cache-stable generated workflows so downstream workflows inherit the common
runner behavior instead of implementing provider-specific caching.

PRD-164 specifies the repeated-idle-status-frame defect reproduced in the TUI.
It separates the animation frame clock from idle state, prevents redundant
idle Live redraws, and preserves active animation, input responsiveness,
transcript replay, and workflow notifications.

PRD-165 specifies the separate approval-wait redraw loop. It keeps the
wall-clock activity duration available for telemetry while preventing paused
`activity_elapsed_s` updates from repainting an unchanged Plan Review, tool
approval, or Questions overlay every session tick.

PRD-166 specifies the active-animation output policy. It preserves flower and
Thinking animation for replacement-capable terminals while using append-safe
snapshot behavior for captured or ANSI-insensitive clients, preventing active
status frames from appearing as duplicate transcript history.

PRD-167 specifies the cross-workspace @mention defect in which mention
resolution can inspect a sibling repository while filesystem tools remain
restricted to the current project, allowing the agent to substitute a local
same-named file. It defines one canonical workspace resolver, fail-closed
single-root behavior, explicitly configured multi-root access, exact-target
prompting, and TUI/headless/tool parity.

PRD-168 defines the implemented mode-aware policy for paths above or outside the current
workspace. It revises PRD-167's default out-of-scope decision so Safe mode
requests explicit approval before any outside-target I/O, while Yolo mode uses
an explicit unrestricted workspace policy without an agenthicc boundary prompt.
Plan remains read-only and blocked, OS/container permissions remain in force,
and mentions, filesystem tools, commands, workflows, subagents, headless runs,
resume, and replay all share the same resolver and policy decision.

PRD-169 specifies the cross-layer tool-call transaction invariant exposed by the
parallel `Read` regression. It makes lauren-ai validate and atomically commit
every assistant tool-call batch, makes provider adapters fail before sending
malformed history, and integrates durable repair, interruption, queued input,
workflow resume, and safe TUI/headless diagnostics in agenthicc.

PRD-170 specifies the missing end-to-end recovery contract for `/workflow
resume`. It covers durable recovery of running or paused checkpoints after a
process restart, exact phase/context and session-conversation rehydration,
tool-transaction repair, command discovery and run selection, repeated pause /
resume, and checkpoint-aware generated custom workflows.

PRD-171 is implemented as the process-wide session ownership boundary missing
from `--continue`. It prevents two terminals from opening the same durable
conversation, requires acquisition before transcript/journal/provider startup,
uses crash-recoverable PID/host/process-start identity, applies the same lease
to explicit resume, headless, background, and session-picker entry points, and
keeps the per-workflow claim as a nested defense-in-depth lease. Focused unit,
multi-process integration, and CLI E2E evidence is in the PRD's implementation
section.

PRD-173 defines the remaining workflow error-recovery contract. It ensures
setup failures, phase/provider/tool errors, timeouts, cancellations, and
checkpoint failures are classified and durably recorded. Valid contexts become
error-paused checkpoints that can be resumed from the exact phase and same
conversation; failures before context creation receive an explicit
diagnostic-only fallback record. It also makes `create_workflow` generate and
validate custom workflows that inherit this contract.

PRD-174 records the current tool audit for `create_workflow`. The underlying
capability, introspection, browser, MCP, cache, and checkpoint tools are mostly
current and tested; the remaining gap is the authoring boundary's incomplete
effective catalog and direct-to-published-directory generation path. It defines
source-backed tool/session snapshots, capability decision traces, optional
integration preflight, staged manifests, bounded generated-workflow smoke
validation, atomic publication, and provenance that downstream workflows can
inherit without weakening existing security, workspace, cache, conversation, or
resume contracts.

PRD-175 defines the runtime AGENTS.md integration. It connects the existing
project bootstrap artifact to one session-scoped, bounded instruction snapshot
that is injected into direct turns, workflows, subagents, and resume paths as a
stable cacheable system-prompt region. It keeps project guidance separate from
provider memory and the TUI transcript, records only redacted snapshot
provenance in checkpoints, preserves runtime capability and workspace
authority, and makes create_workflow-generated workflows inherit the contract.

PRD-176 defines the startup performance work required to separate minimal safe
bootstrap from progressive runtime readiness. It addresses eager imports,
all-session replay in `SessionService`, pre-first-frame changelog networking,
extension and skill discovery, optional MCP/browser initialization, and
heavyweight memory/index setup while preserving leases, workspace policy,
workflow/checkpoint recovery, and the append-only session event source of
truth.

PRD-177 defines the optimization and evidence contract for `reconstruct_site`.
It consolidates the 39-phase graph, makes research and screenshot evidence
durable and manifest-backed, externalizes large artifacts from checkpoints,
preserves one parent conversation and the prompt-cache contract, propagates
per-phase model settings, adds static/application/production profiles, and
makes validation re-entry bounded and artifact-aware.

PRD-178 is the implemented follow-on for observable UI fidelity. It makes the
opening reconstruct phases an evidence-complete study of routes, viewports,
visual states, interactions, responsive behavior, content, and assets, then
adds a tool-controlled research gate before implementation. It preserves
PRD-177's evidence store, conversation/checkpoint continuity, cache contract,
browser policy, and profile model while defining measurable baseline and
coverage requirements.

PRD-179 defines the contract that `create_workflow` must teach and validate
for generated custom workflows. It requires one canonical phase plan, a
reconstruct-style runtime annotation published to both `AppState` and the
workflow handle before every turn, and a typed boundary checkpoint after every
phase transition, retry, interruption, and terminal outcome. It keeps phase
metadata, mutable runtime projection, and durable resume context distinct
while preserving the parent conversation, cache contract, and existing
workflow policies.
It also requires resume reconciliation from verified durable state before any
phase prompt, preventing stale cursors or transcript summaries from restarting
completed phases.

PRD-186 specifies the profile-aware checkpoint topology contract exposed by the
`reconstruct_site` resume failure. It separates the full plugin registry graph
from the active profile/custom graph, persists the active topology identity,
derives phase indexes within that topology, validates the same coordinate
during recovery, and migrates unambiguous pre-topology checkpoints without
silently restarting a run at `INIT`.

PRD-187 specifies the missing stable `x-opencode-session` propagation for
OpenCode Go and compatible gateways. It reuses the existing
`SessionConversation.conversation_id`, binds it to the session-owned lauren-ai
transport at construction time, preserves it across turns, workflows,
subagents, retries, and resume, and keeps dynamic identity headers separate
from static secret headers.

PRD-188 implements the optional-run-ID `/workflow resume` contract. Omitted
IDs select the newest eligible durable workflow checkpoint using persisted
activity time, revision, and a stable run-ID tie-breaker, then reuse the same
validated explicit-ID recovery path without creating a new run.

PRD-189 implements the long-question rendering fix in `QuestionsOverlay`. It
applies the existing plan-review scrolling pattern to `ask_user` question text,
adding wrapped literal lines, fixed-height viewports, bounded keyboard
scrolling, resize-safe redraws, and regression coverage without changing the
question or answer contract.

PRD-190 proposes the missing OpenAI-compatible reasoning-content round-trip.
The OpenAI adapter currently accounts for reasoning tokens but drops the
assistant message's `reasoning_content`, so a subsequent tool-result request
can be rejected by Console Go. The PRD extends the canonical completion and
memory contracts, preserves the field through journals/checkpoints/resume, and
emits it only from the OpenAI-compatible serializer while keeping the
Anthropic thinking-block contract in PRD-137 separate.

PRD-191 implements idempotent interrupted-tool recovery and generation-scoped MCP
startup isolation. It addresses repeated recovery notices after one tool
interruption, preserves completed work and pending interactions across resume,
and ensures an unavailable optional MCP server such as `asyncmove` cannot
create an error storm or prevent healthy tools from loading.

PRD-192 implements a deadline-aware `ask_user` contract. It adds a configurable
60-second default timeout owned by `ApprovalService`, distinguishes timeout
from cancellation, answer, and failure, returns a structured result that lets
the agent make a best-effort decision with explicit assumptions, keeps all
security and phase-transition gates, and preserves question state across TUI
cleanup, background/headless adapters, resume, and generated workflows.

PRD-193 implements local, session-scoped `/loop` scheduling plus the `/loops`
job-management table for recurring prompts and registered slash commands. It
defines immediate-but-idle-safe dispatch, coalesced missed intervals, one
active loop per session, durable state with explicit resume, owner-lease
protection, finite lifetime and failure bounds, security-policy inheritance,
owner-safe run-now/deletion, and deterministic unit/integration/E2E coverage.

PRD-194 implements runtime phase control for `goal_flow`. It extends PRD-185's
stable planned-goal records with agent tools to postpone, skip, bring forward,
or logically delete a planned phase while preserving the immutable control
rails, active session conversation, safe tool boundaries, checkpoints, and
resume semantics.

PRD-195 addresses the operational compatibility gap around PRD-190. It makes
the lauren-ai 1.6.0 minimum explicit for base and MCP installations, adds a
runtime contract check, and defines bounded recovery for sessions whose
reasoning metadata was irreversibly lost under an older runtime. It does not
replace PRD-190's transport-level round-trip contract.

PRD-196 separates provider request retryability from workflow resumability.
It addresses the path where a permanent model/configuration error correctly
stops retries but is converted into a bare failed phase, bypassing the paused
workflow checkpoint and making the completed run unavailable to resume.

PRD-198 adds a separately bounded recovery budget for provider-originated
irrecoverable errors (default five retries after the initial request), keeps
transient transport retry semantics independent, and requires one durable
paused checkpoint at the same phase after exhaustion. It also raises the
default `ask_user` wait from 60 to 300 seconds across configuration, TUI,
background, headless, generated-workflow, and result-documentation paths.

PRD-211 investigates and specifies an attempt-aware fix for background
sessions and goal runs that display stale errors or `orphaned` state after a
worker has resumed. It separates `session_id` execution identity from
`run_id` aggregation, preserves old errors as attempt history, prevents a
late heartbeat alone from orphaning a verified-live process, and makes
session/run/TUI projections reflect current-attempt state.

PRD-212 implements attempt-scoped mode attestation for detached runs. The
requested mode is durable before launch; the canonical effective mode is
recorded only after production session initialization and before worker
dispatch. CLI/TUI projections distinguish pending, applied, and failed mode
state, and startup fails closed if the mode cannot be attested.

PRD-213 is implemented: accepted `/workflow resume` and ordinary continuation
resumes select the validated checkpoint workflow in both TUI session state and
the footer projection. The selection persists through completion and governs
the next ordinary turn; unsuccessful or ambiguous attempts preserve the prior
selection. Evidence is recorded in
[`prd-213-select-resumed-workflow-as-active.md`](prd-213-select-resumed-workflow-as-active.md),
with unit, integration, and end-to-end coverage.

PRD-214 specifies a reliable subagent result contract after an observed
exploration run returned tool-call inventories instead of findings. The
current pool can substitute `Executed tool call(s): ...` for an empty worker
response and mark it successful; the PRD requires report-backed completion,
session-scoped Markdown findings artifacts, parent-readable references, and
an explicit incomplete state. It complements PRD-180's general artifact
delivery design while preserving explorer read-only access to project files.

PRD-215 specifies a target-bound composer on the `agenthicc agents` details
page, with canonical editor parity and owner-side cross-process delivery. Live
sessions receive input through their current owner. Input to stale recoverable
sessions is durably queued and triggers background recovery of the same session
without foreground attachment. Ordinary text is forwarded as a normal target
turn and never implicitly selects, resumes, or restarts a workflow; explicit
target-side workflow commands remain available. The interactive table is
capped at ten rows per page and excludes deleted sessions.

PRD-216 implements the completed-session extension to that composer. A user
submission creates a new input-driven background attempt for the same
conversation, delivering the exact message before considering any old launch
intent. It supersedes PRD-215's completed-session rejection rule only; deleted
sessions remain ineligible, and workflow recovery is never inferred from the
message.

PRD-217 implements the end-to-end pass-through contract for input from the
agents details composer. The exact submitted payload reaches the selected
session's target input router; recovery does not inject a continuation turn or
infer workflow intent. Unit, integration, and details-view regression tests
cover live, recoverable, and completed sessions.

PRD-240 is implemented: the official OpenCode Go endpoint automatically binds
`x-opencode-session` to Agenthicc's stable conversation ID, while custom
gateways retain PRD-187's opt-in header behavior. Its structured
`MissingSessionID` response fails without consuming the irrecoverable-provider
retry budget. The background worker also replays a pending interrupted direct
turn with its original turn ID and idempotency ledger before delivering
deferred input. These are separate fixes—the reported missing-header response
is not evidence of malformed assistant/tool history. Provider diagnostics are
bounded and redacted; implementation and verification details are recorded in
[PRD-240](prd-240-consistent-agent-input-session-recovery.md).

PRD-241 is implemented: versioned turn provenance distinguishes direct turns
from workflow-phase turns, and typed recovery arbitration replaces the broad
session-wide workflow conflict check. A uniquely matching saved workflow is
restored before accepted input is delivered; ambiguous state remains
recoverable, and explicit workflow controls can reach the target behind a
blocked FIFO head.
See [PRD-241](prd-241-agents-input-with-conflicting-recovery-state.md) and the
background-sessions/storage guides.

PRD-242 is implemented: Agenthicc owns bounded automatic compaction for all
turn types, journal-backed replacements are transactional, and unsafe
durability/context outcomes preserve direct-turn recovery or a workflow
checkpoint with a specific detached-session category. See
[PRD-242](prd-242-resilient-detached-session-compaction.md), the
[memory guide](../docs/guides/memory.md), and the
[storage reference](../docs/reference/storage.md).

PRD-243 investigates the gateway-wrapped thinking-mode HTTP 400 requiring the
provider's prior `reasoning_content`. The supplied session journal confirms
the generic permanent-4xx retry classification and records successful
compactions before the rejection; it does not prove that compaction caused the
missing field because provider-bound messages and message-level lineage were
not recorded. The PRD specifies precise wrapper recognition with a no-retry
classification, protocol-safe history transformation and compaction, and
durable recovery that preserves the current workflow phase without exposing
or fabricating hidden reasoning.

PRD-244 is implemented: resume mounts the Live workspace before loading a
strict-bounded transcript preview, and `/history` pages older transcript events
on demand without inserting them into live scrollback. The preview and input
history share one event projection; provider journal and workflow state remain
complete. Payload-free startup timings and a 100k-event benchmark are included.
See the implementation record and verification references in
[PRD-244](prd-244-fast-live-session-attach.md).

PRD-245 is implemented: after `--continue` reclaims a session whose worker was
killed, `/detach` now verifies process identity and the current foreground
owner lease, reconciles only the exact dead attempt, and resumes the same
session. Live, dispatching, or unverifiable workers still fail closed, and the
handoff retains the selected config/model/profile; see the regression tests
and abrupt-kill guidance in [PRD-245](prd-245-recoverable-background-handoff-after-process-kill.md).

PRD-246 is implemented: compaction outcomes now preserve the bounded summary
classification and attempt count through local recovery, safely excerpt
eligible generated tool output only when complete-exchange pruning is
insufficient, count the full request context when supported, and leave
irreducible or failed candidates uncommitted for recovery. See
[PRD-246](prd-246-actionable-empty-summary-compaction-recovery.md) and the
compaction recovery coverage in the unit, integration, and E2E suites.

PRD-248 implements schema-aware context identity validation for workflow
resume. Recovery now treats the checkpoint as the canonical run owner, uses
the explicit `WorkflowPlugin.checkpoint_context_owner_workflow_name()` hook
for context-level owner identity, and preserves
`CreateWorkflowContext.workflow_name` as the authored workflow slug. Unit,
disk-backed integration, and process-restart E2E tests verify both valid
create-workflow recovery and genuine identity mismatch rejection. The session
ID supplied during implementation showed a separate `goal_flow` cancellation
in its readable event projection and did not reproduce this identity error;
the PRD records that evidence limitation rather than attributing the bug to
that session.

PRD-218 fixes foreground `/detach` when the prior background attempt is
completed. It reactivates the same session for eligible work, preserves the
conversation and goal-run identity, resumes only a recoverable workflow when
the foreground is idle, and avoids replaying a completed goal.

### BEAU series — Scrollback presentation (proposed)

The BEAU PRDs define a shared art direction, official-product research record,
complete appender-event ownership map, and normative render blocks for each
scrollback component. They refine presentation without changing conversation
events, persistence, execution, or AGX-11's live-rendering pipeline. Research
covers OpenCode, Claude Code, Codex, Qoder, Grok Build, and DeepSeek Harness;
where a product's public docs do not specify a TUI layout, the PRDs state that
limit rather than inventing a visual pattern. PRD-161, PRD-255, PRD-256, and
PRD-257 retain their existing event/state ownership and are harmonized through
explicit example blocks without duplicating their behavior.

- [BEAU-1 — Scrollback Art Direction, Research, and Full Renderer Map](beau-1-scrollback-art-direction-and-coverage.md)
- [BEAU-2 — Conversation Narrative, Progress, and Mention Blocks](beau-2-conversation-narrative-and-message-blocks.md)
- [BEAU-3 — Tool Activity, Exploratory Groups, and File Changes](beau-3-tool-activity-and-file-change-rendering.md)
- [BEAU-4 — Notices, Errors, Recovery, and Accessible Announcements](beau-4-notices-errors-and-recovery-rendering.md)
- [BEAU-5 — Workflow and Plan Mutation Render Blocks](beau-5-workflow-and-plan-mutation-rendering.md)

TUX-06 and TUX-08 (TUX series) supersede the render blocks of BEAU-2, BEAU-3
and BEAU-4. BEAU-1's renderer map and BEAU-5 stand.

Implement BEAU-1 as the shared visual contract, then BEAU-2 through BEAU-5.
Review PRD-161, PRD-255, PRD-256, and PRD-257 output against BEAU-1 while
preserving their established event and state semantics.

## Existing PRDs

The numbered PRDs in this directory record individual feature decisions and
acceptance criteria. Use
`rg '^# PRD|^#|^# BEAU' prds -g '*.md'` to search them by title.
When a PRD is implemented, update its status and link the implementation and
verification evidence. When superseded, keep the file and add a superseded-by
link rather than deleting the design history.

## Status convention

New or revised PRDs should include:

- status (`Proposed`, `In progress`, `Implemented`, `Superseded`, or
  `Historical`);
- date and scope;
- evidence-backed problem statement;
- goals and non-goals;
- acceptance criteria;
- rollout/migration and security considerations;
- verification commands or test references;
- links to superseding or related PRDs.
