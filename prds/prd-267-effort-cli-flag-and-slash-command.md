---
title: "PRD-267: An --effort Flag, an /effort Command, and an Ordered Effort Ladder"
status: Implemented
version: 0.1.0
created: 2026-11-28
scope: "top-level reasoning effort: an ordered ladder shared by the three existing vocabulary tuples, custom effort strings, the --effort CLI default, the /effort slash command, [execution] effort persistence, and the precedence chain"
related_prds:
  - PRD-162 # Provider connection profiles and OpenAI-compatible endpoints
  - PRD-190 # OpenAI-compatible reasoning_content round-trip
  - PRD-266 # Endpoint-derived model autocompletion (companion change in the same session surface)
tags:
  - cli
  - slash-commands
  - reasoning-effort
  - config
  - subagents
  - compatibility
---

# PRD-267 — An `--effort` Flag, an `/effort` Command, and an Ordered Effort Ladder

**Related documents:** [PRD-266 — endpoint-derived model
autocompletion](prd-266-model-autocompletion-from-endpoint.md) (companion change
in the same session surface) · [PRD index](README.md) ·
[PRD-190 — OpenAI-compatible `reasoning_content`
round-trip](prd-190-opencode-go-reasoning-content-roundtrip.md) ·
[PRD-162 — provider connection profiles](prd-162-provider-connection-profiles-and-modal-endpoints.md)

## 1. Summary

Reasoning effort exists in agenthicc, but only where a subagent asks for it.
Three hard-coded six-value tuples define the vocabulary
(`agents/definitions.py:92`, `config.py:1381`, `subagents/tool.py:89`), a
per-type `effort:` field carries it through definition files
(`agents/definitions.py:138`), and exactly one code path turns it into a
request: `subagents/pool.py:705-751`. A top-level turn cannot express effort at
all — `ExecutionSettings` (`config.py:1045`) has no effort field, and the
provider options assembled in `runners/agent_turn.py:3127-3143` never set
`reasoning_effort`. There is no `--effort` flag, no `/effort` command, and the
word "effort" does not appear in `cli/parser.py`, `cli/context.py` or
`background/model.py` at all.

This PRD promotes effort to a first-class, session-wide setting without
disturbing the subagent behaviour that already exists: an ordered ladder
(`none < minimal < low < medium < high < xhigh < max`) that extends the current
vocabulary, a `custom <string>` escape hatch forwarded verbatim, an `--effort`
CLI flag as the per-process default, an `/effort` slash command that changes the
live session and reports the active value, and `/effort save` to persist it into
`[execution] effort`. Precedence is `--effort` > live session > config. A
`custom` value that cannot be a legitimate HTTP body is rejected with a bounded
message at parse time, never at request time.

## 2. Evidence-backed current state

### 2.1 Where `--effort` would attach

- `src/agenthicc/cli/parser.py:47` — `def _add_global_flags(parser: argparse.ArgumentParser) -> None:`
  is the single place global flags are declared. It is invoked three times:
  `:197` (`_add_global_flags(bootstrap_parser)`), `:222` and `:248`
  (`_add_global_flags(parser)`), covering the bootstrap parse, the real parser
  and the fast-help path. One addition therefore makes `--effort` visible to
  discovery, execution and `--help` alike.
- The closest precedent is `--priority` at `:63-71`: the only existing flag
  combining `choices=("urgent", "normal", "low")`, an explicit `default`, and a
  `dest` (`goal_priority`).
- Sibling flag shapes: `--headless` `:80-84`; `--mode` `:90-96`
  (`dest="mode_name"`); `--agent` `:97-103` (`dest="agent_name"`); `--set`
  `:135-141` (`action="append"`, `dest="set_overrides"`); `--set-secret`
  `:142-152`.
- `--dangerously-skip-permissions` at `:163-172` ends its help text with
  `"Intentionally not settable in agenthicc.toml."` — the documented precedent
  for a flag with deliberately *no* config counterpart. `--effort` is the
  opposite case and must say so.
- Flag → context → session: `class CLIContext` at `src/agenthicc/cli/context.py:28`,
  with `set_overrides: tuple[str, ...] = ()` at `:37`,
  `mode_name: str | None = None` at `:43`, `agent_name: str | None = None` at
  `:45`. It is built by `_build_ctx` at `src/agenthicc/cli/parser.py:255`, which
  reads `mode_name=getattr(ns, "mode_name", None)` at `:274`, and handed to the
  session by `_run_tui` at `src/agenthicc/__main__.py:28-32`.

### 2.2 The background-session trap

`class LaunchSpec` at `src/agenthicc/background/model.py:370-382` records only
`config_path`, `set_overrides`, `set_secret_overrides` and
`dangerously_skip_permissions`, and `_launch_from_flags` at
`src/agenthicc/cli/commands/background.py:602-612` populates exactly those. Any
flag absent from `LaunchSpec` is silently dropped when a detached session is
resumed or retried. A grep for `effort` across `cli/parser.py`,
`cli/context.py` and `background/model.py` returns **no matches**, so this gap
is currently empty but is the first thing a naive `--effort` implementation
would fall into.

### 2.3 The vocabulary, triplicated and unordered

- `src/agenthicc/agents/definitions.py:92` —
  `_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")`
- `src/agenthicc/config.py:1381` —
  `_SUBAGENT_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")`
- `src/agenthicc/subagents/tool.py:89` —
  `_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")`

All three are **six** values (not three), identical, and independent: no shared
import, no rank, no numeric level, no ordering metadata. Each is used only for
membership:

- `src/agenthicc/agents/definitions.py:356-358` —
  `effort = _text(values, lines, "effort", path, limit=16).casefold()`;
  `if effort and effort not in _EFFORTS: raise DefinitionError(path, lines["effort"], f"effort must be one of {', '.join(_EFFORTS)}")`.
- `src/agenthicc/config.py:1271-1273` — `effort = self.default_effort.strip().casefold()`.
- `src/agenthicc/config.py:1276-1280` —
  `if effort and effort not in _SUBAGENT_EFFORTS:` →
  `"subagents.default_effort must be one of " + ", ".join(_SUBAGENT_EFFORTS)`.
- `src/agenthicc/subagents/tool.py:399-402` — the tool-call validator returns
  `{"error": f"effort must be one of {', '.join(_EFFORTS)}"}`.
- `src/agenthicc/subagents/tool.py:1283` — `effort_schema["enum"] = list(_EFFORTS)`,
  i.e. the closed set is advertised to the model in JSON schema.

Per-type plumbing: `src/agenthicc/agents/definitions.py:138-139`
(`#: Reasoning effort passed through provider request options for subagents.` /
`effort: str = ""`) and write-back at `:549-550`
(`if spec.effort: lines.append(f"effort: {spec.effort}")`). Config plumbing:
`src/agenthicc/config.py:1242` (`default_effort: str = ""`) and load at `:2964`
(`default_effort=_as_str(subagent_data.get("default_effort"), "").strip().casefold()`).
Operator-facing prose: `src/agenthicc/config_template.py:262` —
`_field(lines, "default_effort", "", "empty inherits provider effort")`.

### 2.4 The only working effort path is subagent-scoped

