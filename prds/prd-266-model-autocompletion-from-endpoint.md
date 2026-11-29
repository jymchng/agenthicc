---
title: "PRD-266: Endpoint-Derived Model Autocompletion for /model"
status: Implemented
version: 0.1.0
created: 2026-11-28
scope: "/model argument completion, lazy provider model discovery, session and disk caching of model lists, bare model-id resolution, and degradation to the static model catalogue"
related_prds:
  - PRD-162 # Provider connection profiles and OpenAI-compatible endpoints
  - PRD-251 # Provider-profile-aware workflow resume
  - PRD-267 # Effort CLI flag and slash command (companion change in the same session surface)
tags:
  - tui
  - model-switching
  - completion
  - providers
  - caching
  - secrets
---

# PRD-266 — Endpoint-Derived Model Autocompletion for `/model`

**Related documents:** [PRD-267 — `--effort` flag and `/effort`
command](prd-267-effort-cli-flag-and-slash-command.md) (companion change in the
same session surface) · [PRD index](README.md) ·
[PRD-162 — provider connection profiles](prd-162-provider-connection-profiles-and-modal-endpoints.md)
· [PRD-251 — provider-profile-aware workflow
resume](prd-251-provider-profile-aware-workflow-resume.md)

## 1. Summary

`/model` today offers a fixed catalogue: each supported provider's one
hard-coded default model, the model the session is currently on, and one row
per saved `[providers.*]` profile. An operator who wants to switch to any other
model served by their own endpoint — an Ollama daemon with forty pulled
models, an internal gateway, an OpenAI-compatible proxy — must remember the
model id from elsewhere and type `/model PROFILE model-id` blind. No
completion exists for the argument, and a mistyped id is only discovered when
the next turn fails.

This PRD adds a lazily-fetched, cached model list per configured provider
profile. When the operator types the model argument, the composer completes
against model ids the endpoint actually serves, and `Tab`/`Enter` place the
chosen text without switching anything. `/model` submits as before, so the
switch still happens on submit and still applies from the next turn. The static
catalogue remains the floor: every network, auth, protocol, or parse failure
degrades to exactly today's behaviour with one bounded note, never an error
dialog and never a delay that blocks the composer. Credentials are used only to
authenticate the discovery request and are never logged, rendered, or echoed in
diagnostics.

## 2. Evidence-backed current state

### 2.1 The command, its arguments, and its handler

- `/model` is registered at `src/agenthicc/commands/builtins.py:1956-1964`:
  `name="/model"`, `group="Configuration"`, `aliases=("/models",)`,
  `description="Choose the provider and model; applies from the next turn"`,
  `argument_hint="[provider] [model]"`,
  `busy_policy=BusyPolicy.IMMEDIATE_READ_ONLY`,
  `busy_policy_resolver=_read_only_without_args`, `handler=_cmd_model`.
- `_cmd_model` is at `src/agenthicc/commands/builtins.py:841`, with docstring
  ``/model`` opens the picker; ``/model PROVIDER [MODEL] [--save]`` switches (TUX-05).``
  - `:845-846` parse the argument string with `ctx.args.split()` and extract
    `--save`.
  - `:849-874` is the no-argument branch: `model_choices(ctx.config)`, then
    either a plain console listing (`:850-856`) or a `ChoicePickerOverlay`
    titled `"Model"` with `subtitle="applies from the next turn, no restart"`
    at `:865` (`:858-873`).
  - `:876-889` resolves `parts[0]` as a provider or a profile:
    `provider = parts[0].lower()`; if it is not in `SUPPORTED_PROVIDERS` it is
    looked up in `ctx.config.providers` and replaced by that profile's
    provider; otherwise the error
    `f"Unknown provider or profile {parts[0]!r}."` is raised (`:886`) with
    `body=f"Choose one of: {choices_text}."`.
  - `:890-895` calls `model_choice(ctx.config, provider, "": model, profile=profile)`.
  - `:896-898` warns when the credentials do not resolve
    (`f"{choice.missing_env} is not set; set it to use {choice.label}."`).
  - `:901-906` refuses outside the TUI
    (`"/model needs the interactive TUI."`).
  - `:907-910` calls `ctx.switch_model(choice)` and, when `--save` was given,
    appends `ctx.save_model(choice)`.
- `_model_rows` at `src/agenthicc/commands/builtins.py:815-837` builds the
  picker rows: grouped by provider, with `label=choice.profile or short_model(choice.model)`,
  a `"{n}k context"` detail, an `ok`/`fail` glyph, `(current)` marking, and a
  `disabled` string naming the missing variable.

### 2.2 Where the choices come from — a closed, static catalogue

`src/agenthicc/runners/model_switch.py`:

- Module docstring (`:1-13`) states the contract plainly: "Each choice says
  whether its credentials resolve and, when they do not, which environment
  variable to set. … **Nothing here contacts a provider**, and no choice carries
  a credential value — only the *name* of a missing variable."
- `class ModelChoice` at `:32-51` — frozen dataclass with `provider`, `model`,
  `profile: str = ""`, `context_window: int = 0`, `missing_env: str = ""`,
  `current: bool = False`, plus properties `available` (`not self.missing_env`)
  and `label` (`f"{self.provider}/{self.model}"`).
- `model_choice(...)` at `:71-98` — resolves `model or PROVIDER_DEFAULT_MODELS.get(provider, "")`,
  computes `current` by comparing `execution.profile`, `execution.provider` and
  `execution.effective_model()`, and calls
  `credential_variable(cfg, provider, profile, env)`.
- `model_choices(cfg, environ=None)` at `:100-118` — iterates
  `SUPPORTED_PROVIDERS`, seeding each with the single
  `PROVIDER_DEFAULT_MODELS.get(provider, "")` (inserting the current model when
  the session is on that provider with no profile), then appends one row per
  `sorted(cfg.providers.items())` using `profile.model or PROVIDER_DEFAULT_MODELS[...]`.
  Its own docstring says "Every choice ``/model`` offers: providers first, then
  saved profiles."
- `PROVIDER_DEFAULT_MODELS` at `src/agenthicc/config.py:260-265` holds exactly
  four entries: `anthropic → claude-opus-4-8`, `openai → gpt-4o`,
  `ollama → llama3.2`, `litellm → anthropic/claude-opus-4-8`.
- `execution_for(cfg, choice)` at `src/agenthicc/runners/model_switch.py:121-140+`
  derives the `ExecutionSettings` a choice runs with; a profile is resolved
  "exactly as at start-up (`AgenthiccConfig.resolve_provider_profile`)" and
  raises `ValueError` when it cannot be.

Consequence: for a profile pointing at a local Ollama or an internal gateway,
`model_choices` produces **one** row for that profile — whatever `model =` the
profile names, or the provider default. Every other model the endpoint serves
is invisible to the picker.

### 2.3 How a profile resolves `base_url` and its key

- `class ProviderProfile` at `src/agenthicc/config.py:783-806` carries
  `name`, `provider`, `model`, `base_url`, `api_key: str | SecretReference | None`,
  `api_key_env`, `default_headers`, `default_query`, `client_options`,
  `request_options`, `timeout_s`, `max_retries`, `temperature`, `top_p`,
  `max_completion_tokens`, `protocol`, `capabilities`, `session_header`.
  `from_mapping` at `:807-830+` rejects unknown keys
  (`f"providers.{name} contains unknown option(s): …"`), restricts `provider`
  to `SUPPORTED_PROVIDERS`, and validates `base_url` through
  `_validate_base_url(... path=f"providers.{name}.base_url")` at `:929-931`.
