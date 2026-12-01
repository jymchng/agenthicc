# Product requirements index

This directory contains the project's product requirements and implementation
notes. Many documents are historical design records; verify their status
against the current source before implementing them.

Older PRDs have been pruned: each series keeps its newest ten, and the numbered
sequence keeps PRD-270 to PRD-279 (plus PRD-268 until its pull request is
merged). Deleted PRDs remain in git history.

## Numbered PRDs

- [PRD-268 — Use a ChatGPT Plan (Including Its Codex Allowance) Through Sign in with ChatGPT (implemented, steps 0-5; Phase 0 passed 2026-11-30; real-account agent loop not yet verified)](prd-268-chatgpt-plan-sign-in-provider.md)
- [PRD-270 — A Finished Background Terminal Reaches the Foreground Agent, and the Agent Is Told It Will (implemented)](prd-270-background-terminal-completion-contract.md)
- [PRD-271 — create_workflow Authors One Module per Phase, Not One Large runner.py (reverted)](prd-271-create-workflow-phase-module-layout.md)
- [PRD-272 — Editable Phase Plans, at Design Time in create_workflow and at Run Time in Generated Workflows (reverted)](prd-272-editable-phase-plans.md)
- [PRD-273 — Bring the create_workflow Tool Surface Up to Date (reverted)](prd-273-create-workflow-tool-surface-audit.md)
- [PRD-274 — Say Why a Workflow Stopped When a Phase Runs Out of Attempts (implemented, core)](prd-274-visible-workflow-attempt-exhaustion.md)
- [PRD-275 — What goal_flow Should Do When a Phase Keeps Ending Without Its Transition (implemented)](prd-275-goal-flow-attempt-policy.md)
- [PRD-276 — create_workflow Validation Has One Mode, and It Advises (reverted)](prd-276-create-workflow-single-mode-advisory-validation.md)
- [PRD-277 — Fold Provider Retries into One Live, Animated Line (implemented)](prd-277-live-retry-line.md)
- [PRD-278 — Show the Reasoning Effort in the Status Line When One Is in Force (implemented)](prd-278-effort-indicator.md)
- [PRD-279 — Close the Gaps in Workflow and Turn Resumability (implemented, core)](prd-279-resumability-gaps.md)

### AGX series — Agents experience (in progress)

The AGX PRDs (prefix `agx-`, separate from the numbered sequence) come from a
study of `agenthicc agents` and of how OpenCode, Claude Code, Codex and Grok
Build present their agents. AGX-00 to AGX-04 (the study, the measurements and
the startup, registry and live-update foundations) are no longer kept here; the
others each own one improvement.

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

The TUX PRDs (in `tui-sleek/`) redesign the interactive screen. They come from a study of agenthicc run live beside Claude Code, Codex and OpenCode, plus Qoder's and DeepSeek Harness's documentation. The study (TUX-00, with the 21 findings F1–F21) is no longer kept here; its screenshots stay in `tui-sleek/screens/`. TUX-06 and TUX-08 supersede BEAU-2/3/4's render blocks.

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

### UXR series — a UX review of the interactive TUI (proposed)

The UXR PRDs (in `tui-ux-review/`) come from running agenthicc in tmux through
the journeys of one real session (a goal_flow run interrupted with Esc, then
repeated failing turns) against a scripted provider, at six terminal sizes, with
`NO_COLOR`, an ASCII locale and non-terminal streams. Each observation is marked
VERIFIED (seen on screen, with the steps) or LEAD (suspected from source, with
what would confirm it). The session's content is private and is not quoted. The
series finds what the TUX redesign left unwired or never covered; UXR-01 lists
what already works and what the review could not examine.

- [UXR-01 — Series overview, method and evidence](tui-ux-review/UXR-01-series-overview-and-evidence.md)
- [UXR-02 — Transient notices reach the screen, through one channel (P0)](tui-ux-review/UXR-02-transient-notices-reach-the-screen.md)
- [UXR-03 — Show the answer as it is written (P0)](tui-ux-review/UXR-03-show-the-answer-as-it-is-written.md)
- [UXR-04 — Say what Esc and Ctrl+C will do, and what state they left (P0)](tui-ux-review/UXR-04-say-what-esc-and-ctrl-c-will-do.md)
- [UXR-05 — Chrome that stays true: banner, modes, title, exit and resize (P1)](tui-ux-review/UXR-05-chrome-that-stays-true.md)
- [UXR-06 — A failed provider call says why and when it stops (P1)](tui-ux-review/UXR-06-failed-provider-calls-say-why.md)
- [UXR-07 — A resumed session says where you are (P1)](tui-ux-review/UXR-07-the-resumed-session-says-where-you-are.md)
- [UXR-08 — Start-up says what it is doing and says no to terminals it cannot serve (P1)](tui-ux-review/UXR-08-start-up-and-terminals-it-cannot-serve.md)
- [UXR-09 — Tool rows and approvals tell the truth (P2)](tui-ux-review/UXR-09-tool-rows-and-approvals-tell-the-truth.md)
- [UXR-10 — Use the whole screen; take the session with you (P2)](tui-ux-review/UXR-10-use-the-screen-and-take-the-session-with-you.md)

