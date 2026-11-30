---
title: "SUBAGENT-20: Subagent capability gaps, with evidence from five other harnesses, and proposed enhancements"
status: Study
created: 2026-11-29
baseline: main at 750d00b
related_prds:
  - prd-124
  - SUBAGENT-12 to SUBAGENT-19
  - COMM-00 to COMM-05
---

# SUBAGENT-20 — Capability gaps and proposed enhancements

> **Outcome on time limits (owner decision, 2026-11-30).** Subagents have no time
> cap and no per-role time cap. Gap G6 and proposal E1 (a role's own timeout as
> the default), and the `timeout_s` part of G5 and E8 (a per-task timeout), are
> therefore not pursued. SUBAGENT-21 built E1 and SUBAGENT-31 removed it again
> together with every other worker time limit. The rows below are kept as the
> study found them.

## 1. How this study was done

Three research agents ran in parallel, each read-only:

| Agent | Scope | Sources |
|---|---|---|
| A | agenthicc's subagent system | `src/agenthicc/subagents/`, `docs/guides/subagents.md`, the SUBAGENT and COMM PRDs |
| B | Claude Code, OpenAI Codex | Official docs and the `openai/codex` repository |
| C | Grok Build, DeepSeek Harness, Qoder | Official docs and repositories |

The claims about agenthicc that the proposals rest on were then re-checked
against the code by hand (section 7). The claims about other products were
**not** independently re-checked: they are the research agents' readings of the
cited pages, fetched 2026-11-29 through a summarising fetcher, so wording is
close paraphrase. Every external claim below carries its source key; follow the
link before relying on one.

Nothing in this document is implemented. It proposes; each proposal would need
its own PRD.

## 2. What agenthicc already does well

So the comparison is fair. agenthicc is ahead of, or level with, the other five
on these:

| Capability | agenthicc | Comparison |
|---|---|---|
| Per-worker git worktrees from the parent's uncommitted state, applied back atomically | `subagents/isolation.py` | Codex has no per-subagent worktrees (CX-sub, CX-spec). DeepSeek Harness has none: "Members share one checkout" (D6). Claude Code and Qoder create a worktree but document no automatic apply-back (CC-wt, Q3). |
| Runtime-observed completion evidence; a worker that only narrates fails with a named reason | `completion_evidence`, `_EvidenceHook` in `subagents/pool.py` | Not documented in any of the five. |
| Background by default, durable notice, wake of an idle parent | `subagents/delivery.py`, SUBAGENT-16, SUBAGENT-19 | Level with Claude Code, Grok and DeepSeek Harness (CC-sub, G1, D2). |
| Worker-to-parent questions, peer messaging, steering between tool calls | `subagents/communication.py` | Level with Grok and Codex V2 (G1, CX-spec). |
| Tool and policy inheritance that can only narrow | `subagents/policy.py` | Same principle as Codex (CX-sub). |
| Nested spawning with per-depth limits and tiers | `depth_limits`, `depth_tiers` | Claude Code allows three layers (CC-sub); Grok and DeepSeek default to one (G1, D2). |

## 3. Gaps, with the evidence on both sides

Each row: what agenthicc lacks (verified in code or its own docs), and who has it.