- `AgenthiccConfig.resolve_provider_profile(...)` at `src/agenthicc/config.py:1952-2014`
  is the single resolution path: it reads `profile_name = self.execution.profile.strip()`,
  validates `execution.base_url` (`:1976`), resolves `SecretReference`s against
  the environment, and for a profile prefers the profile's own values —
  `base_url=profile.base_url or _validate_base_url(self.execution.base_url, ...)`
  at `:2013-2014`. `:2073` writes the result back onto
  `self.execution.base_url`. Its docstring records the deliberate design:
  "Resolution is intentionally explicit and late. A profile name and all
  non-secret … can safely remain in a workflow/session object; the environment
  is consulted again when a session is resumed."
- `SUPPORTED_PROVIDERS = ("anthropic", "openai", "ollama", "litellm")` at
  `src/agenthicc/config.py:109`; `USER_CONFIG_CANDIDATES` at `:99`;
  `_validate_base_url` (http/https scheme plus hostname) at `:607-616`.
- Endpoint env fallbacks are declared at `:280` (`OPENAI_BASE_URL →
  ("execution", "base_url")`) and `:285` (`OLLAMA_HOST → ("execution", "base_url")`).
- Credential resolution without exposure:
  `credential_variable(config, provider, profile_name, env)` at
  `src/agenthicc/runners/preflight.py:124-150+`. Its docstring states the order
  — the profile's own `api_key` (literal or `SecretReference`) or `api_key_env`,
  then the `[execution]` ones, then `PROVIDER_API_KEY_ENVVAR` (and
  `ANTHROPIC_AUTH_TOKEN` for anthropic) — and that it returns **the variable
  name**, never a value. It ends with the sentence this PRD must preserve:
  "The ``/model`` picker (``runners.model_switch``) asks the same question of
  each choice, so a provider is offered as available exactly when a turn on it
  would pass this check."

### 2.4 The composer's completion machinery (already general)

- `src/agenthicc/tui/trigger.py` defines the trigger protocol:
  `class MatchItem` at `:41`, `class TriggerContext` at `:61`,
  `class TriggerHandler(Protocol)` at `:71` whose surface is
  `get_matches(fragment, ctx)` (`:83`), `on_select(item, fragment, buf)` (`:84`),
  `on_enter(item, fragment, buf)` (`:85`), `can_activate(buf)` (`:86`) and
  `get_hint(item)` (`:87`); `class TriggerManager` at `:130`.
- `class SlashCommandTrigger` at `src/agenthicc/tui/triggers/slash_command.py:49`:
  - `get_matches(...)` at `:72` builds the command rows.
  - `_get_argument_matches(fragment)` at `:140-210` is the argument-completion
    path that this PRD extends. It splits the fragment on the first space
    (`:152`), resolves the command (`:156`), and calls
    `command.completions_factory(prefix)` at `:162-165`, swallowing every
    exception with the comment "A plugin completion provider must never break
    the input loop" (`:166-168`); it de-duplicates and sorts at `:178-183`
    (a malformed result also degrades to `[]`), and builds
    `MatchItem(value=f"{command.name} {completion}", …)` at `:185-208`.
  - `has_argument_completions(item)` at `:211-219` and
    `argument_need(name)` at `:225-232` decide whether selecting a command
    continues into argument entry.
  - `on_select(...)` at `:238-247` places text only:
    `TriggerResult(buffer=buf + list(item.value))` — it never submits.
  - `on_enter(...)` at `:248-271` submits only when the typed text already
    names a satisfiable command, otherwise it places text and may `keep_open`.
  - `_requires_argument(argument_hint)` at `:301-308` — explicitly documents
    that `"[provider] [model]"` does **not** require an argument.
- The dropdown is `class TriggerPickerOverlay` at
  `src/agenthicc/tui/workspace/overlays/trigger_picker.py:43`, opened by
  `UnifiedInputSession._open_picker` at `src/agenthicc/tui/input/unified_session.py:545-568`,
  refreshed through `_sync_picker` at `:578-589`, and keyed through
  `_picker_key` at `:591-600+` → `TriggerPickerOverlay.choose` at `:132-159`.
  In `choose`, `"picker.complete"` routes to `on_select` and closes
  (`:148-150`), while `"picker.choose"` routes to `on_enter` and may
  `PickerOutcome.SUBMIT` (`:151-157`). Its module docstring (`:1-6`) already
  promises "↑/↓, Ctrl+P/N, PageUp/PageDown, Tab, Enter, Esc".