Order: UXR-02 first (UXR-04, UXR-05 and UXR-08 reuse its channel); then UXR-03
and the crash and silent-exit parts of UXR-08; then UXR-04 and UXR-05 (whose
resize part can ship alone); UXR-06 and UXR-07; UXR-09 and UXR-10 last. The
series holds ten PRDs, so the newest-ten rule prunes nothing.

### SUBAGENT series — subagent management

The SUBAGENT documents (prefix `SUBAGENT-`, separate from the numbered sequence)
come from a cross-harness study of how coding agents define, run and govern
subagents. SUBAGENT-01 to SUBAGENT-21, the research report and the series
audits are no longer kept here; SUBAGENT-22 to SUBAGENT-35 (in `subagents-nov/`)
remain. Each document carries an implementation-status section with per-goal
evidence.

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
- [SUBAGENT-32 — Project instruction files for the agent and every worker (implemented; issue #60 part 1)](subagents-nov/SUBAGENT-32-worker-project-instructions.md)
- [SUBAGENT-33 — Fork a worker from the parent's conversation (issue #60 part 2)](subagents-nov/SUBAGENT-33-fork-a-worker-from-the-parents-conversation.md)
- [SUBAGENT-34 — Subagent start and stop hooks (implemented; issue #63)](subagents-nov/SUBAGENT-34-subagent-start-and-stop-hooks.md)
- [SUBAGENT-35 — A background session stays alive for its subagent pools and wakes the agent when one finishes (implemented; issue #68)](subagents-nov/SUBAGENT-35-wake-background-runners-for-pools.md)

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
- [COMM-06 — A background session stays alive, idle, for its terminals and wakes the agent when one ends (implemented; extended to pools by SUBAGENT-35)](agent-comms-nov/COMM-06-idle-worker-wakes-on-terminal-completion.md)

### MCP series — MCP capabilities in agenthicc (proposed)

An audit of agenthicc's MCP support read against `lauren-mcp` and the MCP
specification (current revision `2026-07-28`), and the PRDs that close the gaps.
The audit and MCP-01 to MCP-04 are no longer kept here; MCP-05 to MCP-14
remain.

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
browser, web, MCP, workflow and control-plane tools), and ten PRDs that act on
its findings; see [`tools-review/`](tools-review/README.md). The review itself
(TOOLR-00) is no longer kept here.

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
[`workflow-composition/`](workflow-composition/README.md). The programme study
(WFC-00) and WFC-01 to WFC-04 are no longer kept here.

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

### BEAU series — Scrollback presentation (proposed)

The BEAU PRDs define a shared art direction, official-product research record,
complete appender-event ownership map, and normative render blocks for each
scrollback component. They refine presentation without changing conversation
events, persistence, execution, or AGX-11's live-rendering pipeline. Research
covers OpenCode, Claude Code, Codex, Qoder, Grok Build, and DeepSeek Harness;
where a product's public docs do not specify a TUI layout, the PRDs state that
limit rather than inventing a visual pattern.

- [BEAU-1 — Scrollback Art Direction, Research, and Full Renderer Map](beau-1-scrollback-art-direction-and-coverage.md)
- [BEAU-2 — Conversation Narrative, Progress, and Mention Blocks](beau-2-conversation-narrative-and-message-blocks.md)
- [BEAU-3 — Tool Activity, Exploratory Groups, and File Changes](beau-3-tool-activity-and-file-change-rendering.md)
- [BEAU-4 — Notices, Errors, Recovery, and Accessible Announcements](beau-4-notices-errors-and-recovery-rendering.md)
- [BEAU-5 — Workflow and Plan Mutation Render Blocks](beau-5-workflow-and-plan-mutation-rendering.md)

TUX-06 and TUX-08 (TUX series) supersede the render blocks of BEAU-2, BEAU-3
and BEAU-4. BEAU-1's renderer map and BEAU-5 stand.

Implement BEAU-1 as the shared visual contract, then BEAU-2 through BEAU-5.

## Existing PRDs

The numbered PRDs in this directory record individual feature decisions and
acceptance criteria. Use
`rg '^# PRD|^#|^# BEAU' prds -g '*.md'` to search them by title.
When a PRD is implemented, update its status and link the implementation and
verification evidence. When superseded, add a superseded-by link. Older PRDs
are pruned to the newest ten per series; their history stays in git.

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