| # | Gap in agenthicc | Evidence in agenthicc | Who has it, and how |
|---|---|---|---|
| G1 | A finished worker cannot be continued. `retry_subagent` starts a fresh attempt; there is no follow-up to a finished worker. | No `resume`/`continue`/`fork` API in `subagents/`; `retry_worker` in `pool.py` | Claude Code: `SendMessage` to an agent id resumes it with "their full conversation history" (CC-sub). Codex: `resume_agent`, `followup_task` (CX-spec). Grok: `resume_from` inherits a finished child's transcript and tool state (G1). DeepSeek: `send_message` "cold-resumes" an inactive agent (D3). |
| G2 | A worker starts with only its task text. It gets no project instructions (`AGENTS.md`, `CLAUDE.md`), no project memory, and cannot be forked from the parent's conversation. | Greps of `pool.py` and `tool.py` for instruction files and memory find nothing; guide: "The worker does not share the parent's short-term message history" | Claude Code gives a subagent `CLAUDE.md` and a git-status snapshot, and has a separate *fork* that "inherits the entire conversation so far" and shares the prompt cache (CC-sub). Codex V2 forks history by default (`fork_turns`, CX-spec). DeepSeek ships `subagent` and `subagent_fork` as two tools (D2). |
| G3 | Default worker context is 8,000 tokens. | Guide: "Defaults to 8,000 tokens" unless `context:` or `default_context` is set | Claude Code: each subagent has its own full window and auto-compacts independently (CC-sub). Qoder: own context and compression (Q1). |
| G4 | No task dependencies. A pool is a flat fan-out; ordering exists only if the parent model calls again. | `_SpawnTaskInput` has `type`, `task`, `context`, `workflow`, `params`; no `depends_on` anywhere in `subagents/` | DeepSeek Agent Team: a durable task board with dependencies and compare-and-set revisions (D6). Claude Code: script-driven workflows with `pipeline()` and `parallel()` (CC-wf). Grok: persona input/output contracts so one persona's output feeds the next (G1). |
| G5 | No per-task timeout, model or isolation. `timeout_s` and `max_concurrent` apply to the whole call. | `_SpawnTaskInput` fields; SUBAGENT-15 non-goal: "No per-call isolation argument for the model" | Grok `spawn_subagent` takes `isolation`, `model`, `cwd` per call (G1). Claude Code takes a per-invocation `model` (CC-sub). Qoder sets `maxTurns` and `timeoutMins` per agent (Q1). |
| G6 | A role's timeout is overridden by the tool default. The implementer's 180 s never applies to a `spawn_subagents` call. | `max_turn_time_s=180.0` in `types.py`; the tool's 3600 s default wins in `pool.py` | — (an internal inconsistency, not a missing feature) |
| G7 | No turn, token, cost or pool-time budget for a worker. | `_UNBOUNDED_TURNS = sys.maxsize` in `pool.py`; `usage.py`: "Subagents have no limits of any kind" | Claude Code and Qoder: `maxTurns` (CC-sub, Q1). Qoder: `timeoutMins` (Q1). Codex: `job_max_runtime` style wait timeouts (CX-schema). |
| G8 | Workers cannot use another provider. A cheaper model on the same provider works. | `tool.py`: "model provider … does not match session provider" | DeepSeek Harness: pluggable delegation backends including Codex and Claude Code children, with host-authorised routes (D1, D2). Codex itself forbids it (`model_provider` cannot be overridden, CX-sub), so this is a choice, not a universal feature. |
| G9 | No user hooks on subagent start or stop. | Grep for `SubagentStop`/`on_subagent` finds only kernel event names | Claude Code: `SubagentStart` adds context; `SubagentStop` exit code 2 "Prevents the subagent from stopping" (CC-hooks). Codex: the same pair (CX-hooks). Qoder: both, with `command`, `http`, `prompt` and `agent` hook types (Q1). |
| G10 | A retried worker loses its isolation and runs in the parent's workspace. | Guide: "A retry of a worker … runs in your workspace, not in a fresh worktree" | — (an internal inconsistency) |
| G11 | No conflict handling when two workers change the same file: the first to finish is applied, the other keeps its branch. | `integrate_one` in `isolation.py`; guide: "the one that finishes first is applied" | DeepSeek: advisory `writeScopes` on tasks and a prompt telling the integrating agent to review the diff and run tests (D2, D6). Codex: the tool tells the parent to give each task "a disjoint write set" (CX-spec). Neither resolves conflicts automatically. |
| G12 | Pool worktrees get no environment bootstrap and no git-ignored files. | SUBAGENT-15: "a trusted `WorktreeEnvironment` manifest hook is future work" | Claude Code and Qoder: `.worktreeinclude` copies git-ignored files into a new worktree (CC-wt, Q3). |
| G13 | Subagent output reaches the parent with an untrusted label, but is not scanned. | `subagents/delivery.py` labels worker text untrusted | Claude Code: the report is scanned and delivered "under a header marking it as subagent output"; instructions in it "carry no authority from you" (CC-sub). |
| G14 | No per-pool cost or token total in the panel. | Guide: "it shows no cost or token total" | Claude Code: `/workflows` shows "each agent's token usage"; `/usage` attributes to subagents (CC-wf, CC-costs). Not documented for Grok, DeepSeek or Qoder. |
| G15 | Background wake exists only in the TUI. | SUBAGENT-16 non-goal: wake support for headless and service runners "is a follow-up" | DeepSeek: a notice reaching an idle parent starts a new model request (D2). |
| G16 | The model is not told how much nesting is left. | No depth notice in the worker prompt assembly | DeepSeek: at the cap, the tool errors and a "remaining levels 0" notice is injected (D2). |