- Empty-prompt `Tab` suggestion acceptance is a separate capability:
  `class SuggestionCapability` at `src/agenthicc/tui/input/capabilities.py:597-614`
  ("Tab on an empty prompt that suggests a command puts that command in it …
  The text is not sent"), gated on `session.suggested_command()` at
  `src/agenthicc/tui/input/unified_session.py:383-394`.
- `Command` carries the hook: `completions_factory: CompletionsFactory | None = None`
  at `src/agenthicc/commands/command.py:231` (`CompletionsFactory` at `:209`);
  `/skills` uses it at `src/agenthicc/commands/builtins.py:1973`
  (`completions_factory=_reload_action_matches`), as do `/authored` (`:1831`),
  `/mcp` (`:1848`/`:1858`), `/workflow` (`:1868`), `/workflows` (`:2057`).
  **`/model` at `:1956-1964` sets no `completions_factory`**, which is why
  typing `/model ` offers nothing.

### 2.5 Nothing contacts a model endpoint today

A repository search for a models endpoint returns no client call: the string
`"/models"` occurs exactly once in `src/agenthicc`, as the alias of the
`/model` command (`src/agenthicc/commands/builtins.py:1959`); `allowed_models`
occurrences (`config.py:1227`, `:2132`, `:2159`, `:2840-2841`, `:2905-2911`,
`subagents/pool.py:1464`, `subagents/tool.py:610`, `:618`) are the subagent
*allow-list*, not discovery. No `GET {base_url}/models` request exists, and the
`model_switch` docstring quoted at §2.2 states the current design intent
explicitly.

### 2.6 Infrastructure that already exists for the new request

- Outbound HTTP must go through `agenthicc_http_client()`, documented at
  `src/agenthicc/tools/http.py:1-60` ("Shared HTTP client factory for all
  agenthicc tool HTTP calls (PRD-108) … ensures a consistent read timeout
  sourced from `[tools] http_timeout_s` … a bounded connect timeout (always
  10 s)"), plus `is_network_error()`, `HttpDestinationPolicy`, `HttpPolicyError`
  and `configure_network_policy`. `httpx>=0.27` is a direct dependency
  (`pyproject.toml:20`).
- Precedent for a bounded REST call with explicit timeout/error handling:
  `src/agenthicc/auth.py:323-350` (`_exchange_code`) uses
  `agenthicc_http_client(timeout=15.0)`, `raise_for_status()`, and maps
  `httpx.TimeoutException`/`httpx.HTTPError` onto a typed error.
- Precedent for a session-memory TTL cache: `AdCache` at `src/agenthicc/ads.py:35-67`
  with `AD_CACHE_TTL = 3600` (`:18`) and `is_expired` at `:39-41`; `AdRotator`
  at `:70` defaults its `cache_path` to `Path(".agenthicc/ads_cache.json")` at
  `:81`, loads through `AdCache.load` at `:85`, and saves at `:147`. The same file shows the required degradation shape: `load()` returns
  an empty cache on *any* exception (`:59-67`).
- Precedent for a short-lived in-memory reuse guard:
  `SCAN_TTL_S = 2.0` at `src/agenthicc/tui/triggers/at_mention.py:51`, used at
  `:321` (`if cached is not None and now - cached.taken < SCAN_TTL_S`).
- Precedent for per-entry TTL session cache: `SessionMemoryLayer` in
  `src/agenthicc/memory/layers.py:71`, described in the module docstring
  (`:5-6`) as "an in-process LRU cache with per-entry TTL".
- Precedent for a user-scoped state path: `~/.agenthicc/` is documented as the
  home of operator records (`src/agenthicc/plugins/trust.py:13`,
  `~/.agenthicc/trust.json`; `src/agenthicc/tui/preferences.py:32-43`
  `user_config_path()` falls back to `~/.agenthicc/agenthicc.toml`).
- Precedent for a UI-detail toggle that must not change behaviour: none needed
  — the note in FR-9 is the only visible surface.

### 2.7 Tests that pin today's behaviour

- `tests/unit/test_model_switch_tux05.py` (choice construction, availability,
  `execution_for`).
- `tests/unit/test_slash_trigger.py`, `tests/unit/test_skill_trigger.py`,
  `tests/unit/test_trigger_system.py`, `tests/unit/test_trigger_picker_prd77.py`,
  `tests/unit/test_suggestions.py` (the trigger/completion surface).
- `tests/unit/test_builtin_command_edges.py`, `tests/unit/test_builtin_modes.py`
  (handler-level behaviour of built-ins).

Any change here must keep those suites meaningful, not merely green.

## 3. Problem

1. **The catalogue is four constants.** `model_choices` can only offer
   `PROVIDER_DEFAULT_MODELS` plus one model per profile
   (`runners/model_switch.py:100-118`, `config.py:260-265`). An endpoint that
   serves dozens of models is represented by exactly one row.
2. **The argument is typed blind.** `/model` has no `completions_factory`
   (`builtins.py:1956-1964`), so the composer cannot complete `parts[1]`
   (`_cmd_model`, `builtins.py:890-895`). Operators re-derive ids from another
   tool and retype them.
3. **Errors surface late and expensively.** A mistyped model id is accepted by
   `_cmd_model` (only the *provider/profile* is validated at `:876-889`); the
   failure appears on the next turn, after a provider round trip, possibly
   mid-workflow.
4. **None of the existing safety is at risk, so this is additive.** Nothing
   contacts a provider today (§2.5); the picker's availability logic is
   already credential-aware via `credential_variable`
   (`runners/preflight.py:124-150`), and the composer's completion path already
   swallows provider exceptions (`triggers/slash_command.py:166-170`). The
   mechanism to extend exists; the data source does not.

## 4. Goals

1. Offer, as completion candidates, the model ids a configured endpoint
   actually serves — discovered lazily, per profile, with that profile's own
   credentials.
2. Make discovery cost bounded and predictable: one in-session memory cache and
   one 24-hour on-disk cache, with a documented refresh path.
3. Keep switching semantics exactly as they are: `/model` still applies from
   the next turn on submit; completion only edits text.
4. Allow `/model <model-id>` without naming a provider when the id is
   unambiguous across configured profiles, and prompt when it is not.
5. Degrade to the current static catalogue on every failure mode, with one
   bounded note and no error dialog.
6. Never log, render, or persist a credential value as part of discovery.

## 5. Non-goals

- Changing when a model switch takes effect. It continues to apply from the
  next turn (`builtins.py:1957`, picker subtitle at `:864`).
- Discovering models for a provider that has **no** configured profile
  (`base_url` empty) beyond what the static catalogue already shows.
- Probing model capability, pricing, or context window from the endpoint.
  `context_window` continues to come from `_context_window` /
  `[execution] context_windows` (`runners/model_switch.py:59-68`).
- Validating that a model id is *usable* (a real chat completion). This PRD
  removes the typing error, not the possibility of an endpoint-side refusal.
- Persisting a discovered list into `agenthicc.toml`, or writing any config.
- Auto-selecting or pre-warming a model, or fetching during start-up.
- Changing `/model --save` semantics (`builtins.py:907-910`).
- Effort/reasoning controls; see PRD-267.

## 6. Product contract

### 6.1 Discovery is lazy, per profile, and credential-scoped

Discovery happens only when a completion candidate list is actually needed for
a profile — i.e. while the operator is typing the model argument of `/model`
(FR-3), or on an explicit `/model refresh`. Never during start-up, never for
profiles the operator is not completing against.

For profile `P`, the request targets `P`'s resolved `base_url` (the same value
`resolve_provider_profile` computes at `config.py:2013-2014`) and is
authenticated with `P`'s own credential resolution — profile `api_key` /
`api_key_env`, then `[execution]`, then the provider variable — as
`credential_variable` already computes it (`runners/preflight.py:124-150`).
One profile's key is never used against another profile's endpoint.

The request is a bounded, destination-policy-checked HTTP call through
`agenthicc_http_client()` (`tools/http.py`), producing a list of model id
strings. Nothing else from the response body is retained.

### 6.2 Two caches: session memory, then 24 hours on disk

1. **Session memory** — the first successful discovery for a profile is kept
   for the life of the process and reused by every subsequent completion. It is
   invalidated by an explicit refresh (FR-5) and by a profile whose endpoint or
   credentials change within the session.
2. **Disk** — a successful discovery is written to a user-scoped cache file
   with a recorded fetch timestamp; an entry younger than 24 hours is served
   without a network call. An entry at or beyond 24 hours is refreshed on the
   next *lazy* need, not eagerly.
3. **Failure never deletes a usable cache.** A failed refresh keeps the last
   good list for the remainder of its 24 hours and reports the failure once.
4. The disk cache holds endpoint identity (profile name, provider, base_url
   host), the model id strings, and the timestamp — no headers, no keys, no
   response bodies.

### 6.3 Completion edits text; the switch still happens on submit

Typing `/model ` opens the argument completion. `Tab` (and `Enter` on a
highlighted suggestion) places the completion in the composer and changes
nothing else: `on_select` returns `TriggerResult(buffer=...)` without
`submit` (`triggers/slash_command.py:238-247`), and the existing
`picker.complete`/`picker.choose` split (`trigger_picker.py:148-157`) is
preserved. The model changes only when the composed line is submitted and
`_cmd_model` reaches `ctx.switch_model(choice)` (`builtins.py:907`).

An accepted completion therefore reads like `/model PROFILE model-id`, which
`_cmd_model` already understands at `:876-895`.

### 6.4 Bare `/model <model-id>` resolves or asks

`/model some-model-id` — one argument that is neither a supported provider nor
a saved profile — is interpreted as a model id:

- **Exactly one** configured profile serves that id → switch to that profile
  and model.
- **More than one** serves it → open a picker listing only those candidates,
  titled by the ambiguity, with each row naming its profile and endpoint so the
  operator can distinguish them. Nothing switches until a row is chosen.
- **None** → the existing error, unchanged
  (`f"Unknown provider or profile {parts[0]!r}."`, `builtins.py:886`), whose
  body already lists the valid values.
- `/model PROVIDER [MODEL]` and `/model PROFILE [MODEL]` keep today's meaning
  exactly: a first token matching `SUPPORTED_PROVIDERS`
  (`config.py:109`) or `ctx.config.providers` is a provider/profile, never a
  model id.

Resolution order in one sentence: **provider/profile namespace first, model id
only in its absence.**

### 6.5 Degradation is the default, not an exception path

Every one of these ends in the static `model_choices` catalogue plus a single
bounded note: no profile configured; no `base_url`; credential unresolved; DNS
or connection error; TLS error; timeout; HTTP 4xx/5xx; a body that is not JSON;
JSON without a list; a list with no usable string ids; an id list exceeding the
bound; a cache file that cannot be read or parsed. The note names the profile
and the failure class in one line and is shown at most once per profile per
session. There is no retry loop, no blocking spinner, and no error modal.

### 6.6 Reviewing and refreshing

`/model refresh [profile|all]` discards the requested profile's cached list and
forces the fetch immediately — exactly one request for the named profile, one
per configured profile with `all`, and the active profile when no name is given.
It is the only path that forces a network call on a warm cache (FR-5, AC-8);
TTL expiry stays lazy (§6.2). Refresh is cheap to add because `_cmd_model`
already parses tokens out of `ctx.args` before dispatch (`builtins.py:845-846`).
`refresh` is never a model id; the reserved-token set is documented in the
command's `argument_hint` and help text.

### 6.7 What the operator sees

- Completion rows for a discovered profile read `<model-id>` with a detail
  naming the profile, so a list returned by a shared gateway is still
  attributable.
- The static rows (`_model_rows`, `builtins.py:815-837`) keep their existing
  labels, groups, context-window detail, `(current)` marker, and
  `disabled` reason.
- The single degradation note appears in the same notification surface as
  `builtins.py:896-898`, with no credential material in its text.

## 7. Functional requirements

### FR-1 — Lazy per-profile model discovery

Provide a discovery function that, given a `ProviderProfile` (or the active
`[execution]` when a profile is unnamed and `base_url` is set), returns a
bounded list of model id strings from `GET {base_url}/models` using
`agenthicc_http_client()`. It must not be called during start-up, session
restore, or any code path that does not immediately need candidates. A profile
without a `base_url` yields no request.

### FR-2 — Credential scoping per profile

Each request uses only the credential resolution belonging to the profile
being completed: profile `api_key`/`api_key_env`, then `[execution]`, then
`PROVIDER_API_KEY_ENVVAR` via the same order `credential_variable`
(`runners/preflight.py:124-150`) already encodes. A profile whose credential
does not resolve is not requested at all and contributes static rows only.

### FR-3 — Inline completion of the model argument

Register `completions_factory` on the `/model` `Command` (the hook at
`commands/command.py:231`, used by `/skills` at `builtins.py:1973`) so that
`SlashCommandTrigger._get_argument_matches` (`triggers/slash_command.py:140-210`)
produces argument candidates:
`/model <partial>` completes model ids for the named profile; `/model <partial>`
with no provider name completes provider/profile names first and model ids
once a scope is fixed. The factory receives only the argument prefix and must
return `list[str]` — it never raises (the caller already swallows exceptions at
`:166-170`, but an exception must also not be the trigger's design).

### FR-4 — Tab/Enter accept text only

An accepted candidate places text and does not switch. `Tab` maps to
`picker.complete` → `on_select` → `TriggerResult(buffer=...)` with no
`submit`; `Enter` on the highlighted row follows `picker.choose` →
`on_enter`, which may submit only when the typed line already names a
satisfiable command (`triggers/slash_command.py:248-271`). For the model
argument, accepting a candidate must leave the composer containing
`/model PROFILE model-id` with the cursor at the end and **no** model change
until the operator submits.

### FR-5 — Session memory cache with explicit refresh

Cache the first successful list per profile for the session. Invalidate on
`/model refresh` (FR-6), and when the profile's `base_url`, provider, or
credential source changes within the session. A refresh is the only path that
forces a network call on a warm cache.

### FR-6 — 24-hour disk cache and refresh commands

Persist successful lists per profile to a user-scoped cache file with
`fetched_at`; serve entries younger than 24 hours without a request. Provide
`/model refresh [profile|all]` and `/model cache` (report age and entry count
per profile, never credentials). Corrupt or unreadable cache files are ignored
and rebuilt, following the degrade-on-any-exception shape of
`AdCache.load` (`ads.py:59-67`).

### FR-7 — Bare `/model <model-id>` with ambiguity prompt

When the single argument is not a provider and not a profile, treat it as a
model id: resolve it across the configured profiles' candidate lists (cached or
discoverable); switch directly if exactly one profile serves it; else open a
picker of the matching candidates; else keep today's error
(`builtins.py:886`). `/model PROVIDER [MODEL]` and `/model PROFILE [MODEL]`
retain today's meaning.

### FR-8 — Bounded lists and bounded work

Cap discovered ids per profile (documented constant, at most a few hundred
entries), cap total completion rows rendered, cap the response body read, use
the shared client's bounded connect/read timeouts (`tools/http.py:1-30`), and
issue at most one request per profile per refresh. No retries beyond what the
shared client already does for transport errors.

### FR-9 — One bounded degradation note

For every failure class in §6.5, produce exactly one notification per profile
per session, naming the profile and the failure class, with no stack trace, no
request URL containing credentials, and no response body. The static catalogue
must render in the same frame (no empty picker, no "loading" state that can
persist).

### FR-10 — Secrets never logged, rendered, or persisted

Discovery must not place a key, token, `Authorization` header value, or
`SecretReference`-resolved value into: logs, notifications, picker rows, the
disk cache, exception messages, or diagnostics. The cache stores model ids,
profile name, provider, endpoint host, and timestamp only. Credential presence
is reported only as the missing-variable name that `ModelChoice.missing_env`
already carries (`runners/model_switch.py:41`).

### FR-11 — Documented behaviour and discoverability

`/model`'s `description`/`argument_hint` and help output mention completion,
`refresh`, and `cache`; `docs/reference/cli.md` and the TUI command reference
gained by `/model` describe them; the degradation note is documented as
expected behaviour, not a defect.

### FR-12 — Static catalogue is unchanged when discovery is unavailable

With discovery disabled, offline, or failing, `model_choices`
(`runners/model_switch.py:100-118`) returns exactly today's rows in today's
order, and every existing test in §2.7 keeps passing without modification.

## 8. Non-functional requirements

- **NFR-1 Latency.** Completion appears without waiting on the network: the
  first keystroke after `/model ` must render cached or static candidates
  immediately; a bounded fetch may refine the list afterwards, but no input
  keystroke may block on I/O.
- **NFR-2 Bounds.** One request per profile per refresh; bounded body read,
  bounded id count, bounded row count, bounded note length.
- **NFR-3 Resilience.** No exception from discovery, caching, parsing, or
  rendering may escape into the input loop; the failure modes of §6.5 are
  enumerated and each has a test.
- **NFR-4 Privacy.** No credential value in any output surface or on disk
  (FR-10). The cache file holds endpoint *host* only.
- **NFR-5 Determinism.** Ordering of candidates is stable (sorted ids within a
  profile, profiles in `sorted()` order as today), so repeated runs produce
  identical lists.
- **NFR-6 Compatibility.** Existing configuration files need no change; no new
  required key; a repository with no `[providers.*]` behaves identically to
  today.

## 9. Decisions taken

The four open questions were put to the operator and the clarification request
timed out; the following decisions were taken as the safest reversible
choices. Each is recorded with its rationale so a reviewer can overturn one
without re-deriving the rest.

- **D-1 (clarification assumption 1) — The `PROVIDER [MODEL]` form is retained; bare `/model <model-id>` is
  added.** Rationale: `_cmd_model` already distinguishes provider/profile from
  model (`builtins.py:876-895`) and `_requires_argument` already treats
  `"[provider] [model]"` as optional (`triggers/slash_command.py:301-308`).
  Changing the grammar would break muscle memory and every existing test;
  adding a second accepted shape does not. Ambiguity is resolved by prompting
  (FR-7) rather than by silently preferring the current profile, because the
  destination profile determines the endpoint and key used for the switch.
- **D-2 (clarification assumption 2) — Completion is inline in the composer, with the existing overlay
  picker retained for bare `/model`.** Rationale: the argument-completion
  mechanism (`_get_argument_matches`) and the accept path (`on_select`) already
  exist and are exercised by `/skills`, `/mcp`, `/workflow`; a second picker UI
  would duplicate `ChoicePickerOverlay` (`builtins.py:858-873`). Accepting text
  without switching follows the documented `SuggestionCapability` contract
  ("The text is not sent", `tui/input/capabilities.py:597-614`).
- **D-3 (clarification assumption 3) — Lazy `GET {base_url}/models` per profile, with the profile's key,
  session memory cache plus a 24-hour disk cache, degrade to
  `model_choices`.** Rationale: `base_url` and credential resolution already
  exist per profile (`config.py:2013-2014`, `runners/preflight.py:124-150`) and
  the `/models` list is the only OpenAI-compatible discovery surface that needs
  no new configuration. Laziness keeps start-up untouched (nothing contacts a
  provider today — §2.5). 24 hours matches the operator's tolerance for a
  stale-but-plausible list while bounding requests to roughly one per profile
  per day; a shorter TTL buys nothing because `/model refresh` is explicit.
  Degradation to `model_choices` is mandatory because that function is the
  contract the picker, the non-TUI listing and the tests already rely on.

## 10. Acceptance criteria

1. With one `[providers.*]` profile whose endpoint serves several models,
   typing `/model ` and the profile name lists those model ids as
   completions; with no profile, `/model ` lists exactly today's catalogue.
2. No outbound request occurs during start-up, resume, or `--headless`
   startup; a repository with no `[providers.*]` issues no request at all.
3. Accepting a completion with `Tab` leaves `/model PROFILE model-id` in the
   composer with the cursor at the end and the active model unchanged; the
   switch happens only on submit.
4. `Enter` on a highlighted completion that does not yet form a complete
   invocation places the text instead of submitting.
5. The request for profile `A` carries `A`'s credential and targets `A`'s
   `base_url`; it never uses profile `B`'s key or endpoint.
6. A second completion within the same session issues no additional request.
7. A cache entry younger than 24 hours is served with no request; an entry
   older than 24 hours triggers exactly one refresh on the next lazy need.
8. `/model refresh` forces exactly one request for the named profile;
   `/model refresh all` forces one per configured profile; `/model cache`
   reports age and entry counts and no credential material.
9. `/model <model-id>` served by exactly one profile switches to that profile
   and model; served by two profiles, it opens a picker of exactly those
   candidates and switches nothing until a row is chosen; served by none, it
   reports the existing `Unknown provider or profile` error.
10. `/model PROVIDER [MODEL]` and `/model PROFILE [MODEL]` behave exactly as
    today, including `--save` (`builtins.py:907-910`).
11. Each failure class — no base_url, unresolved credential, DNS failure,
    timeout, HTTP 4xx, HTTP 5xx, non-JSON body, JSON without a list, empty list,
    over-cap list, unreadable cache file — yields the static catalogue plus
    exactly one note naming the profile and the failure class.
12. No test or code path renders an API key, `Authorization` value, or resolved
    secret: a scan of cache files, notifications, picker rows, and log output
    after a discovery finds no credential value.
13. The disk cache contains only profile name, provider, endpoint host, model
    id strings, and a timestamp.
14. `tests/unit/test_model_switch_tux05.py`, `test_slash_trigger.py`,
    `test_trigger_system.py`, `test_trigger_picker_prd77.py`,
    `test_builtin_command_edges.py` and `test_suggestions.py` pass unchanged.
15. `/model`'s help text and `docs/reference/cli.md` mention argument
    completion, `refresh`, and `cache`.

## 11. Test plan

### Unit

- Discovery function: a fake client returning a plain list, an OpenAI-shaped
  `{"data": [{"id": …}]}` body, an empty list, a non-list, invalid JSON, and an
  over-cap list; assert the bounded id list and that each abnormal body raises
  the internal typed failure the degradation path expects.
- Credential scoping: with two profiles each having a distinct
  `api_key_env`, assert each request is built with its own resolved credential
  and endpoint, and that an unresolvable profile issues no request.
- Cache: fresh entry served without a call; entry at 24h + 1s triggers exactly
  one call; corrupt file ignored and rebuilt; a failed refresh leaves the
  previous list and its timestamp intact.
- Session memory: second completion for the same profile issues no call;
  `/model refresh` invalidates exactly that profile.
- `_requires_argument` / `argument_need` interaction for
  `"[provider] [model]"` with the new completion hook present
  (`triggers/slash_command.py:225-232`, `:301-308`).
- `completions_factory` output shape: sorted, de-duplicated, `list[str]`, and
  never raising for any input prefix including `""`, `" "`, and garbage bytes.

### Integration

- `SlashCommandTrigger._get_argument_matches` (`:140-210`) with the real
  `/model` `Command` registered: `/model `, `/model ol`, `/model ollama `,
  `/model ollama qw` produce the expected `MatchItem` values.
- `TriggerPickerOverlay.choose` (`trigger_picker.py:132-159`): `Tab`
  (`picker.complete`) closes and edits text without submitting; `Enter`
  (`picker.choose`) submits only for a complete invocation.
- `_cmd_model` grammar: `PROVIDER`, `PROFILE`, `PROVIDER MODEL`,
  `PROFILE MODEL`, bare `MODEL` with one match, two matches, no match,
  `--save`, `refresh`, `refresh all`, `cache`, and the non-TUI refusal path
  (`builtins.py:901-906`).
- Degradation note: one note per profile per session across repeated failures,
  and it names no credential.

### End-to-end

- Headless/TUI script: start with a repository containing two profiles pointing
  at a local stub endpoint, open the composer, type `/model <profile> `, accept
  a completion with `Tab`, submit with `Enter`, and assert the next turn's
  request carries the chosen model and that nothing switched before submit.
- Offline run: the same script with the endpoint unreachable completes with the
  static catalogue and one note; the session stays usable and a later submit of
  a statically listed model still switches.
- Cache age simulation: touch the cache timestamp to 24h + 1s and assert one
  refresh, then assert no further request until the next day or explicit
  refresh.

### Static and repository-level

- A repository search asserts `GET {base_url}/models` (or equivalent) is
  reachable from exactly one module and that the module is not imported from
  start-up, resume, or headless bootstrap paths.
- A secret-scan test asserts the cache file, note text, and picker rows contain
  no value from any configured `api_key`/`api_key_env` in the test fixture.
- `ruff`, formatting, type checking, and the docs link check as configured by
  the repository gates.

### Traceability — FR → acceptance criterion → named test

Proposed test names; they land in the files named in the last column. The
existing suites in §2.7 are the regression fence for FR-12 and must pass
unmodified.

| FR | AC | Named test(s) | File |
|----|----|---------------|------|
| FR-1 | 1, 2 | `test_prd266_discovery_parses_plain_and_openai_lists`; `test_prd266_discovery_not_called_on_startup_or_headless` | `tests/unit/test_model_catalog.py` |
| FR-2 | 5 | `test_prd266_request_uses_own_profile_credential_and_base_url`; `test_prd266_unresolvable_profile_issues_no_request` | `tests/unit/test_model_catalog.py` |
| FR-3 | 1 | `test_prd266_completions_factory_returns_sorted_str_list`; `test_prd266_slash_trigger_completes_model_argument` | `tests/unit/test_model_catalog.py`, `tests/unit/test_slash_trigger.py` |
| FR-4 | 3, 4 | `test_prd266_accept_places_text_without_switching` | `tests/unit/test_trigger_picker_prd77.py` |
| FR-5 | 6 | `test_prd266_second_completion_issues_no_request`; `test_prd266_session_refresh_invalidates_only_that_profile` | `tests/unit/test_model_catalog.py` |
| FR-6 | 7, 8 | `test_prd266_disk_cache_served_under_24h`; `test_prd266_disk_cache_expires_at_24h`; `test_prd266_refresh_forces_exactly_one_request`; `test_prd266_corrupt_cache_file_ignored_and_rebuilt` | `tests/unit/test_model_catalog.py` |
| FR-7 | 9 | `test_prd266_bare_model_id_single_profile_switches`; `test_prd266_bare_model_id_ambiguous_opens_picker`; `test_prd266_bare_model_id_unknown_keeps_existing_error` | `tests/unit/test_model_command_prd266.py` |
| FR-8 | 11 | `test_prd266_id_cap_row_cap_and_one_request_per_refresh` | `tests/unit/test_model_catalog.py` |
| FR-9 | 11 | `test_prd266_one_note_per_profile_per_session_across_failure_classes` | `tests/unit/test_model_catalog.py` |
| FR-10 | 12, 13 | `test_prd266_no_secret_in_cache_notes_rows_or_logs` | `tests/unit/test_model_catalog.py` |
| FR-11 | 15 | `test_prd266_help_and_cli_reference_mention_completion_refresh_cache` | `tests/unit/test_docs_references.py` |
| FR-12 | 10, 14 | `test_prd266_static_catalogue_unchanged_when_discovery_fails` | `tests/unit/test_model_switch_tux05.py` |

## 12. Recommended implementation shape

The shape below follows the seams the source already provides (§2), so each
piece lands in a module that exists or beside one that does. Names are
recommendations, not requirements; the contracts in §6 and §7 are what bind.

### 12.1 New module: `src/agenthicc/runners/model_catalog.py`

A sibling of `runners/model_switch.py` — same package, same "no credential
value escapes" discipline, and importable without pulling in the TUI.

- `@dataclass(frozen=True) class ModelCatalogEntry:` `profile: str`,
  `provider: str`, `endpoint_host: str`, `models: tuple[str, ...]`,
  `fetched_at: float`. `endpoint_host` is `urlsplit(base_url).hostname`, never
  the full URL.
- `async def fetch_profile_models(cfg, profile_name, *, environ=None, client=None) -> tuple[str, ...]`
  — builds the request from the profile's resolved `base_url` (the value
  `resolve_provider_profile` computes at `config.py:2013-2014`) and the
  credential from the same resolution `credential_variable`
  (`runners/preflight.py:124-150`) walks; issues one `GET` through
  `agenthicc_http_client()` (`tools/http.py`); returns sorted, de-duplicated,
  capped ids. Raises one internal typed failure (`ModelCatalogError`) carrying
  a short failure-class token — never a response body, URL query, or header.
