# agenthicc architecture

This directory explains what agenthicc is made of and how the parts connect. It
is written for someone who is about to change the code and needs to know which
component owns a behaviour, what it depends on, and what depends on it.

agenthicc is a Python 3.11+ agent runtime built on
[lauren-ai](https://github.com/lauren-framework/lauren-ai). lauren-ai supplies
the provider transports, the agent loop, tool dispatch and hooks. agenthicc
supplies everything around them: sessions, durable state, workflows, subagents,
tools, security, the terminal UI and background execution.

## How to read it

Start with the overview, then read the file for the component you are changing.

| File | Covers |
|---|---|
| [01-system-overview.md](01-system-overview.md) | The whole system in one page: layers, the two state containers, one turn end to end |
| [02-entry-points-and-cli.md](02-entry-points-and-cli.md) | `agenthicc` command, argument parsing, command dispatch |
| [03-kernel.md](03-kernel.md) | Event-sourced domain state: events, reducer, processor |
| [04-session-runtime.md](04-session-runtime.md) | Building a session, session ownership, the TUI and headless runners |
| [05-agent-turn.md](05-agent-turn.md) | One agent turn: prompt, provider loop, tool boundary, notices, failures |
| [06-tools-and-security.md](06-tools-and-security.md) | Tool families, capabilities, approval, workspace and network boundaries, MCP |
| [07-workflows.md](07-workflows.md) | Phases, runners, the workflow stack, checkpoints and recovery |
| [08-subagents-and-worktrees.md](08-subagents-and-worktrees.md) | Worker pools, policy, communication, notices, git isolation |
| [09-memory-and-conversation.md](09-memory-and-conversation.md) | The conversation journal, provider memory, compaction, the three memory tiers |
| [10-tui.md](10-tui.md) | Reactive state, rendering, input, terminal backends |
| [11-background-sessions-and-terminals.md](11-background-sessions-and-terminals.md) | Background sessions, hosted sessions, the session service, owned terminals |
| [12-automation-schedules-and-goal-runs.md](12-automation-schedules-and-goal-runs.md) | Scheduled workflows, goal runs, parallel worker orchestration |
| [13-extension-points.md](13-extension-points.md) | Tools, skills, agents, workflows, modes and commands a user or project can add, and trust |
| [14-configuration-and-modes.md](14-configuration-and-modes.md) | Configuration merge, provider selection, effort, Safe/Plan/Yolo |
| [15-persistence.md](15-persistence.md) | Every durable store, its owner and what reads it back |
| [16-dependency-map.md](16-dependency-map.md) | The measured import graph between packages, and how to regenerate it |
| [prds/](prds/README.md) | The architecture review: what to remove, merge and separate, with evidence and a regression plan |

## The component map

Sizes are source lines under `src/agenthicc/`, measured on 2026-11-29 (about
200,000 in all). They show where the weight is, not what matters most.

| Layer | Packages | Lines |
|---|---|---|
| Entry | `__main__`, `cli` | 5,000 |
| Domain state | `kernel` | 1,300 |
| Session runtime | `runners` | 27,200 |
| Work | `workflows`, `subagents`, `worktrees` | 56,800 |
| Capabilities | `tools`, `agent_tools`, `security`, `plugins`, `skills`, `agents`, `modes`, `commands`, `mentions` | 32,900 |
| Conversation | `memory` | 4,900 |
| Presentation | `tui`, `reactive` | 40,100 |
| Out-of-terminal execution | `background`, `session_service`, `schedules`, `runs` | 23,800 |
| Shared foundations | `config`, `config_template`, `effort`, `auth`, `supervised_tasks`, `result_contracts`, `types`, `sessions`, `user_state` | 5,100 |

```mermaid
flowchart TD
    CLI["Entry: __main__, cli"] --> RUN["Session runtime: runners"]
    RUN --> TUI["Presentation: tui, reactive"]
    RUN --> WF["Workflows"]
    RUN --> TURN["Agent turn (runners.agent_turn)"]
    WF --> TURN
    TURN --> LAI["lauren-ai: transport, agent loop, tool executor"]
    TURN --> TOOLS["Tools and security"]
    TURN --> SUB["Subagents"]
    SUB --> TURN
    TURN --> MEM["Memory and journal"]
    RUN --> KERNEL["Kernel: events, reducer, processor"]
    TURN --> KERNEL
    BG["Background, session service, schedules, runs"] --> RUN
    CLI --> BG
    EXT["Extensions: plugins, skills, agents, modes, commands"] --> RUN
    CFG["config, security, effort"] --> RUN
```

## Rules these documents follow

- **They describe the code, not the plan.** Product requirements live in
  `prds/`. When a PRD and the code disagree, these files follow the code.
- **They name files and symbols, not line numbers.** Line numbers go stale with
  the next edit; a symbol can be searched for.
- **The links between packages are measured.** The dependency tables come from
  the import graph in [16-dependency-map.md](16-dependency-map.md), which
  includes the script that produced them.
- **They do not repeat the guides.** `docs/guides/` explains how to use and
  operate each feature. These files explain how the parts fit together and
  point to the guide when one exists.

Related reading: `CLAUDE.md` (maintainer rules, ownership map, invariants),
`docs/guides/architecture.md` (the published runtime guide) and
`docs/reference/storage.md` (the full storage reference).
