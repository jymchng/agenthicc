# 14 — Configuration and modes

## Configuration

`config.py` is one module (about 3,400 lines) that loads, merges and types
every setting. `AgenthiccConfig` is the result; `SessionContext.cfg` carries it.

### Precedence

`load_config` documents the order, lowest to highest:

1. Hardcoded defaults.
2. User-global file: `~/.agenthicc/agenthicc.toml`.
3. Per-project file: `.agenthicc/agenthicc.toml` (also `agenthicc.toml` and the
   dot-prefixed variants at the project root).
4. Environment: provider shorthand variables (`ANTHROPIC_API_KEY`,
   `OPENAI_MODEL`, …), then `AGENTHICC_<SECTION>_<KEY>`, which wins over the
   shorthands.
5. CLI `--set section.key=value` and `--set-secret section.key=ENV_VAR`.

Environment variables always override both files, so CI and shell profiles
control credentials and model selection without touching checked-in config.
`--config` or `AGENTHICC_CONFIG` replaces the auto-discovered project file.

### What it feeds

```mermaid
flowchart LR
    F["TOML files + env + CLI"] --> L["load_config"]
    L --> C["AgenthiccConfig"]
    C --> LLM["build_llm_config -> lauren-ai LLMConfig"]
    C --> K["kernel SystemSettings + SecurityPolicy"]
    C --> M["mode defaults and per-mode workflow"]
    C --> T["tool settings, MCP servers, network allow-list"]
    C --> S["SubagentSettings, background settings"]
    C --> W["per-workflow params (WorkflowPlugin.build_params)"]
```

- **Provider and model.** `SUPPORTED_PROVIDERS` lists the provider names
  (`anthropic`, `openai`, `ollama`, `litellm`). `PROVIDER_DEFAULT_MODELS`
  resolves the default model; do not copy a model name into documentation
  without checking that mapping. `build_llm_config` produces the lauren-ai
  configuration.
- **Reasoning effort.** `effort.py` defines one ordered ladder, custom strings,
  and the precedence between `[execution] effort`, `--effort` and `/effort`.
  `/effort LEVEL` is an immediate control command, and a running session turn
  reads the effective value before each provider request
  (`runners/live_effort.py`), so it applies from the next request.
- **Security.** `security.py` translates and evaluates the policy
  ([06](06-tools-and-security.md)).
- **Template.** `config_template.py` generates a complete, inert TOML template
  for `agenthicc config init`.
- **Credentials at rest.** `auth.py` holds the `TokenStore`: the operating
  system keyring, with an owner-only file at `~/.agenthicc/tokens.json`.

Related small modules: `user_state.py` (what agenthicc remembers about this
machine's user between runs, in `~/.agenthicc/state.json`), `sessions.py` (the
session index helpers), `project_bootstrap.py` (`agenthicc init` and `/init`),
`release_notes.py`.

## Modes

A mode shapes what the agent may do. `tui/runtime/mode_manager.py` holds the
runtime's own types (`RuntimeMode`, `ModeRegistry`, `ModeManager`) and the
canonical modes, used by interactive and headless sessions alike.

The `modes/` package is an older, parallel set of types. The runtime uses only
`modes/plugin_loader.py` and the `Mode` dataclass that a mode plugin exports,
and adapts each one to a `RuntimeMode`. `modes/manager.py`, `modes/registry.py`
and `modes/builtin.py` are imported by tests only (see
[prds/ARCH-02](prds/ARCH-02-one-implementation-per-concept.md)).

| Mode | Effect on side-effecting tools |
|---|---|
| Safe | Allowed after approval: their capabilities are in `approval_required` |
| Plan | Blocked: their capabilities are in `blocked_capabilities` |
| Yolo | Allowed without approval |

A mode carries:

- `blocked_capabilities`: a hard ceiling enforced by `ToolCapabilityGate`.
- `approval_required`: capabilities that need a human answer, enforced by
  `ApprovalGate`.
- A tool filter, a system-prompt patch and a badge.
- `default_workflow`: the workflow a user's message runs in this mode, if any.

A mode is the ceiling for everything beneath it. A workflow phase intersects
its own allowed capabilities with the mode's. A subagent's policy can only
narrow its parent's. A scheduled workflow is validated against the mode ceiling
before it is admitted.

Custom modes are discovered from `modes/` directories
([13](13-extension-points.md)).

## Links

- `config` imports `kernel` and `tools` at module level (and `tools` imports
  `config`: one of the two import cycles at package level, see
  [16](16-dependency-map.md)).
- `effort`, `auth`, `result_contracts` and `types` import no other agenthicc
  package.
- Guides: `docs/guides/configuration.md`, `docs/guides/security.md`.