- `def cached_models(cache, profile_name, *, now=None) -> tuple[str, ...] | None`
  — session-memory lookup first, then the disk entry when younger than
  `MODEL_CACHE_TTL_S = 24 * 60 * 60`. Returns `None` when nothing usable is
  cached.
- `class ModelCatalogCache:` `load(path)` / `save(path)` following the
  degrade-on-any-exception shape of `AdCache.load` (`ads.py:59-67`), storing
  `{"version": 1, "entries": [{"profile", "provider", "endpoint_host",
  "models", "fetched_at"}]}`. Default path:
  `user_config_path().parent / "model_catalog.json"` (`tui/preferences.py:32-43`),
  i.e. under `~/.agenthicc/`, never inside the workspace (§13).
- `def completion_candidates(cfg, prefix, *, scope="") -> list[str]` — the
  synchronous, non-blocking entry point the composer calls. It consults
  `cached_models` only and returns `[]` on a cold cache; warming is scheduled
  separately (12.3) so NFR-1 holds.

### 12.2 The `completions_factory` on `/model`

Add `completions_factory=_model_completions` to the `Command` at
`src/agenthicc/commands/builtins.py:1956-1964`, next to the existing
`handler=_cmd_model`. A new module-level function beside `_model_rows`
(`:815-837`):