## 4. Proposed enhancements

Ordered by value for the effort, and grouped by what they change.

### Tier 1 — fix what is inconsistent (small, no new concept)

| # | Enhancement | Closes | Where |
|---|---|---|---|
| E1 | A role's `max_turn_time_s` is the default when the call gives no `timeout_s`; the tool default applies only to roles without one. | G6 | `subagents/pool.py`, `subagents/tool.py` |
| E2 | A retried file-changing worker gets a fresh worktree, like its first attempt. | G10 | `SubagentPool.retry_worker`, `subagents/isolation.py` |
| E3 | Raise the default worker context to the model's usable window, with compaction, instead of a fixed 8,000 tokens. | G3 | `SubagentSettings.default_context`, worker memory construction |
| E4 | Tell the worker its remaining nesting depth in its prompt, and say so in the error at the cap. | G16 | Worker prompt assembly in `pool.py` |
| E5 | Show the pool's token and cost total in the panel; the ledger already attributes spend per worker. | G14 | `tui/workspace/overlays/subagents.py`, `subagents/usage.py` |

### Tier 2 — the three largest capability gaps

**E6. Continue a finished worker (closes G1).**
`continue_subagent(pool_id, worker_id, message)`: the worker resumes with its
transcript and tool state and runs another turn. Four of the five harnesses have
this (CC-sub, CX-spec, G1, D3). It turns "the reviewer found three problems"
into a follow-up to the same implementer instead of a new worker that must
rediscover the context. agenthicc already keeps a per-worker transcript
(`subagents/transcripts.py`) and a journal; the missing piece is rehydrating a
worker's memory from them. Constraint: the finished-pool handle cap
(`MAX_FINISHED_POOL_HANDLES = 32`) decides how long a worker stays continuable,
and that limit must be stated in the tool's error.

**E7. Give a worker the project's instructions, and offer a fork (closes G2).**
Two parts:

- Every worker receives the project instruction files the main agent receives.
  Today a worker can break a project rule it was never shown.
- A `fork: true` task option starts the worker from the parent's conversation
  up to the current turn, as Claude Code, Codex V2 and DeepSeek do (CC-sub,
  CX-spec, D2). Fork is for "do this with everything you know"; a fresh worker
  remains the default because it is cheaper and keeps the parent's context out.

The fork must respect the rule that a child's policy can only narrow, and must
not copy an in-flight tool exchange (DeepSeek excludes "the in-flight one", D2).

**E8. Per-task options and budgets (closes G5, G7).**
Add to a task: `timeout_s`, `model`, `effort`, `max_turns`, and to the pool an
optional token budget. Per-task model lets the parent send a search to a cheap
model and an implementation to a strong one in the same pool, which Grok and
Claude Code support per call (G1, CC-sub). Budgets are the missing brake: a
worker today can run without limit. Per-call `isolation` stays out, as
SUBAGENT-15 decided: it is the operator's setting.

### Tier 3 — orchestration