- `src/agenthicc/subagents/pool.py:705` —
  `def _worker_effort(spec, *, default_effort, call_effort, provider_options) -> str:`
  with the docstring "Resolve type, operator, then inherited provider reasoning
  effort." — precedence call effort → `spec.effort` → `default_effort` →
  inherited provider `reasoning_effort`.
- `src/agenthicc/subagents/pool.py:737` —
  `def _request_options_with_effort(request_options, effort) -> object:` copies
  the provider mapping, sets `provider["reasoning_effort"] = effort`, and
  returns `replace(request_options, provider=provider).resolve()` for a
  `RequestOptionSettings`, `replace(request_options, provider=provider)` for a
  `RequestOptions`, or `RequestOptions(provider={"reasoning_effort": effort})`
  at `:751` when there is nothing to inherit.
- `src/agenthicc/subagents/pool.py:755` — `_request_options_without_effort`
  drops only that option for the single one-shot retry.

### 2.5 The top-level gap, verified by execution

- `src/agenthicc/config.py:1045` — `class ExecutionSettings:`. It has
  `request_options: object | None = field(default=None, repr=False)` at
  `:1111` but **no** effort field. Verified: loading a config and inspecting
  `c.execution.__dataclass_fields__` yields no key containing `eff` and
  `hasattr(c.execution, "effort")` is `False`.
- `src/agenthicc/runners/agent_turn.py:3127-3143` assembles
  `{"temperature", "top_p", "max_completion_tokens", "request_options",
  "transport_max_retries", "transport_retry_base_delay_s",
  "transport_retry_max_total_s"}`, then resolves a `RequestOptionSettings` at
  `:3136-3141`. `reasoning_effort` is never among them.
- Consumers that must stay consistent: compaction passes
  `request_options=execution.request_options` at
  `src/agenthicc/runners/agent_turn.py:2538`; the session hand-off passes
  `request_options=ctx.cfg.execution.request_options` at
  `src/agenthicc/runners/tui_session.py:5511`.
- Related machinery: `class RequestOptionSettings` at `src/agenthicc/config.py:674`,
  `resolve()` at `:744-765`, `redacted()` at `:767`; the `[execution]` loader at
  `:2595`; serialisation at `:2109-2110`.
- **`[execution]` silently ignores unknown keys.** Verified by execution: a
  config containing `[execution] provider = "openai"` plus `effort = "high"`
  loads without error, and `load_config(..., cli_overrides=["execution.effort=max"])`
  is likewise tolerated. This differs from `[providers.*]`, which rejects
  unknown keys (`config.py:809-812`), from `RequestOptionSettings`
  (`:698-700`, `f"{path} contains unknown option(s): …"`) and from
  `client_options` (`:429-434`, `"contains unsupported client option(s)"`). Consequences the PRD must be honest about:
  writing `[execution] effort` today is harmless but inert, and
  **`--set execution.effort=high` does not work today** — it is accepted and
  silently dropped, not honoured. Forward compatibility is therefore free, but
  no behaviour change may be claimed until the field is read.

### 2.6 The command table `/effort` joins

- `src/agenthicc/commands/builtins.py:1698` —
  `BUILTIN_COMMANDS: list[Command] = [`, registered by
  `reg.register_many(BUILTIN_COMMANDS)` at `:2077`.
- `Configuration`-group members sit at `:1813`, `:1826`, `:1835`, `:1852`,
  `:1872`, `:1880`, `:1888`, `:1934`, `:1957`, `:1967`, `:1991`, `:2045`.
- Structural template — `/skills` at `:1966-1974`: `group="Configuration"`,
  `argument_hint="[reload]"`, `busy_policy=BusyPolicy.IMMEDIATE_READ_ONLY`,
  `busy_policy_resolver=_read_only_without_args`,
  `completions_factory=_reload_action_matches`, `handler=_cmd_skills`.
  `/model` at `:1956-1964` is the neighbouring shape.
- `Command` fields at `src/agenthicc/commands/command.py:216-236`:
  `name: str` `:216`, `completions_factory: CompletionsFactory | None = None`
  `:231` (`CompletionsFactory` at `:209`), `busy_policy: BusyPolicy = BusyPolicy.QUEUE`
  `:235`. `CommandContext.start_task` is declared at `:141`.
- Handler precedent: `_cmd_mode` at `src/agenthicc/commands/builtins.py:1591`,
  which trims `ctx.args`, falls back to a plain console listing
  (`f"{mark} {mode.name}  {mode.description}"` at `:1605`) when there is no
  overlay, and otherwise opens a `ChoicePickerOverlay`. That is exactly the
  shape a bare `/effort` needs: report the active value, list the ladder.
- Completion precedent: `_reload_action_matches(prefix) -> list[str]` at
  `:772-773` (`return ["reload"] if "reload".startswith(prefix.casefold()) else []`)
  and `_workflow_action_matches` at `:776-780`. `_read_only_without_args` at
  `:751-753` implements "argument-free query is immediate, actions queue".
- Persistence precedent: `save_model` at
  `src/agenthicc/runners/tui_session.py:4276` →
  `save_config_value(table, key, value, path=None) -> Path` at
  `src/agenthicc/tui/preferences.py:54`, whose docstring is "Only the one line
  changes: comments, ordering and every other table stay as written. A missing
  table is appended." It writes `key = "value"` (quoting and escaping the
  value) into `user_config_path()` (`:32-43`), so `/effort save` produces
  `[execution] effort = "high"` in one call.
- Generated template: `src/agenthicc/config_template.py:201-218` renders the
  `[execution]` section by dataclass reflection (`_dataclass_fields(... cfg.execution ...)`)
  with a `skip=frozenset({...})` at `:205-213` for the five non-scalar fields,
  so a new scalar `effort` field appears in the generated template with no
  template edit.

### 2.7 Docs and tests to keep honest

- `docs/reference/cli.md:19-26` is the global-flag table
  (`--headless`, `--goal`, `--detach`, `--json`, `--workflow`, `--mode`,
  `--agent`, `--config`, …); `--mode` prose also appears in
  `docs/usage/05-modes.md`, `docs/guides/quickstart.md` and `README.md`.
- Tests that pin current behaviour: `tests/unit/test_config.py:44-54`
  (`default_effort = " HIGH "` normalisation) and `:114-124`
  (`test_subagent_model_routing_settings_reject_invalid_effort`);
  `tests/unit/test_agent_library.py:88`, `:117`;
  `tests/unit/test_subagent_pool.py:896`
  (`test_type_model_effort_and_context_are_applied_and_context_is_clamped`) and
  `:940` (`test_unsupported_effort_retries_once_without_only_that_option`);
  `tests/unit/test_subagent_pool_runtime_coverage.py:184-194`;
  `tests/unit/test_subagent_plugin.py:94`
  (`test_definition_model_effort_and_context_reach_registered_type`);
  `tests/unit/test_skills_runner.py:92`. These must keep passing **unmodified**;
  they are the regression fence for FR-10.

## 3. Problem

1. **Effort is unreachable at the top level.** Only subagents can ask for it
   (§2.4). An operator who wants a cheaper, faster top-level turn — or a more
   deliberate one — has no surface for it, and `ExecutionSettings` has no field
   to carry it (§2.5).