```python
def _model_completions(prefix: str) -> list[str]:
    """Argument completions for /model: providers, then profiles, then model ids."""
```

It must return `list[str]` for **any** input and never raise: the trigger
already guards (`triggers/slash_command.py:162-170`) but the factory is the
contract boundary. Its behaviour mirrors `_get_argument_matches`
(`:140-210`), which splits on the first space, so `"ollama qw"` arrives as one
prefix string the factory parses itself into scope + model fragment.

`_cmd_model` itself (`:841`) gains one branch before the provider lookup at
`:876`: a reserved-token guard for `refresh` and `cache` (§6.6), then the
bare-`<model-id>` attempt of FR-7, then today's path unchanged. The provider
lookup, the `model_choice` call (`:890-895`), the credential warning
(`:896-898`), the non-TUI refusal (`:901-906`) and the
`switch_model`/`save_model` tail (`:907-910`) are not touched.

### 12.3 Warming without blocking the input loop

`completion_candidates` is pure cache lookup. Warming is one task per profile,
started from the TUI's existing background-task surface (`ctx.start_task`,
declared at `commands/command.py:141` and used by `_request_reload` at
`builtins.py:913-919`) or from a
`TriggerPickerOverlay.refresh()` hook, coalesced by a per-profile in-flight
flag so repeated keystrokes never stack requests (FR-8, NFR-2). When it
completes, the picker refreshes through `_sync_picker`
(`tui/input/unified_session.py:575-589`); when it fails, the note of FR-9 is
emitted once and nothing else changes.