**E9. Task dependencies inside one pool (closes G4).**
`depends_on: [task_id]` on a task. The pool runs a task when its dependencies
have succeeded, passes their results into its context, and fails dependents of a
failed task with a named reason. This is the smallest version of what DeepSeek's
task board and Claude Code's `pipeline()` provide (D6, CC-wf). It removes a
round trip through the parent model for "review after implement", and it is the
natural place for a verifier: a `verifier` task that depends on an `implementer`
task.

agenthicc already has workflows for multi-phase work. The line to hold: a
dependency graph inside a pool is for one fan-out; anything with phases,
approvals or resumption stays a workflow.

**E10. Subagent start and stop hooks (closes G9).**
Two lifecycle hooks, on the existing lauren-ai hook contract: start can add
context; stop can refuse completion with a reason, which sends the worker back
for one more turn. Three harnesses ship exactly this pair (CC-hooks, CX-hooks,
Q1). It gives users a place to enforce "tests must pass before a worker
reports", which today only completion evidence approximates.

Caution: `CLAUDE.md` says "No hidden corrective 'nudge' turn". A stop hook is
not hidden (the user configured it, and the refusal is recorded), but the PRD
must make the extra turn visible in the transcript and count it.

### Tier 4 — worth a decision before any design

| # | Question | Evidence |
|---|---|---|
| E11 | Copy git-ignored files into a pool worktree (`.worktreeinclude`), or run a trusted setup command there? | Claude Code and Qoder use `.worktreeinclude` (CC-wt, Q3); agenthicc already has trusted worktree environments in `worktrees/environment.py` for a different worktree system |
| E12 | Scan worker output for instruction-shaped text before it reaches the parent? | Claude Code does (CC-sub). agenthicc labels it untrusted. Scanning adds a failure mode (false positives) |
| E13 | Allow a worker on another provider? | DeepSeek Harness does, behind host-authorised routes (D1, D2). Codex forbids it (CX-sub). It widens the credential and policy surface |
| E14 | Advisory write scopes per task, so overlapping work is refused at spawn? | DeepSeek `writeScopes` (D6); Codex asks for "a disjoint write set" in prose (CX-spec) |
| E15 | Wake for headless and background runners? | SUBAGENT-16 deferred it; DeepSeek has it (D2) |

### Issues

Each proposal is a GitHub issue. The owner decides by labelling it
`should-implement` or `should-NOT-implement`; nothing is built before that.

