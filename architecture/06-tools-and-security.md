# 06 — Tools and security

## Tool families

`tools/` holds the tool implementations. `agent_tools.py` at the package root
gathers the built-in `@tool()` functions every session gets.

| Family | Module | What it does |
|---|---|---|
| Filesystem | `tools/fs/` | Read, write, delete, search, grep, patch, behind a `FilesystemBackend`. Sessions use `linux.py`; nothing in the runtime installs the router that would select `s3.py` or `pyodide.py` (see [prds/ARCH-01](prds/ARCH-01-remove-unreachable-code.md)) |
| Command execution | `tools/exec/` | `run_bash`, `run_command`, `run_python`, `run_tests`, and the terminal tools |
| Git | `tools/git/` | Structured git operations |
| MCP | `tools/mcp.py`, `tools/mcp_manager.py`, `tools/mcp_content.py`, `tools/mcp_server_config.py` | Bridge to MCP servers, session-scoped lifecycle and catalog |
| Browser | `tools/playwright/`, `tools/cloakbrowser/` | Optional session-scoped browsers with a navigation policy |
| Outlook | `tools/outlook/` | Microsoft Graph, and a Windows COM backend |
| Introspection | `tools/introspect/` | The agent reading agenthicc's own docs and source |
| TUI screenshot | `tools/tui_screenshot.py` | Drive and render a terminal UI |
| Web search | `skills/web_search.py` | Brave Search and page fetching |

Most families have two files: the implementation (`__init__.py`, class-based
`Tool`s) and `agent_tools.py` (the `@tool()` wrappers lauren-ai inspects). The
wrappers build a tool context from the turn's `ContextVar`s and call the class.

Shared pieces: `tools/base.py` (tool contracts), `tools/errors.py` (the result
envelope and error vocabulary), `tools/http.py` (the one HTTP client factory;
a tool must not create its own `httpx.AsyncClient`), `tools/fs/file_cache.py`
(a durable, freshness-checked read cache).

## The checks a tool call passes

Several independent boundaries apply. Each answers a different question. The
capability gate and the approval gate run as hooks, in that order, before the
tool. The path and network checks happen inside the tool as it resolves a path
or opens a connection; the diagram shows them in sequence only to list them.

```mermaid
flowchart TD
    C["Tool call from the model"] --> S{"Is the tool in this turn's surface?"}
    S -->|no| X1["Not offered to the model"]
    S -->|yes| G{"ToolCapabilityGate: is its capability blocked by the mode?"}
    G -->|blocked| X2["abort"]
    G -->|allowed| A{"ApprovalGate: does the mode require approval?"}
    A -->|denied| X3["abort"]
    A -->|approved or not required| W{"WorkspaceAccessPolicy: is this exact path allowed?"}
    W -->|no| X4["error result"]
    W -->|yes| N{"Network guard: is the host on the allow-list?"}
    N -->|no| X5["error result"]
    N -->|yes| R["Run"]
```

| Boundary | Module | Question |
|---|---|---|
| Tool surface | `runners/session_tools.py`, `plugins/registry.py`, the mode's tool filter, a phase's allowed capabilities | Which tools does the model see this turn? |
| Capability | `tools/capabilities.py`, `tools/capability_gate.py` | Is this tool's capability (`read`, `write`, `execute`, `control`, …) blocked by the mode? A hard block. |
| Approval | `tools/approval.py` | Must a human confirm this call? A soft block: the coroutine waits on an event while the overlay is shown. |
| Workspace path | `tools/workspace_access.py`, `tools/sandbox.py` | May this canonical path be used for this operation in this mode? |
| Network | `tools/sandbox.py`, `tools/http.py` | Is the destination on the configured allow-list? |
| Policy rules | `security.py` | The kernel's ordered `SecurityPolicy` rules; first match wins, default deny. Also per-agent capability scopes, which can only narrow a parent's. |

The path boundary is deliberately separate from capability policy.
`WorkspaceAccessPolicy` is session-scoped and carried in a `ContextVar`: there is
no process-wide `chdir` and no global workspace. That is what lets a subagent
worker bind a policy over its own git worktree and have every tool family work
there unchanged.

## Command execution

`tools/exec/` has more structure than the other families because a command is a
process with a lifetime:

- `child.py` starts the child process.
- `outcome.py` defines the outcome and deadline contracts.
- A foreground command registers with the session's `TerminalManager` while its
  tool call waits, so the UI can offer Ctrl+B.
- A background command (`background: true`, a phase with a background wait
  policy, or a `service`) is owned by the `TerminalManager`
  ([11](11-background-sessions-and-terminals.md)).
- On Linux, worktree-environment commands run under Bubblewrap and fail closed
  when it is missing.

## MCP

`tools/mcp_manager.py` owns the session's MCP servers: start, readiness,
failure, and the published catalog. Its state changes are kernel projection
events (`McpServerReady`, `McpServerFailed`, `McpCatalogPublished`).
`tools/mcp_content.py` shapes MCP results and schemas at the provider boundary.
`cli/mcp_config.py` persists server definitions.

## Links

- `tools` imports `config`, `supervised_tasks`, `kernel` and `reactive` at
  module level, and `runners`, `background` and `tui` lazily.
- Imported by nearly everything that runs a turn: `runners`, `workflows`,
  `subagents`, `plugins`, `skills`, `agents`, `modes`, `background`.
- Guide: `docs/guides/tools.md`, `docs/guides/security.md`,
  `docs/guides/command-execution.md`, `docs/guides/mcp.md`.