### 12.4 Ambiguity resolution reuses the existing picker

FR-7's multi-profile case reuses `ChoicePickerOverlay` exactly as
`_cmd_model`'s no-argument branch does (`builtins.py:858-873`), with
`_model_rows` (`:815-837`) over the matching `ModelChoice` values. Building
those choices is `model_choice(cfg, provider, model, profile=name)`
(`runners/model_switch.py:71-98`), which already computes `missing_env` and
`current`, so the ambiguity picker inherits bypassed-unavailable rows for free.

### 12.5 Order of work

1. `model_catalog.py` with the fetch, cache, and `completion_candidates`
   contracts, unit-tested in isolation; not yet wired (§13 Rollout step 1).
2. `_model_completions` + the `Command` field — completion appears, static
   when the cache is cold.
3. Warming + picker refresh, then the FR-9 note with its
   once-per-profile-per-session gate.
4. `_cmd_model` reserved tokens and bare-`<model-id>` resolution over the
   ambiguity picker.
5. Help text and `docs/reference/cli.md`.

## 13. Rollout

1. Land the discovery + cache module with unit tests only, unused by the
   composer, so the network surface and its degradation paths are reviewable in
   isolation.
2. Register `completions_factory` on the `/model` `Command` and cover the
   trigger path; verify the static catalogue is unchanged when discovery
   returns nothing.