2. **There is no authoritative ordering.** Three tuples agree on membership and
   disagree with nothing, but none records that `high` is more than `medium`
   (§2.3). Any future "increase effort one step" affordance, tier comparison, or
   documentation table needs an ordering that exists nowhere today.
3. **Newer provider values cannot be expressed.** `max` (and provider-specific
   strings such as `ultra`) are outside the closed tuples, so even a subagent
   cannot opt in without editing three source files and the tool schema enum.
4. **The vocabulary is triplicated.** Adding one value means three edits plus
   the schema enum (`tool.py:1283`) plus the template prose
   (`config_template.py:262`), with three separate error messages to update.
5. **A naive flag would be silently lost.** `LaunchSpec` (§2.2) records a fixed
   flag subset, so `--effort` would disappear on detached resume/retry.
6. **`--set execution.effort=…` is inert today** (§2.5) — tolerated by the
   loader and then dropped. Any documentation implying it already works would be
   wrong.

## 4. Goals

1. Add an ordered ladder `none < minimal < low < medium < high < xhigh < max`
   that extends, without contradicting, the existing six values.
2. Allow `custom <string>` forwarded verbatim as the provider's
   `reasoning_effort`, validated for length and charset at parse time, with a
   bounded error on a bad value.
3. Provide `--effort` as the per-process default, visible to `--help`, honoured
   by the TUI and preserved across detached resume/retry.
4. Provide `/effort <value>` changing the live session and `/effort` reporting
   the active value and its source.
5. Provide `/effort save` and `/effort --save` persisting to `[execution] effort`,
   while plain `/effort`, `/effort <value>`, and `--effort` never write config.
6. Define and enforce the precedence chain `--effort` > live session > config.
7. Keep subagent and workflow-phase effort resolution exactly as it is.

## 5. Non-goals

- **Subagent and workflow-phase effort resolution is unchanged.** `_worker_effort`
  (`subagents/pool.py:705`), `_request_options_with_effort` (`:737`), the
  per-type `effort:` definition field (`agents/definitions.py:138`),
  `[subagents] default_effort` (`config.py:1242`) and the tool-call `effort`
  argument (`subagents/tool.py:399-402`) keep their existing precedence. A new
  `[execution] effort` does **not** become a new fallback for a subagent that
  specifies none; "empty inherits provider effort" (`config_template.py:262`)
  stays the documented rule. Making subagents inherit the session effort is a
  separate decision with its own cost model.
- Per-phase or per-turn effort overrides inside a workflow.
- Automatic effort selection (heuristics based on prompt length, tool count, or
  failure history).
- Changing `temperature`, `top_p`, or any other sampling parameter.
- Adding effort to the model-completion surface (PRD-266).
- Reasoning **display**: `reasoning_content` round-trip (PRD-190) is untouched.
- Validating that a provider accepts a given effort string; an unsupported
  value remains the provider's call and keeps the existing one-shot retry
  behaviour at `subagents/pool.py:755` for subagents.

## 6. Product contract

### 6.1 One ladder, one source of truth

The canonical vocabulary is the ordered tuple

```
none < minimal < low < medium < high < xhigh < max
```

It is defined **once** in the codebase and imported by the three existing
call sites, so `_EFFORTS` / `_SUBAGENT_EFFORTS` become aliases rather than
independent literals (FR-1). Existing error messages keep their exact text
(they are asserted), so the alias must render identically —
`", ".join(...)` over the same values.

The ladder is *additive*: all six existing values keep their meaning, keep
validating, and keep appearing in the JSON schema enum. `max` is appended.

### 6.2 `custom <string>` is verbatim, bounded, and validated early

`custom` is a prefix, not a value: `/effort custom ultra` and
`--effort custom:ultra` (one CLI token) both mean "send `ultra` as
`reasoning_effort`". The forwarded string is sent **unchanged** — no casefolding
(provider strings are case-sensitive in practice), no trimming beyond the
delimiter, no reordering.

Validation is at parse time, with one bounded message:

- length between 1 and 64 characters;
- charset `[A-Za-z0-9._:-]` (letters, digits, dot, underscore, colon, hyphen);
- no whitespace, no control characters, no quotes, no non-ASCII.

A rejected value never reaches a request. The error names the rule violated,
not a stack trace, and the offending value appears in the message only after
the same charset check (so a control character cannot be echoed into the
terminal).

### 6.3 `--effort` is the per-process default

`--effort VALUE` sets the effort for the process, applied to top-level turns
from the first turn. It accepts any ladder value and the `custom:<string>`
form. It is declared in `_add_global_flags` (`cli/parser.py:47`), so it is
visible in `--help`, parsed by the bootstrap parser (`:197`) and the real one
(`:222`/`:248`), carried on `CLIContext` beside `mode_name`/`agent_name`
(`cli/context.py:43-45`), and preserved across detached resume/retry by being
added to `LaunchSpec` (`background/model.py:370-382`) and `_launch_from_flags`
(`cli/commands/background.py:602-612`).

Invalid values are rejected by `argparse` at parse time with exit code 2 for
the closed ladder; a malformed `custom:` payload uses the same bounded message
as §6.2.

### 6.4 `/effort` reports; `/effort <value>` changes the live session

- `/effort` with no argument prints the active effort, the source that
  supplied it (`--effort`, session, or config), and the ladder with the active
  value marked — the `_cmd_mode` listing shape (`builtins.py:1591-1608`):
  `* high  (from --effort)` plus the ordered rows.
- `/effort <value>` changes the **live session only**, applies from the next
  turn, and reports the new value and its source.
- `/effort custom <string>` sets a custom value under §6.2's rules.
- Completion offers the ladder values through `completions_factory`, using the
  `_reload_action_matches` pattern (`builtins.py:772-773`).
