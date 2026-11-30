# 02 — Entry points and CLI

## The entry point

`src/agenthicc/__main__.py` is the `agenthicc` command and `python -m agenthicc`.
Its `main()` makes four decisions, in order:

1. `agenthicc --version` prints the package version and returns before the
   parser is imported.
2. `cli.parser.parse_cli()` returns a `CLIContext` and the parsed namespace.
3. If a goal was given, `runs.cli.run_goal_cli` starts a goal run
   ([12](12-automation-schedules-and-goal-runs.md)).
4. If the namespace carries a subcommand entry, `cli.registry` dispatches it.
   Otherwise the session starts: `runners.headless._run_headless` with
   `--headless`, or `runners.tui_session._run_tui`.

Every import in `main()` is inside the branch that needs it. Starting a
subcommand does not import the TUI.

## The `cli` package

| Module | Responsibility |
|---|---|
| `cli/manifest.py` | Declarative manifest of the built-in commands |
| `cli/registry.py` | The command registry: the manifest plus plugin commands; dispatch |
| `cli/parser.py` | Builds `argparse` from the command index |
| `cli/commands/` | One module per command group |
| `cli/mcp_config.py` | Persistent MCP server configuration for `agenthicc mcp add` |

Command groups in `cli/commands/`:

| Module | Command surface | Reaches into |
|---|---|---|
| `background.py` | `agenthicc agents`: the agents hub and its commands | `background` |
| `config.py` | show, validate, profiles, init | `config`, `project_bootstrap` |
| `mcp.py` | persistent MCP servers | `cli/mcp_config.py`, `tools` |
| `provider.py` | `agenthicc provider login/logout/status`: provider sign-in (ChatGPT plan, PRD-268) | `providers/chatgpt` (lazily) |
| `runs.py` | goal runs | `runs` |
| `schedules.py` | scheduled workflows | `schedules` |
| `session_service.py` | client-neutral sessions | `session_service` |
| `sessions.py` | list, show, inspect, export sessions | `sessions`, `tui/runtime` |
| `trust.py` | `agenthicc trust`: review and trust a repository's Python extensions | `plugins/trust.py` |
| `workflows.py` | workflow discovery and headless execution | `workflows`, `runners/headless.py` |
| `worktrees.py` | inspect and recover parallel worker orchestration | `worktrees` |
| `authored.py` | inspect and approve staged authored extensions | `plugins/authored.py` |

## Two command systems

The names are close, so keep them apart:

- **CLI commands** (`cli/`) are what follows `agenthicc` in a shell.
- **Slash commands** (`commands/`) are what follows `/` inside a session. They
  are registered in `commands/builtins.py` or loaded from plugins, and dispatched
  by the TUI's command bus. See [13](13-extension-points.md).

## Links

- `cli` imports `background`, `worktrees`, `plugins`, `schedules`,
  `session_service`, `project_bootstrap`, `runs`, `runners` and `config` at
  module level, and the TUI, tools and workflows lazily.
- Three packages import `cli` at module level, all for `cli.context`
  (`CLIContext`, `CLIFlags`): `background`, `runners` and `runs`.