3. Add `refresh` / `cache` sub-tokens to `_cmd_model` with the reserved-token
   guard, and the bare-`<model-id>` resolution with its ambiguity picker.
4. Add the single-note degradation surface and its once-per-profile-per-session
   gate.
5. Update help text, `docs/reference/cli.md`, and the TUI command reference;
   add the end-to-end scripts.
6. Run the repository gates (format, lint, types, unit, integration, E2E,
   docs, secret scan) and the static import-reachability check from §11.

Each step leaves the operator-visible behaviour equal to or better than
today's; step 1 is a no-op at runtime.

## 14. Security and operational considerations

- **Credential handling.** Discovery borrows the *existing* resolution rules
  (`runners/preflight.py:124-150`) rather than reading environment variables
  directly, so a profile that `_cmd_model` would refuse to switch to is also
  never contacted for discovery. No value is retained beyond the request.
- **Destination policy.** Requests go through `agenthicc_http_client()`
  (`tools/http.py`), which applies the shared network policy and bounded
  timeouts; a `base_url` is already validated as http/https with a hostname at
  config load (`config.py:607-616`, `:929-931`, `:1976`).
- **Local endpoints are expected.** Ollama and internal gateways are the main
  beneficiaries; the feature must work fully offline (degradation is the normal
  path there, not an error).
- **Disk footprint.** One small JSON file under the user's agenthicc state
  directory (`~/.agenthicc/` convention, `plugins/trust.py:13`,
  `tui/preferences.py:32-43`), overwritten in place, bounded by the id cap.
  Nothing is written into the repository.
- **No repository mutation.** Unlike `AdRotator`'s
  `Path(".agenthicc/ads_cache.json")` default (`ads.py:81`), the model cache
  lives in the user state directory. This PRD explicitly does not write into
  the workspace.
- **Failure is quiet and bounded.** A degraded endpoint must never turn a
  documentation lookup into a support incident: one line, once, no traceback.
- **No privilege change.** The feature adds a read-only HTTP GET. It must not
  affect approvals, modes, workspace policy, or the command's
  `BusyPolicy.IMMEDIATE_READ_ONLY` behaviour (`builtins.py:1962`).

## 15. Evidence and limitations

**Evidence.** Every citation in §2 was read from the source tree at `main`
(`9043d48`): `commands/builtins.py:841-910` and `:815-837`;
`runners/model_switch.py:1-140`; `config.py:109`, `:260-265`, `:607-616`,
`:783-830`, `:929-931`, `:1952-2014`, `:2073`; `runners/preflight.py:124-150`;
`tui/trigger.py:41-130`; `tui/triggers/slash_command.py:49-308`;
`tui/workspace/overlays/trigger_picker.py:43-159`;
`tui/input/unified_session.py:383-394`, `:545-600`;
`tui/input/capabilities.py:597-614`; `commands/command.py:209`, `:231`;
`tools/http.py:1-60`; `auth.py:322-350`; `ads.py:18`, `:35-67`, `:70-147`;
`tui/triggers/at_mention.py:51`, `:321`; `memory/layers.py:71`;
`plugins/trust.py:13`; `tui/preferences.py:32-43`; `pyproject.toml:20`. The
absence check in §2.5 was a repository-wide search for a models-endpoint call,
which found only the `/models` alias at `builtins.py:1959`.

**Limitations.**

1. **The endpoint contract is unverified per provider.** OpenAI-compatible
   servers overwhelmingly expose `GET {base_url}/models`, but this PRD does not
   verify each of the four `SUPPORTED_PROVIDERS` (`config.py:109`) — Anthropic's
   native API in particular may require a different path or may not enumerate.
   A provider whose endpoint does not support the request simply lands in the
   degradation path (FR-9); the implementation must not special-case a provider
   by name without evidence.
2. **No live-endpoint test in CI.** The test plan uses a stub endpoint. A real
   provider is an operator-side check, listed in §11 as an end-to-end script
   rather than a CI gate.
3. **Cache staleness is accepted for up to 24 hours** (D-3). A model added to
   the endpoint today may not complete until the entry expires or the operator
   runs `/model refresh`.
4. **Ambiguity resolution depends on discovery succeeding.** With a degraded
   profile, `/model <model-id>` cannot attribute an id to it; the operator must
   name the profile. This is a deliberate consequence of FR-9, not an oversight.
5. **Line numbers are point-in-time.** All citations are against `9043d48` and
   will drift; the symbol names, not the line numbers, are the durable
   reference.
6. **Composer rendering details are not specified here.** Whether candidates
   appear as a dropdown only or additionally as inline ghost text is left to
   the implementation, provided §6.3's "no switch before submit" and NFR-1's
   "no keystroke blocks" hold.

## 16. Cross-review record

Both PRDs in this pair were re-checked against `9043d48` before hand-off. What
was verified, and how:

- **Every `path:line` citation resolved.** Each cited file exists and each cited
  line range is inside the file. Bare basenames in later sections
  (`builtins.py`, `config.py`, `triggers/slash_command.py`, …) resolve
  unambiguously to the module named in §2.
- **Every named symbol exists at the cited location**, confirmed by grepping the
  symbol and comparing the reported line with the citation: `_cmd_model`,
  `_model_rows`, `model_choice`, `model_choices`, `execution_for`,
  `ModelChoice`, `ProviderProfile`, `resolve_provider_profile`,
  `credential_variable`, `SUPPORTED_PROVIDERS`, `PROVIDER_DEFAULT_MODELS`,
  `user_config_path`, `CompletionsFactory`, `CompletionsFactory` consumers
  (`/skills`, `/authored`, `/mcp`, `/workflow`, `/workflows`), `MatchItem`,
  `TriggerHandler`, `TriggerPickerOverlay.choose`, `SuggestionCapability`,
  `AdCache`/`AdRotator`, `SCAN_TTL_S`, `SessionMemoryLayer`,
  `agenthicc_http_client`, `_exchange_code`.
