# 13 — Extension points

A user or a project can add tools, skills, agents, workflows, modes, slash
commands and CLI commands without changing agenthicc. Each kind has one
registry and one discovery convention. Do not add a second.

## Where extensions live

Two roots are scanned: the user's `~/.agenthicc/` and the project's
`.agenthicc/`. A project entry overrides a user entry of the same name.

| Kind | Directory under each root | Loader | Registry |
|---|---|---|---|
| Tools | `tools/` (and `agents/<name>/tools/` for one agent) | `plugins/discovery.py` | `plugins/registry.py` |
| Skills | `skills/` | `skills/loader.py` | The command registry (as triggers) and the turn's skill scope |
| Agents | `agents/` (Markdown definitions; trusted Python `AgentPlugin` classes) | `agents/registry.py`, `agents/definitions.py` | `AgentsRegistry` |
| Workflows | `workflows/` (`<name>.py`, or a directory with `runner.py`) | `workflows/loader.py` | `WorkflowRegistry` |
| Modes | `modes/` (`MODE` / `MODES` exports) | `modes/plugin_loader.py` | `ModeRegistry` |
| Slash commands | `commands/` (`COMMAND` / `COMMANDS` exports) | `commands/plugin_loader.py` | `UnifiedCommandRegistry` |
| CLI commands | `cli/` | `cli/registry.py` | The CLI command index |
| Themes | `themes/` | `tui/theme.py` | — |

Agents have a fuller precedence, lowest first: built-in, Python plugins (user,
then project), user Markdown, project Markdown. The registry keeps the winning
spec per name and a catalog of every candidate with its state: active,
shadowed, invalid or untrusted.

## Trust

Importing a Python extension runs it with the user's permissions. So
`plugins/trust.py` allows an import only when the file is trusted:

- A file under a trusted root is trusted by location. In a normal session the
  only trusted root is the user's own `~/.agenthicc`.
- Any other file needs a trust record that binds its resolved path to the
  SHA-256 of its current bytes. Editing the file invalidates the record.

Records live in `~/.agenthicc/trust.json`, never in the repository.
`agenthicc trust` reviews and records them. Every loader asks
`trust.permits(path, kind=...)` before importing.

The agents registry asks the same store (`kind="agent"`); a definition that
fails is listed in the catalog as `untrusted` instead of being loaded. A project
skill whose publication is still pending is held back by the skill loader.

## Reload

`runners/reload.py` owns discovery and publication for a running session. A
reload covers four surfaces: `skills`, `tools`, `workflows`, `commands`. Each
publication gets a generation number, emits a `SessionReloaded` kernel event,
and reports per-item diagnostics (`untrusted`, `untrusted_modified`,
`import_error`, `missing_dependency`, `name_conflict`, `pending_marker`,
`invalid_manifest`, `capability_denied`).

A turn records which tool-surface generation it used
(`TurnToolSurfaceSelected`), so what a model was offered is auditable.

## Extensions the agent writes

Three built-in workflows author extensions: `create_workflow`, `create_tools`
and `create_skills` ([07](07-workflows.md)).

```mermaid
flowchart LR
    A["authoring workflow"] --> S["run-owned staging directory"]
    S --> V["validation: static checks + isolated import sandbox"]
    V -->|passes| I["plugins/authored.py: install with provenance"]
    I --> R["ReloadService publishes a new generation"]
    V -->|fails| X["repair loop in the workflow"]
```

- `workflows/authoring/scoped_tools.py` gives the model file tools confined to
  the staging root.
- `workflows/authoring/import_sandbox.py` inspects generated Python in an
  isolated, bounded subprocess.
- `plugins/authored.py` installs validated extensions and records their
  provenance and digests (`plugins/authored_types.py`).
- `runners/authored.py` publishes approved artifacts through the session's
  surfaces.

## Smaller extension surfaces

| Surface | Module | Notes |
|---|---|---|
| Slash commands | `commands/builtins.py`, `commands/registry.py` | One registry feeds completion, dispatch, aliases, argument hints and `/help`. A command that needs session-local state is intercepted in `TUISession`. |
| `@` mentions | `mentions/parser.py`, `mentions/matcher.py`, `mentions/injector.py` | Parse a mention, match files, inject content into the prompt |
| Skills | `skills/loader.py`, `skills/tools.py`, `skills/bootstrap.py`, `skills/installer.py` | A skill is a directory with a `SKILL.md`; it can narrow the turn's tools |
| Hooks | `tools/hooks.py` | Conveniences over lauren-ai's hook contract |
| MCP servers | `tools/mcp_server_config.py`, `cli/mcp_config.py` | Configured in TOML, not discovered from directories |

## Links

- `plugins` imports `tools`, `runners` and `workflows` at module level.
- `skills`, `agents` and `modes` import `tools`.
- `commands` has no module-level imports of other agenthicc packages; its
  handlers import what they need when they run, which keeps the registry cheap
  to load for completion.
- Guides: `docs/guides/plugins.md`, `docs/guides/commands.md`,
  `docs/guides/agent-library.md`, `docs/guides/hooks.md`,
  `docs/guides/custom-workflows-and-config.md`.
