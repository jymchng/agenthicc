# 12 — Automation: schedules, goal runs, parallel workers

These three components start work without a person typing each prompt. None of
them runs an agent itself. Each produces background sessions and lets the
background supervisor ([11](11-background-sessions-and-terminals.md)) run them.

```mermaid
flowchart LR
    SCH["schedules: a due occurrence"] --> SUP["BackgroundSupervisor"]
    RUNS["runs: a goal"] --> SUP
    WT["worktrees: a worker session"] --> SUP
    SUP --> W["worker -> headless session -> workflow or turn"]
    SCH -.->|"optional isolated worktree"| WT
```

## Scheduled workflows (`schedules/`)

A schedule runs a registered workflow in a repository on a recurrence.

| Module | Role |
|---|---|
| `model.py` | Typed durable records |
| `recurrence.py` | Validated one-shot, interval and five-field cron recurrence |
| `manager.py` | Schedule definition operations and the occurrence admission policy |
| `store.py` | Transactional SQLite: schedules, immutable revisions, run receipts |
| `scheduler.py` | The single-owner scheduler and the replay-safe dispatcher |

What keeps a schedule from running twice or with stale settings:

- An explicit service lease: one live scheduler per user.
- A due-cursor compare-and-swap and a unique occurrence key.
- A revision snapshot: an occurrence runs the revision it was admitted with.
- A deterministic session identity and a cross-process dispatch lock.
- An edited schedule stays paused until its new next-run time is reviewed and
  confirmed.

A schedule is validated against the registered workflow, the saved provider
profile and the Safe/Plan/Yolo ceiling. Mutation belongs in `manager.py`;
durable state belongs in `store.py`.

## Goal runs (`runs/`)

A goal run is a durable identity for "achieve this goal", which may span
several sessions.

| Module | Role |
|---|---|
| `model.py` | Typed durable goal-run models |
| `store.py` | Crash-tolerant local persistence under `~/.agenthicc/runs` |
| `manager.py` | Orchestration over the existing background supervisor |
| `cli.py` | The entry point `__main__` calls when a goal is given |

The `goal_flow` workflow ([07](07-workflows.md)) is what a goal run executes:
clarify the intent into goals, implement and verify each, then summarize.

## Parallel worker orchestration (`worktrees/`)

A coordinator runs several worker sessions at once, each in its own git
worktree, then integrates their results.

| Module | Role |
|---|---|
| `manager.py` | Safe git worktree lifecycle primitives |
| `coordinator.py` | Worker sessions and integration |
| `store.py`, `model.py` | Durable orchestration manifests under `~/.agenthicc/orchestrations` |
| `agent_tool.py` | The workflow tool for durable, git-isolated worker agents |
| `environment.py`, `environment_actions.py` | Trusted setup commands and named actions for a worktree |

This is not the per-worker isolation of a subagent pool. The table in
[08](08-subagents-and-worktrees.md) compares the two.

## Recurring prompts inside a session

`runners/loop_scheduler.py` (`/loop`) is the small sibling of all this: a
recurring prompt or command scoped to one session, stored in the session's
`loop.json`, and rehydrated on resume. It needs no supervisor because it lives
inside the session's own process.

## Links

- `schedules` imports `background` and `runners`; `worktrees` and the TUI lazily.
- `runs` imports `background`, `cli` and `runners`.
- `worktrees` imports `background` and `runners`.
- Guides: `docs/guides/scheduled-workflows.md`, `docs/guides/goal-runs.md`,
  `docs/guides/parallel-workers.md`, `docs/guides/worktree-environments.md`.