| Proposal | Issue |
|---|---|
| E1 | [#54](https://github.com/jymchng/agenthicc/issues/54) |
| E2 | [#55](https://github.com/jymchng/agenthicc/issues/55) |
| E3 | [#56](https://github.com/jymchng/agenthicc/issues/56) |
| E4 | [#57](https://github.com/jymchng/agenthicc/issues/57) |
| E5 | [#58](https://github.com/jymchng/agenthicc/issues/58) |
| E6 | [#59](https://github.com/jymchng/agenthicc/issues/59) |
| E7 | [#60](https://github.com/jymchng/agenthicc/issues/60) |
| E8 | [#61](https://github.com/jymchng/agenthicc/issues/61) |
| E9 | [#62](https://github.com/jymchng/agenthicc/issues/62) |
| E10 | [#63](https://github.com/jymchng/agenthicc/issues/63) |
| E11 | [#64](https://github.com/jymchng/agenthicc/issues/64) |
| E12 | [#65](https://github.com/jymchng/agenthicc/issues/65) |
| E13 | [#66](https://github.com/jymchng/agenthicc/issues/66) |
| E14 | [#67](https://github.com/jymchng/agenthicc/issues/67) |
| E15 | [#68](https://github.com/jymchng/agenthicc/issues/68) |

## 5. What not to copy

| Mechanism | Why not |
|---|---|
| Opt-in delegation written into the tool contract (Codex: requests for thoroughness "do not count as permission to spawn", CX-spec) | agenthicc's stated purpose for subagents is speed through parallelism |
| Finished agents holding a concurrency slot until closed (CX-spec) | Adds a cleanup duty for the model with no benefit here |
| Shared checkout for all members (DeepSeek D6) | agenthicc's per-worker worktrees are the stronger design |
| Three separate layers of agent, persona and role (Grok G1) | agenthicc has one role type and Markdown definitions; a second and third layer would repeat the duplication ARCH-02 is removing |

## 6. Inconsistencies found in agenthicc's own documents

Found by agent A while reading; each is a small documentation fix.

| Where | Says | Code |
|---|---|---|
| `architecture/08-subagents-and-worktrees.md` | Ten built-in roles including `security_reviewer`; a role supplies "a turn limit" | Nine built-ins; `security_reviewer` is a docstring example; turns are unbounded |
| `docs/guides/subagents.md` | `max_concurrent` is "four by default" | `SubagentSettings.max_concurrent` is 16 |
| `docs/guides/subagents.md` | The effort ladder is listed twice, once with `max` and once without | — |
| `CLAUDE.md` | "No hidden corrective 'nudge' turn" | A finalisation turn on an empty reply and a corrective turn for a tool call written as text exist |

The first row is an error in the architecture study written earlier in this same
effort. The last row is either a rule to restate or two code paths to remove;
that is the owner's call.

## 7. What was verified, and what was not

Re-checked against the code by hand on 2026-11-29:

| Claim | Check |
|---|---|
| Turns are unbounded | `_UNBOUNDED_TURNS = sys.maxsize`, passed as `max_turns` in `pool.py` |
| A cross-provider override is refused | The message in `tool.py` |
| A task has no dependency field | `_SpawnTaskInput`; one `depends_on` match in `subagents/`, a docstring |
| Workers get no instruction files | No match for `AGENTS.md` or `CLAUDE.md` in `pool.py` or `tool.py` |
| No user subagent hooks | Two matches for the hook names, both kernel event names |
| Finished handles are capped at 32 | `MAX_FINISHED_POOL_HANDLES = 32` |
| A retry loses isolation | The sentence in `docs/guides/subagents.md` |
| The implementer's role timeout is 180 s | `max_turn_time_s=180.0` in `types.py` |

Not verified:

- Every claim about another product. They come from the cited pages as read by
  a research agent.
- That built-in roles receive the nested spawn tool when `max_depth > 1`. Agent
  A inferred it from reading the code and did not run it.
- Any behaviour at runtime. This study ran no test.

Open conflicts in the external sources, reported as found: Grok's two primary
sources disagree on whether `explore` has shell access (G1 against G2); Grok's
parallel cap of eight appears only in a secondary source; whether Codex's V1 or
V2 multi-agent tools are the default was not found.

## 8. Sources

Claude Code: **CC-sub** https://code.claude.com/docs/en/sub-agents ·
**CC-teams** https://code.claude.com/docs/en/agent-teams ·
**CC-wf** https://code.claude.com/docs/en/workflows ·
**CC-wt** https://code.claude.com/docs/en/worktrees ·
**CC-hooks** https://code.claude.com/docs/en/hooks ·
**CC-costs** https://code.claude.com/docs/en/costs

Codex: **CX-sub** https://learn.chatgpt.com/docs/agent-configuration/subagents ·
**CX-hooks** https://learn.chatgpt.com/docs/hooks ·
**CX-wt** https://learn.chatgpt.com/docs/environments/git-worktrees ·
**CX-spec** https://raw.githubusercontent.com/openai/codex/main/codex-rs/core/src/tools/handlers/multi_agents_spec.rs ·
**CX-schema** https://raw.githubusercontent.com/openai/codex/main/codex-rs/core/config.schema.json

Grok Build: **G1** https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/16-subagents.md ·
**G2** https://docs.x.ai/build/features/subagents

DeepSeek Harness: **D1** https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/subagent/README.md ·
**D2** https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/subagent/tool-subagent/README.md ·
**D3** https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/subagent/tool-subagent-control/README.md ·
**D6** https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/team/agent-team/README.md

Qoder: **Q1** https://docs.qoder.com/cli/subagent ·
**Q3** https://docs.qoder.com/cli/parallel-tasks