- `/effort` refuses outside the TUI for the *change* form (mirroring
  `/model`'s `"/model needs the interactive TUI."` at `builtins.py:901-906`)
  and still *reports* in a non-interactive context.

### 6.5 Persistence is explicit and never implicit

- `/effort save` and `/effort --save` write `[execution] effort = "<value>"` to
  the user configuration through `save_config_value("execution", "effort", value)`
  (`tui/preferences.py:54`), which preserves comments and ordering and appends
  a missing table.
- **Nothing else writes config.** Plain `/effort <value>`, `/effort`, and
  `--effort` never write. `--effort` is a per-process default, not a
  preference; the `--dangerously-skip-permissions` help note
  (`cli/parser.py:163-172`) is the precedent for documenting a flag that
  deliberately has no config counterpart.
- `/effort save` with no prior `/effort <value>` saves the currently active
  value, whatever its source, and says which value it wrote.
- A `custom` value is saved verbatim as `custom:<string>` so the round trip
  through `[execution] effort` is lossless.

### 6.6 Precedence: `--effort` > live session > config

Resolution for a top-level turn:

1. `--effort` given on this process's command line → that value, for the life
   of the process, even if `/effort` later changes the session (the flag is
   the operator's explicit per-process instruction). `/effort` reports
   `(from --effort)` in this state and says the flag wins until restart.
2. Otherwise the live session value set by `/effort <value>`.
3. Otherwise `[execution] effort` from the user/project configuration.
4. Otherwise empty → no `reasoning_effort` key is sent, which is exactly
   today's behaviour.

Rule 1 must not make `/effort` a no-op silently: the command still records the
session value and says plainly that the flag currently overrides it.

### 6.7 What reaches the provider

Exactly one key: `provider["reasoning_effort"]`, set the same way
`_request_options_with_effort` already sets it (`subagents/pool.py:737-751`),
on the top-level turn's `request_options`. No other provider option is added,
removed, or reordered, and a value that resolves to empty sends no key at all.

## 7. Functional requirements

### FR-1 — One ordered ladder, three aliases

Define the canonical ordered effort vocabulary once — `none < minimal < low <
medium < high < xhigh < max` — in a module importable by
`agents/definitions.py`, `config.py` and `subagents/tool.py` without a cycle
(the new module must not import those three). `_EFFORTS` and
`_SUBAGENT_EFFORTS` become aliases of it. All three error messages keep their
current text and value order for the six pre-existing values, so existing
assertions and the `tool.py:1283` schema enum remain valid, with `max`
appended.

### FR-2 — Ordering is queryable

Expose the rank of a ladder value and a total ordering over the ladder
(`rank(value) -> int | None`, unknown/`custom` → `None`). `/effort` reporting
and any future step-up/step-down affordance must use it rather than comparing
strings.

### FR-3 — `custom <string>` forwarding with parse-time validation

Accept `custom:<string>` (CLI, one token) and `custom <string>` (slash command,
two tokens). Validate 1–64 characters against `[A-Za-z0-9._:-]`, then forward
the string verbatim as `provider["reasoning_effort"]`. On failure, return one
bounded message naming the rule; never include the raw value unless it passes
the charset check.

### FR-4 — `--effort` as the per-process default

Declare `--effort` in `_add_global_flags` (`cli/parser.py:47`) with a `dest`
(e.g. `effort`), a one-line help that mentions the ladder and `custom:<string>`,
and validation that rejects an unknown ladder value at parse time. Carry it on
`CLIContext` (`cli/context.py`) and apply it as the top-level turn's effort for
the process.

### FR-5 — `--effort` survives detached sessions

Add the flag to `LaunchSpec` (`background/model.py:370-382`) and populate it in
`_launch_from_flags` (`cli/commands/background.py:602-612`), so a detached
session's resume and retry use the effort it was launched with. Existing
`LaunchSpec` records without the field must still load (default empty).

### FR-6 — `[execution] effort` config key

Add a scalar `effort: str = ""` field to `ExecutionSettings`
(`config.py:1045`), read it in the `[execution]` loader (`:2595`) with the same
`strip().casefold()`-then-validate treatment `default_effort` receives at
`:2964`/`:1271-1273`, and accept the ladder plus `custom:<string>`. An empty
value means "send nothing". Because the loader tolerates unknown keys today,
old binaries reading a new config keep working, and new binaries reading an old
config see `""`.

### FR-7 — Top-level effort reaches the provider

In `runners/agent_turn.py:3127-3143`, after the existing
`RequestOptionSettings` resolution at `:3136-3141`, set
`provider["reasoning_effort"]` when the resolved effort is non-empty — by
reusing the same transformation `_request_options_with_effort`
(`subagents/pool.py:737-751`) performs, not by duplicating it. Compaction
(`agent_turn.py:2538`) and the session hand-off (`runners/tui_session.py:5511`)
must observe a consistent value.

### FR-8 — `/effort` command registration and reporting

Register `Command(name="/effort", group="Configuration", …)` in
`BUILTIN_COMMANDS` (`builtins.py:1698`) following `/skills` (`:1965-1974`):
`argument_hint="[value|save]"`, `busy_policy=BusyPolicy.IMMEDIATE_READ_ONLY`,
`busy_policy_resolver=_read_only_without_args` (`:751-753`),
`completions_factory` over the ladder and `save`, handler `_cmd_effort`.
No argument → active value + source + marked ladder, in the `_cmd_mode`
listing shape (`:1591-1608`). With an argument → live-session change,
applies from the next turn, reports the new value and source.

### FR-9 — `/effort save` and `/effort --save` persist; nothing else writes

`/effort save` and `/effort --save` call
`save_config_value("execution", "effort", value)` (`tui/preferences.py:54`)
and report the file written. `/effort`, `/effort <value>`, `/effort custom …`
and `--effort` never write any file. If the session's effort came from
`--effort`, `save` persists that value and says so.

### FR-10 — Subagent behaviour is untouched

`_worker_effort` (`pool.py:705`), `_request_options_with_effort` (`:737`),
`_request_options_without_effort` (`:755`), the per-type `effort:` field
(`agents/definitions.py:138-139`, write-back `:549-550`), `[subagents]
default_effort` (`config.py:1242`, load `:2964`, validation `:1271-1280`), and
the tool-call `effort` argument (`subagents/tool.py:399-402`, schema `:1283`)
keep their current semantics. Adding `max` must not change what any existing
value does, and `[execution] effort` must not become a subagent fallback. The
tests in §2.7 pass unmodified.

### FR-11 — Documentation

`docs/reference/cli.md:19-25` gains `--effort`; the `/effort` command is added
to the TUI command reference; §6.6's precedence and §6.5's "flag never writes
config" rule are stated in both places; the ladder and the `custom:<string>`
syntax are documented with one example each.

## 8. Non-functional requirements

- **NFR-1 Compatibility.** No existing config, definition file, or `effort:`
  value changes meaning; a config with no `[execution] effort` behaves exactly
  as today (no `reasoning_effort` key). Old binaries tolerate the new key
  (§2.5), new binaries tolerate its absence.
- **NFR-2 No silent loss.** Any surface that accepts `--effort` must preserve
  it across every execution path that re-launches work — notably detached
  background sessions (FR-5).
- **NFR-3 Bounded errors.** Every rejection (unknown ladder value, malformed
  `custom`, over-length `custom`) produces one line naming the rule and the
  accepted vocabulary; no traceback, no unbounded echo of user input.
- **NFR-4 No request shape drift.** Exactly one provider key is added, and only
  when the effort is non-empty; `redacted()` (`config.py:767`) and every
  serialisation path stay credential-free and unchanged in shape.
- **NFR-5 Determinism.** The ladder's order is fixed and total; completion and
  listing output order is the ladder order, not alphabetical.
- **NFR-6 Testability.** Resolution (flag > session > config) is a pure
  function of three inputs, unit-testable without a TUI.

## 9. Decisions taken

The five open questions were put to the operator and the clarification request
timed out; the following were taken as the least destructive choices and are
recorded with rationale so a reviewer can overturn one without re-deriving the
rest.

- **D-1 (clarification assumption 4) — The ladder is additive: `none < minimal < low < medium < high < xhigh
  < max`, and the three tuples keep their identity as aliases.** Rationale: the
  tuples hold six values (§2.3) and are asserted by four test files (§2.7);
  replacing them with a different vocabulary would break subagent definitions
  and the tool schema enum. Appending `max` is the only direction that adds
  capability without changing any existing meaning. The ordering is new
  information (nothing in the source ranks the values), so FR-2 makes it
  explicit rather than implied by tuple position.
- **D-2 (clarification assumption 4) — `custom` is forwarded verbatim with length and charset validation,
  not mapped onto a provider-specific enum.** Rationale: providers already
  disagree about this vocabulary, and `lauren-ai` transports `reasoning_effort`
  as an opaque string (`pool.py:737-751` does no mapping). Mapping `custom`
  onto anything would silently falsify the operator's instruction. Validation
  is bounded and pre-flight so a bad value fails at parse time with a readable
  message rather than as a provider 400 after a paid round trip.
- **D-3 (clarification assumption 5) — `--effort` is a per-process default; `/effort <value>` is the live
  session; only `save` persists; precedence is flag > session > config.**
  Rationale: this mirrors `--mode`, whose documented behaviour is "an explicit
  CLI mode overrides a persisted session mode" (`docs/reference/cli.md:24`), so
  the mental model is already established. Making the flag write config would
  contradict the `--dangerously-skip-permissions` precedent of a flag that
  deliberately does not (`cli/parser.py:163-172`). Making the session value win
  over the flag would make `--effort` unpredictable in scripts. `/effort`
  reporting `(from --effort)` keeps the override visible instead of silent.
- **D-4 (clarification assumption 6) — Effort scope is the top-level turn only; subagent and workflow-phase
  effort inherit nothing new.** Rationale: subagent effort already has a
  four-step resolution chain (§2.4) that four test files pin (§2.7), and its
  cost model differs — a session-level default silently re-pricing every
  worker is a behavioural change disguised as a convenience. Non-goal §5 states
  this explicitly so the boundary is reviewable.

## 10. Acceptance criteria

1. `--effort high`, `--effort max` and `--effort custom:ultra` are accepted;
   `--effort bogus` fails at parse time with a message listing the ladder and
   does not start a session.
2. `--effort` appears in `--help` and in the bootstrap parse path; a session
   started with it sends `reasoning_effort` on its first top-level turn.
3. A detached session launched with `--effort high` still sends `high` after
   resume, and after retry.
4. A config with `[execution] effort = "medium"` and no flag sends `medium`; the
   same config with `--effort low` sends `low`.
5. `/effort` with no argument prints the active value, its source
   (`--effort`, session or config) and the ladder with the active value marked.
6. `/effort xhigh` changes the next turn's `reasoning_effort` to `xhigh` and
   writes no file; `/effort custom ultra` forwards `ultra` verbatim.
7. `/effort save` writes exactly one line, `effort = "<value>"`, into
   `[execution]` of the user config, preserving comments and ordering, and
   reports the file; `/effort --save` does the same.
8. `/effort`, `/effort <value>` and `--effort` leave the user configuration
   byte-identical (verified by checksum before/after).
9. Precedence: with `--effort`, a session, and a config value all present, the
   flag's value is sent and `/effort` reports `(from --effort)`; with no flag,
   the session value wins; with neither, the config value wins; with none, no
   `reasoning_effort` key is sent.
10. `custom:` payloads that are empty, longer than 64 characters, or contain a
    space, quote, control character or non-ASCII character are rejected with
    one bounded message and no request.
11. The ladder reports seven values in order `none, minimal, low, medium, high,
    xhigh, max`, and `rank()` orders them strictly; `custom` values rank
    `None`.
12. A subagent with `effort: high`, a `[subagents] default_effort`, and a
    `[execution] effort` all set resolves to `high` (no change from today), and
    a subagent with no effort still inherits the provider effort rather than
    the session effort.
13. `tests/unit/test_config.py`, `test_agent_library.py`, `test_subagent_pool.py`,
    `test_subagent_pool_runtime_coverage.py`, `test_subagent_plugin.py` and
    `test_skills_runner.py` pass unmodified.
14. `docs/reference/cli.md` documents `--effort`, its precedence, and that it
    never writes config; the `/effort` command appears in the TUI command
    reference with the ladder and the `custom:<string>` syntax.
15. A config file containing `[execution] effort` loads without error on a
    binary that does not implement this PRD (unknown-key tolerance verified
    today, §2.5), and a config without it behaves exactly as today.

## 11. Test plan

### Unit

- Ladder module: seven values in order, `rank()` monotonic and total, unknown
  values `None`, and `_EFFORTS is _SUBAGENT_EFFORTS is LADDER` (alias identity,
  not equality) so a future edit cannot drift.
- Existing error text preserved: assert
  `f"effort must be one of {', '.join(_EFFORTS)}"` still ends with `max` and
  still begins with `none`, for all three call sites
  (`agents/definitions.py:358`, `config.py:1278`, `subagents/tool.py:402`).
- `custom` validation table: length 0, 1, 64, 65; charset accept set
  (`a A 0 . _ : -`) and reject set (space, tab, quote, `;`, `,`, `é`, `\x00`);
  assert the raw value is absent from the message when it fails the charset
  check.
- Precedence as a pure function: flag/session/config in all eight
  combinations; empty resolves to "no key".
- `ExecutionSettings.effort` load: absent → `""`; `"HIGH"` → `"high"`;
  `"custom:ultra"` preserved; `"bogus"` rejected with the bounded message;
  serialisation keeps the key out of `redacted()` output if secrets-adjacent
  (effort is not a secret, so it must simply not disturb `redacted()`).
- `LaunchSpec` round trip with and without the new field, including a record
  serialised before the field existed.

### Integration

- Flag → context → session: `_build_ctx` carries `effort`;
  `--effort high` reaches `CLIContext.effort`; the TUI session applies it.
- Top-level request assembly: with an effort resolved,
  `runners/agent_turn.py:3127-3143` produces `request_options.provider["reasoning_effort"]`
  equal to it and every other key unchanged; with no effort, the key is absent.
- Compaction (`agent_turn.py:2538`) and the session hand-off
  (`runners/tui_session.py:5511`) observe the same value.
- `/effort` listing output (active marker, source, ladder order) in both the
  console and overlay branches, mirroring `_cmd_mode`'s two paths
  (`builtins.py:1600-1620`).
- `/effort save` on: a config with no `[execution]` table (appended), a table
  with the key (one line replaced), a table with comments and other keys
  (byte-identical elsewhere), and a config with CRLF or a missing trailing
  newline.
- `/effort <value>` and `--effort` leave the config file's checksum unchanged.

### End-to-end

- Headless/TUI script: start with `--effort high`, assert the first turn's
  request body carries `reasoning_effort: high`; then `/effort low`, assert the
  next turn carries `low`; then `/effort save`, assert the config gained
  `[execution] effort = "low"`; restart without the flag and assert `low`.
- Detached background session: launch with `--effort high`, detach, resume,
  assert `high` still applied; repeat for retry.
- Degradation: no flag, no session value, no config key → no `reasoning_effort`
  key in the request body (byte-identical to today's request).

### Static and repository-level

- A repository check that the ladder literal appears exactly once (aliases
  only) — the triplication cannot silently return.
- A signature check that `[execution]` unknown-key tolerance still holds
  (§2.5's verified behaviour), so criterion 15 keeps being true.
- `ruff`, formatting, type checking, and the docs link check as configured.

### Traceability — FR → acceptance criterion → named test

Proposed test names; they land in the files named in the last column. The
existing suites in §2.7 are the regression fence for FR-10 and must pass
unmodified.

| FR | AC | Named test(s) | File |
|----|----|---------------|------|
| FR-1 | 11 | `test_prd267_ladder_aliases_are_identical` | `tests/unit/test_effort.py` |
| FR-2 | 11 | `test_prd267_rank_is_total_and_monotonic`; `test_prd267_custom_ranks_none` | `tests/unit/test_effort.py` |
| FR-3 | 10 | `test_prd267_custom_length_and_charset_table` | `tests/unit/test_effort.py` |
| FR-4 | 2 | `test_prd267_effort_flag_reaches_cli_context` | `tests/unit/test_cli_parser.py` |
| FR-5 | 3 | `test_prd267_launchspec_roundtrip_preserves_effort`; `test_prd267_detached_resume_keeps_effort` | `tests/unit/test_background_model.py` |
| FR-6 | 4 | `test_prd267_execution_effort_loads_and_normalises` | `tests/unit/test_config.py` |
| FR-7 | 1, 2, 9 | `test_prd267_toplevel_request_carries_reasoning_effort`; `test_prd267_no_effort_means_no_key` | `tests/unit/test_agent_turn.py` |
| FR-8 | 5, 6 | `test_prd267_effort_command_registered_and_reports_source` | `tests/unit/test_builtin_command_edges.py` |
| FR-9 | 7, 8 | `test_prd267_effort_save_writes_one_line`; `test_prd267_effort_without_save_leaves_config_byte_identical` | `tests/unit/test_effort_save.py` |
| FR-10 | 12, 13 | `test_prd267_subagent_effort_resolution_unchanged` (plus §2.7 suites) | `tests/unit/test_subagent_pool.py` |
| FR-11 | 14 | `test_prd267_cli_and_command_reference_mention_effort` | `tests/unit/test_docs_references.py` |

## 12. Recommended implementation shape

Names are recommendations; the contracts in §6 and §7 bind.

### 12.1 New module: `src/agenthicc/effort.py`

A leaf module with no imports from `agents`, `config`, `subagents` or `cli`, so
the three existing call sites can import it without a cycle.

- `LADDER: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")`
- `EFFORTS = LADDER` (the alias the three call sites re-export)
- `rank(value: str) -> int | None`
- `parse_effort(text: str) -> str` — accepts a ladder value or `custom:<string>`,
  returns the canonical stored form (`custom:<string>` preserved verbatim),
  raises `EffortError(message)` with one bounded line.
- `provider_effort(stored: str) -> str` — the string that goes on the wire
  (`custom:ultra` → `ultra`; `high` → `high`; `""` → `""`).
- `CUSTOM_MAX_LEN = 64`, `CUSTOM_CHARSET = re.compile(r"[A-Za-z0-9._:-]{1,64}\Z")`.

### 12.2 Reuse, do not duplicate, the provider transformation

`provider["reasoning_effort"] = effort` already exists in
`subagents/pool.py:737-751`. Extract that transformation into one shared
helper (or import the existing one) and call it from
`runners/agent_turn.py:3136-3141` after the `RequestOptionSettings` resolve, so
top-level and subagent paths cannot diverge. `_worker_effort` (`:705`) and
`_request_options_without_effort` (`:755`) keep their behaviour verbatim (FR-10).

### 12.3 Flag wiring

`_add_global_flags` (`cli/parser.py:47`) gains the flag beside `--mode`
(`:90-96`). `CLIContext` (`cli/context.py:28`) gains `effort: str | None = None`
next to `mode_name` (`:43`); `_build_ctx` (`cli/parser.py:255`) reads
`getattr(ns, "effort", None)` at `:274`'s neighbourhood. `LaunchSpec`
(`background/model.py:370-382`) and `_launch_from_flags`
(`cli/commands/background.py:602-612`) gain the field for FR-5.

### 12.4 Command wiring

A `Command(name="/effort", …)` entry in `BUILTIN_COMMANDS` beside `/skills`
(`builtins.py:1965-1974`), a module-level `_cmd_effort` beside `_cmd_mode`
(`:1591`), a `_effort_action_matches(prefix) -> list[str]` beside
`_reload_action_matches` (`:772-773`), and a `save` branch that calls
`save_config_value("execution", "effort", value)` (`tui/preferences.py:54`).
`_read_only_without_args` (`builtins.py:751-753`) supplies the busy policy so a
bare `/effort` query stays immediate.

### 12.5 Order of work

1. `effort.py` + the three aliases + preserved error text (FR-1, FR-2); unit
   tests only, zero behaviour change.
2. `custom` parsing and `provider_effort` (FR-3).
3. `ExecutionSettings.effort` + loader + template pickup (FR-6; the template is
   reflective at `config_template.py:201-218`, so nothing to edit).
4. Shared provider transformation + top-level wiring (FR-7, §12.2).
5. `--effort` + `CLIContext` + `LaunchSpec` (FR-4, FR-5).
6. `/effort` command, completion, and `save` (FR-8, FR-9).
7. Docs and the end-to-end scripts (FR-11).

## 13. Rollout and compatibility

1. Landing step 1 alone changes no request on the wire; it only re-homes a
   literal. Ship it first so reviewers can confirm the aliasing is exact.
2. Each subsequent step is independently revertable: `[execution] effort` is
   inert until the top-level wiring reads it, and `--effort`/`/effort` are
   additive surfaces with no default behaviour.
3. **Existing configs keep working.** No new required key; absent
   `[execution] effort` means "send nothing", which is today's behaviour.
   Unknown-key tolerance is verified today (§2.5), so a config carrying
   `effort` under an older binary loads unchanged.
4. **Existing `effort:` values keep working.** All six current values remain
   valid everywhere they are valid now, with unchanged meaning and unchanged
   error text; `max` is the only addition and nothing currently emits it.
5. `--set execution.effort=high` becomes meaningful at step 3 — it is
   **inert today** (§2.5, verified). Documentation must not claim otherwise
   before that step ships.
6. Migration note for operators: `[execution] effort` affects top-level turns
   only (non-goal §5); subagent cost is still governed by
   `[subagents] default_effort` and per-type `effort:`.
7. Deprecation: none. Nothing is removed, renamed, or re-defaulted.

## 14. Security and operational considerations

- **Effort is not a secret, and must not carry one.** `custom:<string>` is
  interpolated into a request body; the charset and length bound exist as much
  to prevent header/JSON smuggling as to produce a readable error.
- **Bounded echo.** A rejected `custom` value may be echoed only when it passes
  the charset check, so a control sequence cannot be painted into the terminal
  (the same concern `/model` solves by printing `markup=False`).
- **No config write by accident.** Only `/effort save` writes; CI and scripted
  runs that pass `--effort` must leave the user's `agenthicc.toml` untouched
  (acceptance criterion 8, checksum-verified).
- **Config-write safety.** `save_config_value` replaces exactly one line and
  appends a missing table (`tui/preferences.py:54-90`); the effort path must
  reuse it rather than editing TOML itself, so comments and ordering survive.
- **Cost visibility.** Effort is a cost lever. `/effort` must always show the
  active value *and its source*, so an operator who forgot a `--effort` in a
  shell alias is not surprised by spend; the `(from --effort)` marker is a
  safety surface, not decoration.
- **No privilege change.** Effort does not affect approvals, modes, workspace
  policy, or which tools are permitted.
- **Log discipline.** The resolved effort may be logged; a `custom` payload is
  logged only in its validated form, and never alongside request headers.

## 15. Evidence and limitations

**Evidence.** Every citation in §2 was read from the source tree at `main`
(`9043d48`) in this session: `cli/parser.py:47`, `:63-71`, `:80-103`,
`:135-152`, `:163-172`, `:197`, `:203-207`, `:222`, `:248`, `:255`, `:274`;
`cli/context.py:28`, `:37`, `:43`, `:45`; `__main__.py:28-32`;
`background/model.py:370-382`; `cli/commands/background.py:602-612`;
`agents/definitions.py:92`, `:138-139`, `:356-358`, `:549-550`;
`config.py:674`, `:698-700`, `:767`, `:809-812`, `:1045`, `:1111`, `:1242`,
`:1271-1280`, `:1381`, `:2109-2110`, `:2595`, `:2964`; `subagents/tool.py:89`,
`:399-402`, `:1283`; `subagents/pool.py:705`, `:737-751`, `:755`;
`runners/agent_turn.py:2538`, `:3127-3143`; `runners/tui_session.py:4276`,
`:5511`; `commands/builtins.py:751-753`, `:772-780`, `:1591-1608`, `:1698`,
`:1956-1974`, `:2077`; `commands/command.py:141`, `:209`, `:216-236`;
`config_template.py:201-218`, `:262`; `tui/preferences.py:32-43`, `:54-90`;
`docs/reference/cli.md:19-26`; and the test files listed in §2.7.

Two claim checks were run as executions rather than read from prose: (a) a
config containing `[execution] effort = "high"` loads without error and
`ExecutionSettings` has no `effort` attribute or field —
`hasattr(c.execution, "effort")` is `False` and no dataclass field contains
`eff`; (b) `load_config(..., cli_overrides=["execution.effort=max"])` is
likewise accepted and silently dropped. This corrects an earlier working
assumption that `--set execution.effort=…` already worked; it does not, and
this PRD states that explicitly in §2.5, §3 (item 6) and §13 (item 5).

**Limitations.**

1. **Provider semantics are unverified.** The ladder's seven names are
   agenthicc's vocabulary, not a provider contract. Whether `max` or `xhigh` is
   honoured depends on the endpoint; an unsupported value is the provider's
   refusal, and only the subagent path has the documented one-shot retry
   (`pool.py:755`). Top-level behaviour on a provider 400 is whatever the
   transport does today — this PRD does not add a retry.
2. **`custom` has no round-trip guarantee across providers.** Verbatim
   forwarding means an operator can send a value no provider understands; the
   validation is structural, not semantic.
3. **The precedence decision is a judgement call** (D-3). A reviewer who
   prefers "session beats flag" would change §6.6 and criteria 9; nothing else
   depends on the choice.
4. **Subagent inheritance is deliberately excluded** (non-goal §5, D-4). If
   operators expect `/effort` to re-price workers, that expectation is
   documented as out of scope rather than silently half-implemented.
5. **Detached-session coverage depends on FR-5 being implemented**, not just
   documented; without it the flag is lost on resume, which no test in the
   current suite would catch.
6. **Line numbers are point-in-time** at `9043d48`; symbol names are the
   durable reference.

## 16. Cross-review record

Both PRDs in this pair were re-checked against `9043d48` before hand-off. What
was verified, and how:

- **Every `path:line` citation resolved.** Each cited file exists and each cited
  line range is inside the file; bare basenames resolve unambiguously to the
  module named in the same sentence.
- **Every named symbol exists at the cited location**, confirmed by grepping the
  symbol and comparing the reported line with the citation: `_add_global_flags`
  (`cli/parser.py:47`) and its three call sites, `--priority`, `--headless`,
  `--mode`, `--agent`, `--set`, `--set-secret`,
  `--dangerously-skip-permissions`, `CLIContext` fields, `_build_ctx`,
  `LaunchSpec` and `_launch_from_flags`, `_EFFORTS` (both),
  `_SUBAGENT_EFFORTS`, the three membership checks, `effort` on the definition
  dataclass, `ExecutionSettings`, `RequestOptionSettings.{resolve,redacted}`,
  `_worker_effort`, `_request_options_with_effort`,
  `_request_options_without_effort`, `BUILTIN_COMMANDS` and its registration,
  `_cmd_mode`, `_reload_action_matches`, `_workflow_action_matches`,
  `_read_only_without_args`, `save_model`, `save_config_value`, and the
  `[execution]` template renderer.
- **The absence claims hold.** `effort` appears in none of `cli/parser.py`,
  `cli/context.py`, `background/model.py`; `ExecutionSettings` has no effort
  field; the top-level request assembly sets no `reasoning_effort`. Re-grepped
  at review time, matching §2.2 and §2.5.
- **The three tuples really hold six values** (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`) and are identical literals, so the ladder must *add* `max`
  rather than rename anything — as FR-1 and the AC-11 assertion state.
- **No invented CLI flag, config key or command.** `--effort` is proposed, not
  cited as existing; every cited flag exists in `cli/parser.py`. `[execution]
  effort` is honestly described as tolerated-but-inert today (§2.5), so no
  current behaviour is over-claimed. `/effort` is proposed and its integration
  points (the `Configuration` group, `Command` fields, `save_config_value`) are
  real.
- **FR coverage.** All eleven FRs map to at least one acceptance criterion and
  at least one named proposed test (§11 Traceability); the existing tests
  named in §2.7 are the unmodified regression fence for FR-10.
- **Corrections made during this review** (line drift, not substance): the
  `client_options` precedent is `config.py:429-434` and says "contains
  *unsupported* client option(s)", not "unknown"; the template's
  `skip=frozenset(...)` starts at `config_template.py:205`, not `:207`;
  `docs/reference/cli.md:19-26` is the flag-table range (`--config` is `:26`);
  and `/skills` is `builtins.py:1966-1974`, not `:1965-1974`.
- **Companion document.** This PRD and PRD-266 were checked for shared
  vocabulary: both cite the `/model` registration as `builtins.py:1956-1964`,
  agree on the `Configuration` command group, on `[execution]` semantics and on
  `save_config_value` as the only config writer; no requirement in one
  contradicts the other. Relative links to PRD-266 and the PRD index resolve.

## 17. Implementation record

Implemented on `feat/prd-267-effort`, in five commits that follow §12.5. Where the code differs
from this document, or where the document was wrong about the tree, it is recorded here.

### What shipped

| FR | What shipped | Where |
|---|---|---|
| FR-1, FR-2 | `LADDER` (seven values), `EFFORTS = LADDER`, `rank()`; `agents/definitions.py` and `subagents/tool.py` import the alias, so `_EFFORTS is LADDER`; the old literals are gone | `effort.py` |
| FR-3 | `parse_effort` (ladder value, `custom:<string>` or `custom <string>`) and `provider_effort` (`custom:ultra` → `ultra`); one bounded line per rejection, never echoing a value that fails the charset check | `effort.py` |
| FR-4 | `--effort` in `_add_global_flags` with an argparse `type=` that validates at parse time (exit 2); `CLIContext.effort`; applied once in `_build_session_context` for the TUI, headless runs, attach/resume, the hosted-terminal wire and live handoff, and the agents hub's dispatch defaults | `cli/parser.py`, `cli/context.py`, `runners/tui_session.py`, `runners/headless.py`, `runners/hosted_session.py`, `runners/hosted_view.py` |
| FR-5 | `LaunchSpec.effort`, `BackgroundRequest.effort`, `WorkerRequest.effort`; `_launch_from_flags`, `--goal --detach`, `run --background`, the hub and `/background` populate it; resume, retry and a new input turn rebuild from the recorded launch; records without the field load as empty | `background/model.py`, `background/supervisor.py`, `background/worker.py`, `runs/`, `cli/commands/background.py` |
| FR-6 | `ExecutionSettings.effort`, read by the `[execution]` loader and validated in `__post_init__`; `--set execution.effort=...` now takes effect | `config.py` |
| FR-7 | `config.request_options_with_effort` (the subagent pool's transformation, moved) and `ExecutionSettings.turn_request_options()`, used by the turn assembly and all three compaction paths | `config.py`, `runners/agent_turn.py`, `background/worker.py`, `runners/tui_session.py` |
| FR-8, FR-9 | `/effort`, `_effort_matches`, `TUISession.set_effort`, `/effort save` and `--save` through `save_config_value` | `commands/builtins.py`, `commands/command.py`, `runners/tui_session.py` |
| FR-10 | `_worker_effort`, `_request_options_without_effort`, the per-type `effort:` field, `[subagents] default_effort` and the tool argument keep their precedence; `ExecutionSettings.subagent_provider_options()` hands the pool the raw options so the session's effort is never inherited | `subagents/`, `agents/`, `config.py` |
| FR-11 | `docs/reference/cli.md` (flag row, a "Reasoning effort" section, the slash-command paragraph), `docs/usage/06-commands.md`, `docs/guides/configuration.md`, `docs/guides/subagents.md`, `llms-full.txt`, `CHANGELOG.md` | docs |

Tests: `tests/unit/test_effort.py` (ladder, `custom` table, precedence, import budget),
`test_effort_requests.py` (loader, request shape, subagent boundary, mutation-checked against the
turn wiring), `test_effort_launch.py` (flag, `LaunchSpec`, resume/retry, worker request, a real
`_build_session_context`), `test_effort_command.py` (registration, completion, report, change,
`save` against real files), `tests/integration/test_effort_session.py` (flag → session → `/effort` →
provider request → `save` → restart), and one case each in `test_background_edges.py` and
`test_docs_references.py`. The proposed names in §11 are used where they fit and the file layout is
different: the PRD named existing files that do not exist (`test_agent_turn.py`,
`test_cli_parser.py`, `test_background_model.py`).

### Deviations and corrections

1. **`config.py` imports the ladder lazily and has no `_SUBAGENT_EFFORTS` alias.** `cli.help.modules`
   (115) and `cli.agents_json.modules` (170) are two-way ratcheted at zero tolerance
   (`docs/reference/performance-budgets.json`), and `agenthicc agents --json` loads `config` but not
   `agents.definitions` or `subagents.tool`. A module-level `from agenthicc.effort import ...` in
   `config.py` adds one module to that path and fails the gate; the budgets are baseline-owned and
   not ours to raise. `SubagentSettings` and `ExecutionSettings` import `effort` only when a value
   is configured, the parser's `type=` imports it only when `--effort` is given, and the help text is
   a static string. §11's `_EFFORTS is _SUBAGENT_EFFORTS is LADDER` therefore covers the two modules
   that alias it; `test_prd267_importing_config_does_not_import_the_effort_module` pins the budget
   reason, and `test_prd267_ladder_literal_appears_exactly_once_in_source` pins the single literal.
2. **AC 13 and FR-1 contradict each other for one assertion.** `test_subagent_pool.py` asserts the
   subagent tool's `effort` schema enum is exactly the six old values; FR-1 and §6.1 say it gains
   `max`. FR-1 was followed and that one list now ends in `"max"`. Every other §2.7 test passes
   unmodified. Two tests outside §2.7 pin the exact keyword arguments forwarded to
   `_run_tui_session` (`test_background_edges.py`, `test_sessions_list_hub.py`); they now set
   `effort="high"` and expect it forwarded.
3. **§11's end-to-end sketch contradicts §6.6.** It has `--effort high` followed by `/effort low`
   making the next turn carry `low`. §6.6 and AC 9 say the flag wins until restart, and that is what
   is implemented: `/effort low` records the session value, says so, and the turn still sends the
   flag's value. The integration test pins §6.6.
4. **Where the effective value lives.** `cfg.execution.effort` always holds the resolved value, so the
   turn runner, workflows, compaction and the background worker all agree without each knowing the
   precedence. `SessionContext.effort` (an `EffortState`) keeps `--effort`, the session value and the
   configured value apart so `/effort` can report the source. The session builds its own copy of the
   configuration (`dataclasses.replace`), because the CLI's validated snapshot is shared with a later
   session after an agents-hub hand-over and must not inherit this session's value.
5. **More request-option consumers than §2.5 lists.** The session "hand-off" at
   `tui_session.py:5511` is the manual `/compact`, and the background worker is a third compaction
   path. The turn runner's subagent pool also receives `request_options`. The three compaction
   paths use the turn options, so a session's effort applies to its compactions; the pool does not,
   through `subagent_provider_options()`, which also makes D-4 testable.
6. **FR-6's "same `strip().casefold()` treatment" would break D-2.** Casefolding the whole value
   would change a custom string's case. The loader strips, and `parse_effort` casefolds only ladder
   values and the `custom` prefix. For the same reason `parse_effort` trims plain spaces around the
   text and nothing else: a tab, newline or other control character inside a custom string is
   refused rather than dropped.
7. **Recorded-launch semantics.** An explicit `--effort` on `agents resume` or `agents retry`
   replaces the whole recorded launch, the rule `--config` and `--set` already follow, rather than
   only the effort. `/background`, the hosted terminal's live handoff and the hub's dispatch carry the
   process's `--effort`, never a value set with `/effort`, because a worker cannot tell a typed flag
   from a session preference and would then report `(from --effort)` for something nobody typed. The
   hosted terminal also carries the flag over its controller wire. Sessions started by schedules and
   worktrees have no flag to carry.
8. **No overlay branch for a bare `/effort`.** The command prints the report (the console branch of
   `_cmd_mode`). A picker could change the effort while the bare command runs immediately during a
   turn, against "applies from the next turn". Changes (`/effort LEVEL`, `save`) are queued while a
   turn is busy.
9. **`save_config_value` rewrites line endings.** It joins lines with `\n`, so a CRLF file comes back
   with LF endings and a missing trailing newline is added. Every line's text, comment and order is
   preserved and exactly one line changes. §11 asks for CRLF handling; the shared writer was kept, as
   §14 requires, and `test_prd267_save_on_a_crlf_file...` records the behaviour.
10. **Compaction now sends the session's effort.** §7 FR-7 asks for a "consistent value" in
    compaction; the implementation sends the same `reasoning_effort` as the turn. An operator who
    wants cheap compactions at a high effort has no separate knob; that would be a new setting.

### Limitations that remain

- Top-level behaviour on a provider that rejects a value is unchanged: only the subagent path retries
  without it (§15, limitation 1).
- A saved `custom:<string>` is verbatim, so a value no provider understands can be saved.
- `/background` does not carry a value set with `/effort` (deviation 7).