- **The absence claims hold.** `"/models"` occurs exactly once in
  `src/agenthicc`, as `/model`'s alias at `commands/builtins.py:1959`; no
  `/model` registration sets `completions_factory`; no `GET {base_url}/models`
  call exists. Re-grepped at review time.
- **No invented CLI flag or config key.** `--headless` in criterion 2 is a real
  flag (`cli/parser.py:76`). The document introduces no CLI flag; `refresh`,
  `cache` and `all` are `/model` argument tokens this PRD defines, and §6.6
  says so explicitly.
- **FR coverage.** All twelve FRs map to at least one acceptance criterion and
  at least one named proposed test (§11 Traceability).
- **Corrections made during this review** (line drift, not substance):
  `USER_CONFIG_CANDIDATES` is `config.py:99`, not `:607-616`;
  `_get_argument_matches` splits at `:152` and resolves the command at `:156`
  (not `:157-158`/`:161`), and sorts at `:178-183` (not `:180-183`);
  `_sync_picker` is `:578-589`; `AdCache` starts at `ads.py:35`; `AdRotator` is
  at `:70` with its cache path at `:81` and load at `:85`; `SessionMemoryLayer`
  is `memory/layers.py:71`, not the module docstring at `:1-10`.
- **Internal contradiction fixed.** §6.6 said a refresh "re-fetches on the next
  need", contradicting FR-5 ("the only path that forces a network call on a
  warm cache") and criterion 8 ("forces exactly one request"). §6.6 now matches
  FR-5/FR-6/criterion 8: refresh is eager, TTL expiry is lazy (§6.2), and the
  grammar is `/model refresh [profile|all]` with the active profile as default.
- **Companion document.** This PRD and PRD-267 were checked for shared
  vocabulary: both treat `[execution]`, provider profiles, `base_url` and the
  `Configuration` command group the same way; the `/model` registration range
  `builtins.py:1956-1964` is cited identically in both; no requirement in one
  contradicts the other. Relative links to PRD-267 and the PRD index resolve.

## 17. Implementation record

Implemented on `feat/prd-266-model-autocompletion`. Where the code differs from this
document, or where the document was wrong about the tree, it is recorded here.

### What shipped

| FR | What shipped | Where |
|---|---|---|
| FR-1, FR-8 | `fetch_models`: one bounded `GET {base_url}/models`; ids sorted, de-duplicated, capped at 300 (more is a failure, as AC 11 lists "over-cap list"); the body read is capped at 1 MB | `runners/model_catalog.py` |
| FR-2, FR-10 | `resolve_endpoint` resolves a profile with `resolve_provider_profile` on a copy of the config (the runtime's own path), after `credential_variable` says the credential resolves; the key lives only on a request object that is out of `repr` | `runners/model_catalog.py` |
| FR-3 | `/model` completes through `Command.completions_with_context` (see deviation 1) | `commands/builtins.py`, `commands/command.py`, `tui/triggers/slash_command.py` |
| FR-4 | Unchanged: `on_select` places text, `on_enter` submits only an exact invocation; pinned by a composer test | `tests/unit/test_model_command_prd266.py` |
| FR-5, FR-6 | `ModelCatalogCache` (session memory plus a 24-hour disk file), `/model refresh [profile|all]`, `/model cache` | `runners/model_catalog.py`, `commands/builtins.py` |
| FR-7 | `/model MODEL-ID` through `resolve_scope`, then `ModelCatalog.resolve_serving`; one profile switches, several open a picker with each endpoint host, none keeps the old error | `commands/builtins.py` |
| FR-9 | `ModelCatalog._note`: one transient note per endpoint per session; a failure is remembered, so typing never retries | `runners/model_catalog.py` |
| FR-11 | `/model`'s description and `argument_hint`, `docs/reference/cli.md`, the TUI guide, the command table, the fact base, `llms-full.txt`, the README, the CHANGELOG | docs |
| FR-12 | `model_choices` is untouched; `test_prd266_every_picker_row_switches_exactly_as_before` compares `execution_for` for every profile row with plain resolution | `tests/unit/test_model_switch_tux05.py` |

### Deviations and corrections

1. **A context-aware completion hook instead of `completions_factory`.** The PRD's
   `_model_completions(prefix)` has no way to reach the session's profiles. A built-in
   `Command` is a module-level object shared by every session in the process (and rebuilt by
   `/reload` from the same objects), so binding a session's catalog onto it would leak between
   sessions. `Command.completions_with_context(prefix, CompletionContext)` is added beside
   `completions_factory`, whose plugin signature is unchanged. The session's
   `SlashCommandTrigger` receives a `completion_context` provider, the pattern it already uses
   for `workflow_registry`. A trigger without one offers no completions for `/model` and does
   not continue into argument entry, so the embedded input keeps its old behaviour.
2. **§2.3 and §6.3 were wrong that `/model PROFILE model-id` "already works".** `_cmd_model`
   discarded the model after a profile (`"" if profile else ...`) and `execution_for`
   resolved a profile with the profile's own model outranking everything. Without a fix a
   completed model would have been silently ignored. `execution_for` now runs a profile
   choice's model when it differs from the profile's catalogue model
   (`profile_catalogue_model`), and `_cmd_model` passes the profile's own model when none is
   typed, so every row the picker has always offered switches as before.
3. **§14's "applies the shared network policy" is not true of `agenthicc_http_client()`.** The
   destination policy is applied only when a `policy=` is passed, and it exists for
   model-chosen URLs: it refuses loopback and private addresses, which is where Ollama and
   internal gateways are. A profile's `base_url` is operator configuration, trusted as the model
   calls to it are, so no policy is passed. Redirects are not followed, so the credential never
   reaches another host.
4. **Over-cap lists fail, they are not truncated.** FR-8 says "cap", AC 11 and §6.5 list an
   over-cap list as a failure that degrades with a note. The failure reading is implemented,
   because silently dropping models would hide the one the operator wants.
5. **The `[execution]` endpoint is a scope.** FR-1 allows it; an unnamed profile with an explicit
   `[execution] base_url` is discovered under the provider's name and cached under `@execution`.
   A provider with no endpoint of its own is never fetched (§5).
6. **A failure is remembered for the session.** §6.5 forbids a retry loop, and `completions` is
   called on every keystroke, so a failed endpoint is not tried again until `/model refresh`.
7. **`TriggerPickerOverlay.requery()`.** The picker re-asked its trigger only when the typed text
   changed, so rows from a background fetch would not appear until the next key. `requery()`
   (via `UnifiedInputSession.refresh_picker`) asks again and keeps the highlighted row.
8. **Selecting `/model` from the palette now continues into argument completion**, as `/skills`
   does, because the command now has completions. Typing the full `/model` and pressing Enter
   still opens the Model picker.
9. **The completion rows' detail** is the generic `Use /model PROFILE model-id`, which already
   names the profile; §6.7's separate detail column was not added.

### Not done

- The §11 end-to-end scripts against a stub endpoint in a real terminal. The same flows are
  covered at the composer level (`UnifiedInputSession` with the real trigger and a
  `MockTransport` endpoint) in `tests/unit/test_model_command_prd266.py`. A real provider
  remains an operator-side check (§15.2).
- `prds/README.md` is not edited here; the index line is the owner's.
