---
title: "PRD-268: Use a ChatGPT Plan (Including Its Codex Allowance) Through Sign in with ChatGPT"
status: Proposed
version: 0.1.0
created: 2026-11-29
scope: "a new `chatgpt` provider: the official Sign in with ChatGPT plan-usage OAuth flow (loopback PKCE, dynamic client registration), a local per-account credential store with serialized refresh, a Responses API transport built upstream in lauren-ai, plan-usage error handling and UI, and the compliance guards OpenAI's terms impose on background use and remote serving"
related_prds:
  - PRD-11 # agenthicc.ai OAuth login and ads (a different login; this PRD must not collide with it)
  - PRD-162 # Provider connection profiles and OpenAI-compatible endpoints
  - PRD-190 # OpenAI-compatible reasoning_content round-trip
  - PRD-196 # Resume after permanent provider errors
  - PRD-222 # Scoped server authentication and authorization
  - PRD-237 # Provider routing, budgets and fallback
  - PRD-266 # Endpoint-derived model autocompletion
  - PRD-267 # --effort and /effort (mapped onto the Responses `reasoning` field here)
  - PRD-269 # The Claude counterpart of this PRD
tags:
  - providers
  - oauth
  - chatgpt
  - codex
  - responses-api
  - compliance
  - security
---

# PRD-268 — Use a ChatGPT Plan (Including Its Codex Allowance) Through Sign in with ChatGPT

**Related documents:** [PRD-269 — the Claude counterpart](prd-269-claude-profile-credentials-and-subscription-policy.md) ·
[PRD index](README.md) ·
[PRD-162 — provider profiles](prd-162-provider-connection-profiles-and-modal-endpoints.md) ·
[PRD-267 — `--effort`](prd-267-effort-cli-flag-and-slash-command.md)

## 1. Summary

agenthicc reaches OpenAI only with an API key (`OPENAI_API_KEY`, `config.py:268`).
A person who pays for a ChatGPT plan, which includes a Codex allowance, must also fund an
API account to use agenthicc. OpenAI now offers an official way to avoid that: **Sign in
with ChatGPT (SIWC) plan usage**, in which an application runs a loopback OAuth flow and
then calls the public Responses API with the user's access token, charged against the
user's plan. It is open to open-source projects, and agenthicc is MIT-licensed and public.

This PRD adds that path as a new provider, `chatgpt`. It does **not** reuse the Codex CLI's
`~/.codex/auth.json`, its OAuth client, or ChatGPT's `backend-api` (§5, D-1).

The work is larger than a login command because three things are missing, each verified in
this tree (§2): lauren-ai has no Responses transport (its OpenAI transport only calls
`chat.completions`), which lauren-ai itself should gain (D-3); every credential check in agenthicc assumes an environment variable;
and refresh tokens rotate, which agenthicc's many concurrent processes (TUI, detached
workers, schedules, subagent pools) can corrupt unless refresh is serialized. OpenAI's terms
also constrain two agenthicc features directly: *background use* needs express consent, and
requests must come only from the user's own runtime.

Because OpenAI's pages leave the exact tool-declaration shape unspecified and agenthicc is
a tool-calling agent, **a live spike (Phase 0) is a go/no-go gate** for everything that
follows (§12.2). Nothing in this PRD about tool calls has been run against a real account;
§15 lists every such claim.

lauren-ai is not a fixed constraint: it is a public MIT repository the maintainers can change.
The generic mechanics (the Responses transport, a documented per-request credential) are
therefore specified as an upstream change (§6.10); the OpenAI-specific policy, the OAuth
flow, the credential store and the compliance guards stay in agenthicc. (An earlier draft of
this PRD kept the transport in agenthicc and claimed a one-hour token could not be supplied
per request; both were wrong and are corrected in §2.2 and D-3.)

## 2. Evidence-backed current state

### 2.1 What exists in agenthicc

- **Provider list and credentials are environment-shaped.**
  `SUPPORTED_PROVIDERS = ("anthropic", "openai", "ollama", "litellm")` at
  `src/agenthicc/config.py:109`; `PROVIDER_API_KEY_ENVVAR` at `:268` maps a provider to one
  variable; `ExecutionSettings.effective_api_key` at `:1214` reads a literal, a
  `SecretReference`, `api_key_env`, or that variable.
- **A provider with no entry in `PROVIDER_API_KEY_ENVVAR` is treated as keyless.**
  `credential_variable` (`runners/preflight.py:124`) returns `""` ("the provider needs
  none") when `PROVIDER_API_KEY_ENVVAR.get(provider)` is `None` (`:143-145`). Registering
  `chatgpt` without changing this would make the pre-flight check pass for a user who has
  never signed in. The `/model` picker asks the same question through
  `missing_env=credential_variable(...)` (`runners/model_switch.py:103`), and the model
  catalog through `resolve_endpoint` (`runners/model_catalog.py:261`).
- **One place builds a transport.** `_LazyAgentRunner._create`
  (`runners/tui_session.py:293-304`) calls `_build_transport(self._llm_config())`, then
  optionally wraps it in `RecordingTransport`. `_build_transport` returns an `override`
  argument unchanged (`lauren_ai/_module.py:77-96`), and `LLMConfig` accepts any provider
  string (verified by constructing `LLMConfig(provider="chatgpt", model="m")`). Compaction
  (`memory/compactor.py:1104`) and subagent pools (`subagents/pool.py:316`) call
  `transport.complete`, so one `Transport` serves the whole session.
- **`agenthicc login` already exists and means something else.** `cli/manifest.py:37-39`
  registers `login`, `logout` and `whoami` for **agenthicc.ai** (PRD-11): `auth.py:31-34`
  holds `agenthicc.ai` URLs and `TokenStore` (`:117`) is hard-wired to one keyring entry
  (`KEYRING_SERVICE = "agenthicc"`, `:34`). Reusable ideas: PKCE and a loopback listener
  (`AuthClient.login`, `:241`), owner-only token files with a keyring-first read. Not
  reusable as-is: it binds `localhost` with path `/callback` (OpenAI requires
  `127.0.0.1` and `/auth/callback`, §2.3), and it stores a single account.
- **Dependencies.** `aiohttp`, `httpx` and `filelock` are present; **no JWT or
  cryptography library is installed** (verified), and `keyring` is only the optional
  `cloud` extra (`pyproject.toml`).
- **Many processes use one credential.** Detached workers are spawned with the
  supervisor's environment (`background/supervisor.py:515`, `:548`, `:575`) and build their
  own session through `_build_session_context` (`background/worker.py:1942`); schedules,
  `/loop` and subagent pools add more concurrent callers. A cross-platform inter-process
  lock exists: `InterProcessLock` (`runners/process_lease.py`, `fcntl` and `msvcrt`
  backends).
- **The retry policy would retry exactly the errors OpenAI says not to.**
  `_is_irrecoverable_provider_error` (`runners/agent_turn.py:513`) gives *every HTTP 4xx
  except 429* PRD-198's extra retry budget (`irrecoverable_error_max_retries`, default 5),
  and `runners/retry.py:152-168` retries transient errors up to `transport_max_retries`
  (default 10). SIWC answers `user_not_eligible` with 403, `unsupported_capability` with 400
  and `invalid_user` with 401, and OpenAI's guidance for each is to stop, not retry. A
  `usage_limit_exceeded` 429 would meet the transient path. Verified by execution, on the
  exceptions lauren-ai's `OpenAITransport` actually raises for SIWC-shaped error bodies from a
  mock endpoint: 400, 401 and 403 (`TransportError`, `AuthTransportError`) are
  `irrecoverable=True`; 429 and 503 (`TransientTransportError`) are `transient=True`. Without a typed error that both
  classifiers recognise, agenthicc would resend refused requests.
- **A session service can bind a non-loopback address.**
  `session_service/transport.py:16-37` allows it with an `auth_token`; `session serve` is
  registered at `cli/manifest.py:380`.
- **No isolation of the user's home from agent commands.** The exec tool scrubs credential
  *environment variables* (`tools/exec/child.py:51-62`). I found no sandbox or home-directory
  isolation in `tools/exec/` (searched for `bwrap`, `bubblewrap`, `unshare`, `ro-bind`,
  `deny`, `read_only`; Bubblewrap is used for worktree environments, a separate feature), and
  no deny list for credential *files* in `tools/sandbox.py`, `workspace_access.py`,
  `capability_gate.py` or `security.py` (searched for `.ssh`, `credentials`, `tokens.json`,
  `keyring`: no match). So a shell command the agent is allowed to run can read a token file
  in the user's home. In `Yolo` mode, which has "no per-action approval prompt"
  (`docs/usage/05-modes.md`), nobody is asked.

### 2.2 lauren-ai 1.6.2 (installed; `pyproject.toml` allows `>=1.6.1,<2`; upstream `main` is the same commit as the `v1.6.2` tag, `688aa02`)

- `OpenAITransport` calls only `client.chat.completions.create`
  (`lauren_ai/_transport/_openai.py:738`, `:886`, `:1002`). There is no Responses
  transport. A native `OpenAIResponsesService` exists (`lauren_ai/_providers.py:173`) but it is
  separate from the `Transport` protocol the agent loop uses.
- **A per-request credential already works, unofficially.** `LLMConfig.api_key` is typed
  `str | None`, but `OpenAITransport` hands whatever it holds to `AsyncOpenAI(api_key=…)`
  (`lauren_ai/_transport/_openai.py:436-437`), and the installed OpenAI SDK (3.60.0) accepts an
  *async callable* there and calls it before every request. Verified through lauren-ai's own
  transport against a mock endpoint: two requests carried `Bearer tok-1` and `Bearer tok-2`
  and the provider was called twice. (The SDK added a callable `api_key` in openai-python
  1.106.0, 2025-09-04, per its CHANGELOG, above lauren-ai's declared `openai>=1.35`; the
  awaitable form was verified only on 3.60.0.) Nothing validates it at runtime, so it works
  by accident; upstream should make it official (§6.10).
- `Transport` (`lauren_ai/_transport/__init__.py:750`) is a structural protocol: `complete`,
  `embed`, `count_tokens`. The agent loop and agenthicc use `complete` (streaming and not).
  `Completion`/`CompletionChunk` (`:481`, `:529`) already carry `reasoning_content` and tool
  call deltas (PRD-190).
- agenthicc's `client_options` is a closed allow-list (`config.py:350`:
  `follow_redirects`, `http2`, `verify`, `trust_env`, `max_redirects`, `local_address`), so
  nothing here can be injected from TOML.

- **Errors keep their provider code.** lauren-ai wraps SDK errors (`TransportError`,
  `AuthTransportError`, `TransientTransportError`) but the SDK error and its JSON body stay in
  the `__cause__` chain; for 400, 401, 403, 429 and 503 responses with SIWC-shaped bodies the
  `error.code` was recoverable in every case (verified). agenthicc can map SIWC's codes
  without an upstream change.
- **How a provider is added** (lauren-ai `CLAUDE.md`, "Transport layer — adding a new
  provider"): a new `_transport/_<name>.py`; the provider string in the `LLMConfig.provider`
  `Literal` (`lauren_ai/_config.py:172`), in `_build_transport` (`lauren_ai/_module.py:103`)
  and in two `LLMModule` paths (`lauren_ai/_module.py:332`, `:528`); tests under
  `tests/transports/`.
  `OpenAITransport` is 1,146 lines; its message and tool conversion (`_message_to_openai`
  `:170`, `_tool_schema_to_openai` `:298`), stream loop (`:860`) and exception classification
  (`:468`), all in `lauren_ai/_transport/_openai.py`, are what a Responses transport mirrors.
- **Governance and process.** `lauren-framework/lauren-ai` is public and MIT, the GitHub account
  used for this work has admin permission on it, and `v1.6.2` is its latest release. Versions
  come from git tags (setuptools-scm, `docs/development/versioning.md`) and a release is a tag
  push; its gates are `nox` sessions with an 80% coverage floor; branches follow `type/…`
  naming (`CONTRIBUTING.md`). The shared local checkout at
  `/root/python_projects/lauren-all/lauren-ai` is behind that release and holds uncommitted
  work in six files (including `_agents/_runner.py`), so upstream changes belong in a separate
  worktree off upstream `main`.

### 2.3 External evidence (primary sources, fetched 2026-11-29)

Everything below is quoted or paraphrased from OpenAI's own pages. URLs are the evidence.

| Fact | Source |
|---|---|
| Plan usage is open to open-source projects and personal local projects; paid or remotely hosted apps join a waitlist. | [Cookbook](https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt) |
| Eligible user plans for commercial apps: Go, Plus, Pro, Business; "Supported open-source tools remain available to all ChatGPT users". (The cookbook says Plus or Pro: older.) Usage draws on "the included ChatGPT Work and Codex allowance or applicable credits". | [Help Center](https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites) |
| Authorization `https://auth.openai.com/api/accounts/authorize`; token `https://auth.openai.com/api/accounts/oauth/token`; revocation `https://auth.openai.com/api/accounts/oauth/revoke`; JWKS `https://auth.openai.com/.well-known/jwks.json`; issuer `https://auth.openai.com`; PKCE `S256`; grants `authorization_code`, `refresh_token`. The discovery document was fetched live and agrees with the docs. | [Sign-in guide](https://developers.openai.com/siwc/token-sharing-open-source/sign-in), [discovery](https://auth.openai.com/.well-known/openid-configuration) |
| First sign-in uses `client_id=dynamic_agent_client`, `agent_name_hint`, and a persisted `ext_agent_host_id` (`urn:uuid:…` accepted). The callback returns the issued `client_id` (e.g. `oaiapp_…`), which must be saved and reused. No client secret or partner key. | Sign-in guide, Cookbook |
| Redirect: `http://127.0.0.1:<port>/auth/callback`; "Do not use `localhost`"; only the port may change between sign-ins; the listener starts before the browser opens. | Sign-in guide |
| Scopes `openid profile email` plus `offline_access resource.invoke chatgpt.tokens.use.direct`; `resource=https://api.openai.com/v1` in both the authorize and exchange requests. "A valid ID token alone does not authorize ChatGPT plan usage." | Sign-in guide |
| ID token: verify signature against the JWKS, issuer, audience (the issued client id), expiry and the saved `nonce`; use `sub` as identity. | Sign-in guide |
| Access token 1 hour (`expires_in: 3600`); refresh token 30 days and **rotates on every refresh**; token fields `access_token`, `refresh_token`, `id_token`, `token_type`, `expires_in`, `scope`, `earliest_refresh_at`. | [Token reference](https://developers.openai.com/siwc/token-sharing-open-source/token-reference) |
| Refresh: POST the token endpoint with `grant_type=refresh_token`, the issued `client_id`, the refresh token and `resource`; omit `scope`. "Serialize refreshes for the same session so two processes do not race a rotating token." Save the newest refresh token. | [Profiles and sessions](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions) |
| Credential record: flat JSON with `email`, `issuer`, `subject`, `client_id`, `ext_agent_host_id`, `id_token`, `access_token`, `refresh_token`, `token_type`, `expires_in`, `scopes`, `saved_at`; "Write files atomically with owner-only permissions (`0600` on Unix)"; tokens never in browser storage, source control, logs, analytics, support transcripts or URLs. The pages do not mention a keyring. | Sign-in guide, Profiles and sessions |
| Inference: `POST https://api.openai.com/v1/responses` with `Authorization: Bearer`; `store: false`, `stream: true`; use the public API, **not** ChatGPT's `backend-api`. Models from `GET /v1/models` (a `models` array; keep `visibility == "list"`; send `slug`). | [Models and inference](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference) |
| Rejected or required: system-role message items are rejected (use `instructions`); omit `background`, `conversation`, `max_output_tokens`, `max_tool_calls`, `metadata`, `moderation`, `multi_agent`, `prompt`, `prompt_cache_retention`, `safety_identifier`, `temperature`, `top_logprobs`, `top_p`, `truncation`, `user`; skip `previous_response_id` over HTTP and resend history in `input`; function and custom tools "must be grouped in namespaces or passed as `additional_tools` input items"; image generation, file search, Code Interpreter, native computer use, hosted MCP/connectors and `tool_search` are unsupported. | [Preview limitations](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations) |
| Structured errors: `subscription_sharing_user_not_eligible` (403), `…_usage_limit_exceeded` (429), `…_usage_unavailable` (503), `…_unsupported_capability` (400, `error.param`), `…_route_not_supported` (403), `…_invalid_user` (401), `…_user_unavailable` (503); refresh errors `invalid_grant`, `invalid_refresh_token`, `token_expired`, `refresh_token_expired`, `refresh_token_invalidated`, `refresh_token_reused`, `invalid_client`. "OpenAI does not quietly move the request to a different billing route"; an app "should never switch silently". OpenAI does not notify an app when a user disconnects it. | [Errors and recovery](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery) |
| Terms §3.1: requests "must originate from the user's local runtime or a remote runtime only that user controls"; "Obtain express consent before background use"; "Another user's activity must not trigger requests to the authenticated user's account"; use the plan "only for the application they connected" and give no "general-purpose API access for other tools"; no pooling, reselling, sharing or rotating accounts; persistent token storage "must be local and under the user's control". §7: OpenAI may monitor and "suspend or disable your application's access". | [Terms](https://openai.com/policies/sign-in-with-chatgpt-terms/) |
| UI expectations: a "Using ChatGPT plan" indicator with a "Manage usage" link to `https://chatgpt.com/settings/usage`; a first-sign-in confirmation; a usage-limit state whose primary action is "Manage usage". Users can cap each app weekly and disconnect it under Settings > Security and login. | [UI/UX guidelines](https://developers.openai.com/siwc/ui-ux-guidelines), Help Center |
| Codex's own cached login is `~/.codex/auth.json`, "treat it like a password"; the page describes sharing only among Codex clients and says nothing permitting other tools to reuse it. | [Codex authentication](https://learn.chatgpt.com/docs/auth) |

Not relied on: a community gist that describes reusing Codex CLI tokens against ChatGPT's
backend. It was not read, and OpenAI's own page tells integrators not to use `backend-api`.

## 3. Problem

1. **A ChatGPT plan cannot pay for agenthicc.** The user needs an API account and key even
   though OpenAI offers an official plan-usage route for open-source tools.
2. **There is no Responses transport.** The route requires `POST /v1/responses` with
   `store: false`, streaming, and a different request shape (`instructions`, `input` items,
   namespaced tools) from the Chat Completions transport lauren-ai ships.
3. **Credentials are assumed to be environment variables.** Pre-flight, `/model`, the model
   catalog, failure copy and first-run text all key off a variable name; a provider without
   one is treated as keyless (§2.1).
4. **Rotating refresh tokens meet many processes.** An unserialised refresh by a detached
   worker and the TUI at once can invalidate the session (`refresh_token_reused`).
5. **Two agenthicc features sit on OpenAI's compliance line.** Detached and scheduled runs
   are "background use"; a non-loopback `session serve` can let other people trigger
   requests on the user's plan.
6. **Token files are reachable by the agent.** No sandbox or deny list was found (§2.1), and a
   30-day refresh token is more valuable than an API key that can be revoked in one click.
7. **`login` is taken.** The obvious command name already authenticates with agenthicc.ai.

## 4. Goals

1. `agenthicc provider login chatgpt` signs in through the official flow and stores a
   credential only this user's machine holds.
2. `[execution] provider = "chatgpt"` (or a saved profile) runs ordinary turns, tool calls,
   compaction and subagents on the plan through a new Responses transport.
3. Refresh is correct under concurrency across processes and survives a rotated token.
4. Every OpenAI plan-usage error becomes a clear agenthicc message with the right action;
   nothing ever falls back to API-key billing silently.
5. The terms' obligations are enforced in code, not only in docs: background-use consent,
   local-runtime-only, no pooling, no token leakage.
6. A signed-out or unconfigured session says exactly what to do; it is never treated as
   keyless.
7. The feature is verified against a real account before any tool-calling code is merged
   (Phase 0), because the documentation does not settle it.

## 5. Non-goals

- **Reusing the Codex CLI's login.** No reading of `~/.codex/auth.json`, no Codex OAuth
  client id, no `chatgpt.com/backend-api` (D-1).
- **Delegating the agent loop to Codex** (`codex app-server`, JSON-RPC). It would replace
  agenthicc's loop, tools, modes and approvals rather than add a provider.
- **Device-code login.** OpenAI's SIWC pages describe a loopback flow only (§15, Q9).
- **Keyring storage in v1** (D-5).
- **Hosted or multi-user deployments.** OpenAI routes those through its interest form and
  the terms forbid another user triggering requests.
- **Automatic switching between plan and API key**, or between accounts (D-8).
- **Hosted tools** (web search via the Responses tool, file search, code interpreter,
  image generation) and **embeddings** over the plan.
- **Changing agenthicc.ai's `login`/`logout`/`whoami`.**
- **Anthropic.** See PRD-269.

## 6. Product contract

### 6.1 Commands

A new `provider` group; the existing top-level `login`, `logout` and `whoami` keep meaning
agenthicc.ai, and their help text gains "(agenthicc.ai account)".

```text
agenthicc provider login chatgpt [--no-browser] [--new-account] [--allow-background]
agenthicc provider logout chatgpt [--all]
agenthicc provider status [chatgpt|anthropic]
```

`login` ends by listing the account's models (§6.5), offering to save
`[execution] provider = "chatgpt"` and `model` through `save_config_value`
(`tui/preferences.py:54`), and printing the §6.7 first-sign-in text. It never writes config
without asking.

### 6.2 The OAuth flow

1. Load or create the host id (§6.3). Choose a loopback port, bind a listener on
   `127.0.0.1`, **then** open the browser.
2. Generate fresh `state`, `nonce` and a PKCE verifier (`S256`).
3. First sign-in: authorize with `client_id=dynamic_agent_client`,
   `agent_name_hint=agenthicc`, `ext_agent_host_id`, `redirect_uri=http://127.0.0.1:<port>/auth/callback`,
   scopes `openid profile email offline_access resource.invoke chatgpt.tokens.use.direct`,
   `resource=https://api.openai.com/v1`. Later sign-ins use the saved issued `client_id`,
   omit `agent_name_hint`, and send the retained ID token as `id_token_hint`.
4. On the callback: reject a mismatched `state`; handle `error` (`access_denied` stops
   without exchanging); persist the returned `client_id` **before** exchanging the code; if a
   reauthorization returns a different `client_id`, reject it.
5. Exchange the code at the token endpoint with the same `redirect_uri` and `resource`.
   On `invalid_grant`, restart with the issued client id.
6. Validate the ID token (signature via JWKS, issuer, audience equal to the issued client id,
   expiry, `nonce`). Require `chatgpt.tokens.use.direct` in the granted scopes; without it,
   keep the identity, mark plan usage **disabled**, and tell the user (OpenAI's guidance), do
   not run inference.
7. Write the credential record (§6.3), then print the account label.

`--no-browser` prints the authorize URL and accepts the final callback URL pasted back. This
is not described in OpenAI's pages; it is an agenthicc addition validated in Phase 0 (§15, Q9).

### 6.3 Local state

Under `~/.agenthicc/providers/chatgpt/` (never under a workspace root):

```text
host.json                     # {"ext_agent_host_id": "urn:uuid:…"}  one per installation
accounts/<client_id>.json     # the credential record, 0600, replaced atomically
accounts/<client_id>.lock     # InterProcessLock target
active                        # the client_id this machine uses by default
```

The record has OpenAI's fields (§2.3) plus two agenthicc fields: `background_consent`
(`true`/`false`, set at login, §6.8) and `plan_usage_enabled`. Separate records per issued
client id; never pair one registration's client id with another's tokens. The directory is
created `0700`. On Windows the files inherit the user profile's access controls (the same
stance Claude Code documents for its credential file); `0600` is Unix-only.

Tokens are never written to `agenthicc.toml`, the conversation journal, the kernel event log,
cassettes, `config show`, support exports or diagnostics. `config.py:326`
(`_SENSITIVE_KEY_PARTS`) and `tui/runtime/session_export.py:62` (`_Redactor`) already redact
by key and value; this PRD adds the token shapes to both and tests it (FR-12).

### 6.4 Refresh

A single function, `ChatGPTCredentials.access_token()`, is the only way a request obtains a
token. Under `InterProcessLock(accounts/<client_id>.lock)`:

1. Re-read the record. If another process already refreshed (a newer `saved_at` or
   `expires_in`), use it.
2. If the token is within five minutes of expiry **and** `now >= earliest_refresh_at` when
   present (§15, Q4), POST the refresh grant (§2.3).
3. Replace `access_token`, `refresh_token`, `id_token`, expiry and scopes **together** in one
   atomic write. A failed write after a successful rotation is an error shown to the user,
   not swallowed: the old refresh token may already be invalid.
4. On `5xx`/network failure, keep credentials and retry with bounded backoff. On
   `invalid_grant`, `invalid_refresh_token`, `token_expired`, `refresh_token_expired`,
   `refresh_token_invalidated` or `refresh_token_reused`, clear the tokens and require a new
   sign-in with the saved client id. On `invalid_client`, fail with a generic message
   (a developer error).

### 6.5 Provider, model list and credential state

`chatgpt` joins `SUPPORTED_PROVIDERS`. There is **no static default model**: the list is
account-specific. `ExecutionSettings.effective_model()` returns the configured model, and an
unset model is a pre-flight finding with the fix "run `/model`" rather than a guess.
The model list comes from `GET https://api.openai.com/v1/models` with the account's token,
read from the `models` array (not OpenAI-compatible `data`), keeping `visibility == "list"`
in server order, showing `display_name` and sending `slug`. The cache key includes the issued
`client_id` and is invalidated on account switch (PRD-266's `ModelCatalog` gains a parser for
this shape).

`credential_variable` is replaced by a function that returns a credential *state* instead of
a variable name (shared seam, PRD-269 FR-1; whichever PRD lands first introduces it with this
signature). For `chatgpt` the state is `signed_out`, `signed_in`, `plan_usage_disabled` or
`reauthentication_required`, with the fix text for each.

### 6.6 The Responses transport (built in lauren-ai)

`OpenAIResponsesTransport` is added to lauren-ai (§6.10) and implements its `Transport`
protocol for the OpenAI Responses API. agenthicc selects it with
`LLMConfig(provider="openai_responses", base_url="https://api.openai.com/v1", api_key=<async callable>)`,
so `_LazyAgentRunner._create` needs no `override`. The callable is `ChatGPTCredentials.access_token`
(§6.4), so the token is read **per request**, which the OpenAI SDK supports natively (§2.2).

| lauren-ai `Transport` input | Responses request | Owner |
|---|---|---|
| `system` | `instructions` (never a system-role item) | lauren-ai |
| user/assistant text | `input` message items | lauren-ai |
| tool schemas | `tools` entries by default; the shape SIWC accepts (namespaced `tools`, or `additional_tools` input items) is applied by `request_transform` once Phase 0 proves it | lauren-ai default, agenthicc override |
| assistant tool calls / tool results | `function_call` / `function_call_output` items, matched by call id | lauren-ai |
| `request_options.provider["reasoning_effort"]` (PRD-267) | `reasoning: {"effort": …}` | lauren-ai |
| `temperature`, `top_p`, `max_tokens`, `max_completion_tokens`, stop sequences | sent when set, **except** fields in the transport's `omit` set; for SIWC they are all omitted and a one-time notice says the output cap cannot be set | mechanism upstream, SIWC's set in agenthicc |
| `stream` false or true | `stream_only`: always `stream: true`, a non-streaming call assembles the stream; `store`: `False` | mechanism upstream, both set by agenthicc for SIWC |
| history | resent in full each turn when `store` is false; no `previous_response_id` | lauren-ai |

The options object is `ResponsesOptions(store: bool | None = None, stream_only: bool = False,
omit: frozenset[str] = frozenset(), request_transform: Callable[[dict[str, Any]], dict[str, Any]] | None = None)`,
carried on `LLMConfig`. `request_transform` runs last on the final request arguments; it is
where agenthicc's SIWC policy (`providers/chatgpt/policy.py`) removes rejected fields and
reshapes tools.

A test asserts the absence of every field OpenAI lists as rejected (§2.3) in the request
agenthicc produces. Stream events map to `CompletionChunk`: text deltas to `delta`, function-call
argument deltas to `ToolCallDelta`, reasoning summaries to `reasoning_content_delta`,
`response.completed` to usage and stop reason (`tool_use` when function calls are present),
`response.incomplete` to `max_tokens`, `response.failed` and error events to §6.9. A
turn counts as successful only after `response.completed`. `embed` raises a clear
"not supported by the Responses transport"; `count_tokens` is an estimate.

Whether reasoning items must be replayed (`include: ["reasoning.encrypted_content"]`), the
exact event names for function-call arguments, and the accepted tool shape are **not**
documented on the pages fetched; they are Phase 0 questions (§15).

### 6.7 What the user sees

- First successful plan-enabled sign-in: a one-time notice, using OpenAI's sample wording
  adapted to the terminal: "You're using your ChatGPT plan. Eligible usage in agenthicc uses
  your ChatGPT plan. Manage usage in your ChatGPT settings."
- The status line shows **"Using ChatGPT plan"** beside the model, and `/status` shows the
  account label, the issued client id's last characters, and
  `Manage usage: https://chatgpt.com/settings/usage`.
- `/model` lists the account's models while signed in and shows `chatgpt` as unavailable
  ("run `agenthicc provider login chatgpt`") otherwise.
- OpenAI's UI guidance targets graphical apps; the terminal adaptation is a judgement
  (§15, Q8).

### 6.8 Compliance guards

- **Background use needs consent.** `login` asks "Allow agenthicc to use your ChatGPT plan
  for background work (detached agents, schedules, loops, goal runs)?" and records the answer
  (`--allow-background` answers yes for scripts). "Background" is any request made by a
  process or turn not attached to the interactive session the user is driving: `--detach`,
  `agents resume/retry`, `/background`, schedules, `/loop`. Without consent, those paths
  refuse at their existing pre-flight (`BackgroundSupervisor.preflight_launch`,
  `background/supervisor.py:511`) with the command that grants it. Foreground subagent pools
  are part of the user's own turn. `--headless` run by the user's own script is treated as
  background, conservatively (§15, Q6).
- **Local runtime only.** A `chatgpt`-backed session refuses to start `session serve` on a
  non-loopback address (`session_service/transport.py:16-37`) and refuses attachments from
  another principal. No code path exposes the plan as a general-purpose API (no proxy,
  no tool that forwards raw requests).
- **No pooling or rotation.** One account is active per process. A usage-limit error never
  selects another account or a different provider.
- **No silent billing change.** `chatgpt` is excluded from PRD-237 fallback chains. On
  `subscription_sharing_usage_limit_exceeded` the turn stops and the notice offers
  "Manage usage" and, as an explicit choice, `/model` to pick an API-key provider.

### 6.9 Error mapping

New `FailureKind`s (`runners/failure_kinds.py`) with copy and one action each:

| Condition | Kind | Copy / action |
|---|---|---|
| no record, or `plan_usage_enabled` false | `PLAN_SIGNED_OUT` / `PLAN_USAGE_DISABLED` | "Run `agenthicc provider login chatgpt`." / "ChatGPT plan usage is off. Enable it at sign-in, or use your own API key (`/model`)." |
| `401` before a stream, `subscription_sharing_invalid_user`, refresh-terminal codes | `PLAN_REAUTH` | "Your ChatGPT session expired. Run `agenthicc provider login chatgpt`." (only after confirmed revocation or a terminal refresh error) |
| `403` before a stream | `PLAN_FORBIDDEN` | "Plan usage isn't permitted here (region or policy)." |
| `subscription_sharing_user_not_eligible` | `PLAN_NOT_ELIGIBLE` | explain; no retry, no OAuth loop |
| `subscription_sharing_usage_limit_exceeded` | `PLAN_USAGE_LIMIT` | stop; link `https://chatgpt.com/settings/usage`; do not guess a reset time |
| `…_usage_unavailable`, `…_user_unavailable`, `503` | existing `OVERLOADED` path | keep credentials; bounded backoff |
| `subscription_sharing_unsupported_capability` | `PLAN_UNSUPPORTED` | read `error.param`; name the feature; never resend the same body |
| `…_route_not_supported`, `chatpass_v2_*` | generic provider failure | log request id; developer error |
| disconnect confirmed by a request or refresh | `PLAN_REAUTH` | "Your ChatGPT connection was removed. Sign in again." |

A transient network or infrastructure failure never clears credentials.

**Retry classification.** The transport raises a typed `ChatGPTPlanError` carrying the
OpenAI code, HTTP status, request id and a `retryable` flag. `_is_irrecoverable_provider_error`
and `_is_transient_network_error` (`runners/agent_turn.py`) check for that type **first**:
`retryable=False` for every row above except the three `503` rows, which are retried with the
existing bounded backoff and nothing else. In particular a 4xx from this provider never
consumes PRD-198's irrecoverable budget, and a 429 `usage_limit_exceeded` is never retried.

### 6.10 The upstream change in lauren-ai

Additive: no existing provider changes behaviour.

1. **Credential type.** `LLMConfig.api_key` is widened to
   `str | Callable[[], Awaitable[str]] | None`, documented as "a provider called before every
   request", with a transport test that two requests carry two different tokens. Today this
   works by accident (§2.2). A config's `repr` must never expose a token. For `anthropic` the
   SDK's own `credentials=` and `profile=` already flow through `client_options`; no change
   (PRD-269 §6.9).
2. **The transport.** `src/lauren_ai/_transport/_openai_responses.py` with
   `OpenAIResponsesTransport`: `complete` (streaming and not), `count_tokens` (estimate),
   `embed` (a clear unsupported error), exception classification matching
   `OpenAITransport._classify_exception`, tool-call deltas and `reasoning_content`
   (PRD-190), built on the OpenAI SDK's `responses` resource. Conversion helpers are shared
   with `_openai.py` only where behaviour is identical.
3. **Registration.** `"openai_responses"` in the `LLMConfig.provider` `Literal`
   (`lauren_ai/_config.py:172`), `LLMConfig.for_openai_responses(...)`, `_build_transport`
   (`lauren_ai/_module.py:103`), both `LLMModule` paths (`lauren_ai/_module.py:332`, `:528`),
   public exports.
4. **Options.** `ResponsesOptions` (§6.6) as a field on `LLMConfig`.
5. **Tests and docs.** `tests/transports/test_openai_responses.py` using an in-process HTTP
   transport with recorded SSE fixtures (no network); the 80% coverage floor; `docs/`,
   `llms-full.txt`, `CHANGELOG.md`; the transport's file added to the strict-typing list in
   `pyproject.toml`.
6. **Dependency floors.** The new transport needs the SDK's Responses resource and a callable
   `api_key`. Its floor comes from a version-matrix run (callable `api_key` first shipped in
   openai-python 1.106.0; the awaitable form is verified only on 3.60.0), and an older SDK
   raises the existing "install openai" `AgentConfigError`.
7. **Process.** Branch `feat/openai-responses-transport` in a worktree off upstream `main`;
   `uv run nox` (their default PR gate); a pull request to `lauren-framework/lauren-ai`. A
   **release is a tag push by its maintainers** (`docs/development/release.md`); only then
   does agenthicc raise its `lauren-ai` floor. agenthicc carries no private copy of the
   transport in the meantime (replace, don't layer).

What stays in agenthicc: the SIWC policy (`omit` set, tool reshaping, forced `store` and
`stream_only`), the OAuth and credential code, error mapping into `FailureKind` and the
retry-classifier typing, the UI and the compliance guards.

## 7. Functional requirements

- **FR-1 — Phase 0 gate.** Before FR-7 to FR-9 merge, a maintainer with an eligible plan runs
  `scripts/chatgpt_plan_probe.py` and records in §17 the results for: the accepted
  tool-declaration shape; whether plain top-level function tools work; reasoning-item
  replay with `store: false`; `reasoning.effort`; parallel tool calls; streaming event
  names; `instructions` limits; a usage-limit and an unsupported-capability error body.
  If no workable tool shape exists, the feature stops and this PRD is closed as infeasible.
- **FR-2 — Credential store.** §6.3, with owner-only atomic writes, a `0700` directory,
  one record per issued client id, and a persistent host id.
- **FR-3 — Login.** §6.2, including exact redirect rules, state/nonce/PKCE, JWKS validation
  and the scope check. Requires the optional `chatgpt` extra (D-6); without it login fails
  closed with the install command.
- **FR-4 — Refresh.** §6.4, serialised by `InterProcessLock`, atomic, with the terminal and
  transient error split.
- **FR-5 — Logout.** Stop requests; POST `token`, `token_type_hint=refresh_token` and the
  issued `client_id` to the discovered revocation endpoint; an empty `200` is success; on
  failure retry with backoff, then clear locally and say remote revocation was unconfirmed
  and that the user can disconnect in ChatGPT settings; keep `client_id` and the host id.
- **FR-6 — Provider and credential state.** `chatgpt` in `SUPPORTED_PROVIDERS`; replace
  `credential_variable` with the credential-state seam and update every caller
  (`runners/preflight.py`, `runners/model_switch.py:103`, `runners/model_catalog.py:276-295`,
  `runners/failure_kinds.py:336`,
  `:344`); no provider is keyless unless it says so explicitly.
- **FR-7 — Transport (upstream).** §6.6 and §6.10: `OpenAIResponsesTransport` in lauren-ai,
  selected by `provider="openai_responses"`; agenthicc supplies `ResponsesOptions` and the
  SIWC policy and passes the credential as an async callable.
- **FR-8 — Tools.** Tool declaration and the call/result round trip in the Phase 0 shape,
  including parallel calls and subagent pools.
- **FR-9 — Reasoning.** `/effort` and `--effort` (PRD-267) map to `reasoning.effort`;
  reasoning summaries surface as `reasoning_content`; replay per Phase 0.
- **FR-10 — Errors.** §6.9, including the typed `ChatGPTPlanError` and the change to both
  retry classifiers; the existing classifiers' behaviour for every other provider is
  unchanged.
- **FR-11 — UI.** §6.7.
- **FR-12 — Compliance and leakage.** §6.8; token shapes added to both redactors; a test
  that a real token string never appears in any file under a session directory, the kernel
  log, a recorded cassette, `config show` output or a support export.
- **FR-13 — Models.** §6.5 model list, parser, cache key and account-switch refresh.
- **FR-14 — Documentation.** A guide section, `docs/reference/cli.md`, `llms-full.txt`,
  README, with the terms' obligations stated plainly, the `preview` status of OpenAI's
  feature, and the fact that OpenAI can suspend an integration.
- **FR-15 — Upstream delivery and floor.** The lauren-ai change merges and is released first
  (§6.10); agenthicc's `lauren-ai` floor is raised to that release in the same change that
  registers `chatgpt`; no copy of the transport exists in agenthicc.

## 8. Non-functional requirements

- **NFR-1 No credential, no cost.** Importing agenthicc or starting any session that does not
  use `chatgpt` adds no module and no I/O. `cli.help.modules` and `cli.agents_json.modules`
  are zero-tolerance budgets (`docs/reference/performance-budgets.json`); the `provider`
  group registers through the manifest stub, and the JWT library, `InterProcessLock` and
  the transport are imported only on use.
- **NFR-2 Fail closed.** A missing extra, an unverifiable ID token, a missing
  `chatgpt.tokens.use.direct` scope, or an unreadable record never degrades to an
  unauthenticated or API-key request.
- **NFR-3 Bounded.** Token requests have timeouts and bounded retries; a stuck refresh never
  holds the lock past its timeout; every user-visible error is one line plus one action.
- **NFR-4 Determinism.** Transport request building is a pure function of its inputs so it
  can be golden-tested without a network.
- **NFR-5 Observability without secrets.** Logs carry HTTP status, error code, request id and
  the issued client id's tail, never a token.

## 9. Decisions taken

- **D-1 — Official SIWC, not Codex token reuse.** OpenAI documents SIWC for exactly this use,
  names the public Responses API as the target, and says not to use `backend-api`. Its Codex
  page treats `auth.json` as a password shared among Codex clients. Reusing it would depend
  on an undocumented client id and endpoint and on a policy OpenAI has not granted. Cost:
  more engineering (dynamic registration, host id, a Responses transport).
- **D-2 — A distinct `chatgpt` provider, not `openai` plus a flag.** The base URL, protocol,
  transport, model list, credential and errors all differ; a flag would spread
  `if plan:` branches through every `openai` path.
- **D-3 — The Responses transport is built upstream, in lauren-ai.** (Revised: the first
  draft kept it in agenthicc because lauren-ai looked fixed.) Message, tool and stream-event
  conversion, streaming assembly and reasoning are generic mechanics that every lauren-ai user
  of the Responses API needs; lauren-ai already ships the native service and the SDK supports
  it; and a copy in agenthicc would leave two diverging OpenAI conversion layers. The SIWC
  *policy* (rejected fields, tool shape, forced `store` and streaming) is agenthicc's and
  reaches the transport through `omit`, `stream_only` and `request_transform`. Cost: a
  cross-repository release before agenthicc can ship the provider. Phase 0 does not wait for
  it: the probe uses the OpenAI SDK directly.
- **D-4 — New command group `provider`.** Overloading `login` would break agenthicc.ai users.
- **D-5 — File storage as OpenAI documents it; no keyring in v1.** The pages specify an
  atomic owner-only file and are silent on keyrings; the existing `TokenStore` swallows
  keyring errors into a file fallback, which hides which one is in use. Revisit with
  evidence on blob limits (§15, Q11).
- **D-6 — ID-token verification through an optional extra (`chatgpt = PyJWT[crypto]`).**
  OpenAI requires JWKS signature verification; no library is installed. An extra keeps the
  base install and the module budgets unchanged. Skipping verification is not an option the
  docs allow.
- **D-7 — Background consent is explicit and defaults to no.** OpenAI's terms require
  "express consent"; a prompt at login plus an enforcing pre-flight is the least surprising
  reading.
- **D-8 — No automatic fallback, ever.** OpenAI's own guidance and the terms' pooling clause
  point the same way; surprise billing is the worst outcome.

## 10. Acceptance criteria

1. With a fake SIWC server, `provider login chatgpt` completes: dynamic registration, the
   issued `client_id` saved before the exchange, ID token and scope checks, a `0600` record.
2. The redirect is `http://127.0.0.1:<port>/auth/callback`; `localhost` or another path is
   never used; the listener is bound before the browser opens.
3. A mismatched `state`, wrong `nonce`, bad ID-token signature, wrong audience, missing
   `chatgpt.tokens.use.direct`, or a changed `client_id` on reauthorization each fail with one
   bounded line and store nothing usable.
4. Two processes refreshing at once perform **one** refresh; the loser reads the winner's
   record; the refresh token is rotated exactly once.
5. A write failure after a rotation is reported, and a restart does not silently reuse the
   old refresh token.
6. `[execution] provider = "chatgpt"` with no record makes pre-flight **block** with the
   login command; it is never treated as keyless.
7. A turn sends `POST /v1/responses` with `store: false`, `stream: true`, `instructions`, a
   bearer token read at request time, and **none** of the rejected fields.
8. A two-tool, parallel-tool-call turn round-trips (Phase 0 shape); a subagent pool runs on
   the same account.
9. `usage_limit_exceeded` stops the turn, links the usage page, switches nothing, and does not
   clear credentials; `unsupported_capability` names `error.param` and does not resend. For
   each non-`503` plan error the provider sees **exactly one** request: neither the transient
   retry nor PRD-198's irrecoverable budget fires. The three `503` rows retry with bounded
   backoff and credentials are kept.
10. A detached run, schedule or `/loop` without recorded consent is refused at pre-flight
    with the granting command; with consent it runs and refreshes under the lock.
11. `session serve` on a non-loopback address refuses to start for a `chatgpt` session.
12. A token string never appears in the conversation journal, kernel log, cassette, config
    dump or export (the redaction test).
13. `provider logout chatgpt` revokes, clears the three tokens, keeps the client id and host
    id, and reports an unconfirmed revocation honestly.
14. `agenthicc --help`, `agents --json` and every non-ChatGPT startup load the same number of
    modules as before.
15. Phase 0's results are recorded in §17 and every claim in §15 marked verified or still
    open.
16. The lauren-ai change is additive: its existing transport, config and agent suites pass
    unchanged, a config with a `str` `api_key` behaves as before, and a test shows an async
    callable `api_key` supplying a different token to each of two requests.

## 11. Test plan

### Unit

- PKCE `S256` challenge, `state`/`nonce` uniqueness, redirect-URI construction and validation,
  callback parsing (error, missing `client_id`, different `client_id`).
- ID-token validation table: bad signature, wrong `iss`, wrong `aud`, expired, wrong `nonce`,
  missing scope; JWKS fetched once and cached.
- Record read/write: `0600`, atomic replace, torn-write recovery, host-id persistence,
  separate records per client id.
- Refresh: due/not due, `earliest_refresh_at`, rotation replaces all fields, each documented
  terminal code clears tokens, transient codes do not, a failed persist is surfaced.
- (Upstream, lauren-ai) request-builder golden tests for every generic row of §6.6, and the
  async-callable credential. (agenthicc) a property test that the SIWC policy removes every
  rejected field for arbitrary `request_options`/config input.
- (Upstream, lauren-ai) stream-event mapping from recorded SSE fixtures: text, tool call, parallel tool calls,
  reasoning summary, completed, incomplete, failed, mid-stream `response.failed` with each
  `subscription_sharing_*` code.
- Credential-state function for every provider (including: `ollama` is keyless on purpose;
  `chatgpt` never is).

### Integration

- A fake SIWC server (aiohttp): authorize with an automatic redirect, token endpoint with
  rotation, JWKS, revocation, `/v1/models`, scripted `/v1/responses` SSE. Full login, a
  session turn, forced expiry and refresh, logout.
- Two real processes racing the refresh (`multiprocessing`), asserting one rotation.
- The pre-flight and `/model` behaviours; the failure copy for each §6.9 row; the
  background-consent refusal at `preflight_launch`, schedules and `/loop`.

### End to end

- A scripted session on the fake server: sign in, `/model`, a tool-using turn, `/compact`,
  a subagent pool, `/effort high`, then a usage-limit response.
- Non-ChatGPT startup unchanged (module-count probe, as in `scripts/perf_budget.py`).

### Live acceptance (manual, recorded in §17)

`scripts/chatgpt_plan_probe.py` and the checklist in §12.2 against a real Go, Plus, Pro or
Business account. CI cannot do this.

### Traceability

| FR | AC | Named tests (proposed) | File |
|---|---|---|---|
| FR-1 | 15 | live probe record (manual) | PRD §17 |
| FR-2 | 1, 12 | `test_prd268_record_is_owner_only_atomic_and_per_client` | `tests/unit/test_chatgpt_store.py` |
| FR-3 | 1, 2, 3 | `test_prd268_login_flow_against_fake_server`; `test_prd268_redirect_uri_rules`; `test_prd268_id_token_validation_table` | `tests/unit/test_chatgpt_oauth.py`, `tests/integration/test_chatgpt_login_flow.py` |
| FR-4 | 4, 5 | `test_prd268_two_processes_refresh_once`; `test_prd268_failed_persist_after_rotation_is_reported` | `tests/integration/test_chatgpt_refresh.py` |
| FR-5 | 13 | `test_prd268_logout_revokes_and_keeps_client_id` | `tests/unit/test_chatgpt_oauth.py` |
| FR-6 | 6, 14 | `test_prd268_chatgpt_is_never_keyless`; `test_prd268_startup_module_count_unchanged` | `tests/unit/test_preflight.py`, `tests/e2e/test_cli_import_budget.py` |
| FR-7 | 7 | `test_prd268_policy_removes_every_rejected_field`; `test_prd268_credential_callable_is_the_token_source` | `tests/unit/test_chatgpt_policy.py` |
| FR-8 | 8 | `test_prd268_parallel_tool_calls_round_trip`; `test_prd268_subagent_pool_uses_account` | `tests/integration/test_chatgpt_tools.py` |
| FR-9 | 8 | `test_openai_responses_maps_reasoning_effort` (upstream); `test_prd268_effort_reaches_the_request` | lauren-ai `tests/transports/test_openai_responses.py`; `tests/unit/test_chatgpt_policy.py` |
| FR-10 | 9 | `test_prd268_error_codes_map_to_failure_kinds`; `test_prd268_plan_errors_are_sent_once_and_never_retried`; `test_prd268_503_rows_back_off_and_keep_credentials` | `tests/unit/test_chatgpt_errors.py`, `tests/integration/test_chatgpt_retry.py` |
| FR-11 | — | `test_prd268_status_line_and_status_command_show_plan_usage` | `tests/unit/test_status_line.py` |
| FR-12 | 10, 11, 12 | `test_prd268_background_without_consent_is_refused`; `test_prd268_serve_non_loopback_refused`; `test_prd268_tokens_never_reach_any_artifact` | `tests/integration/test_chatgpt_compliance.py` |
| FR-13 | — | `test_prd268_models_endpoint_shape_and_account_switch` | `tests/unit/test_model_catalog.py` |
| FR-14 | — | `test_prd268_docs_mention_terms_and_commands` | `tests/unit/test_docs_references.py` |
| FR-7, FR-15 | 7, 16 | upstream: `test_openai_responses_conversion`, `…_streaming_events`, `…_tool_calls`, `…_errors`, `test_async_callable_api_key_is_called_per_request`; agenthicc: `test_prd268_floor_matches_the_release_with_the_transport` | lauren-ai `tests/transports/`, `tests/unit/test_config.py`; `tests/unit/test_dependencies.py` |

## 12. Recommended implementation shape

Names are recommendations; §6 and §7 bind.

### 12.1 Modules

**lauren-ai (upstream, §6.10):** `src/lauren_ai/_transport/_openai_responses.py`
(`OpenAIResponsesTransport`), `ResponsesOptions` in `_config.py`, registration in
`_module.py`, tests in `tests/transports/`, docs and `llms-full.txt`.

**agenthicc:** `src/agenthicc/providers/chatgpt/` with `oauth.py` (login, refresh, revoke),
`store.py` (records, host id, lock), `policy.py` (the SIWC `omit` set, tool reshaping and
forced `store`/`stream_only`, passed as `ResponsesOptions`), `errors.py` (the §6.9 mapping and
`ChatGPTPlanError`), `models.py` (model list). `cli/commands/provider.py` holds the commands.
Everything is imported lazily. `pyproject.toml` gains the `chatgpt` extra and, once the
upstream release exists, the raised `lauren-ai` floor.

### 12.2 Order of work

0. **Phase 0 (gate):** `scripts/chatgpt_plan_probe.py`, talking to OpenAI through the `openai`
   SDK directly so it needs nothing from lauren-ai, and the recorded results. Includes the
   interest-form question for open-source integrations (§15, Q5).
U. **Upstream (lauren-ai), in parallel with steps 1 and 2:** (U1) widen `LLMConfig.api_key`
   with its test and docs; (U2) the transport, `ResponsesOptions`, registration, tests and
   docs, using Phase 0's tool-shape answer for the defaults; (U3) a release by its maintainers.
1. The credential-state seam and its callers (no new provider yet; zero behaviour change for
   existing providers).
2. Store, host id, login, logout, refresh, the fake server and their tests. No transport.
3. After the lauren-ai release: raise the floor, register `chatgpt`, plain text turns,
   `/model` listing, error mapping.
4. Tools, subagents, reasoning and `/effort`.
5. UI, consent and serve guards, redaction, docs.

Each step is independently revertable; steps 1 to 2 ship no user-visible provider.

## 13. Rollout and compatibility

1. No existing configuration changes meaning. `chatgpt` is inert until a user signs in.
2. The seam in step 1 changes how `ollama` and unknown providers are described internally;
   `ollama` stays keyless explicitly.
3. The `chatgpt` extra is optional; its absence only disables login.
4. OpenAI's feature carries a "preview" heading and no stability commitment. The docs say so,
   and an unsupported-capability or route error is shown as OpenAI's decision, not a bug.
5. Because OpenAI can suspend an integration (§7 of the terms), the provider is documented as
   best-effort and the API-key provider remains the supported fallback, chosen by the user.
6. **Cross-repository order.** The lauren-ai change merges and is released first; agenthicc
   raises its floor in the change that registers `chatgpt`. The lauren-ai change is additive,
   so its other users are unaffected.
7. If the lauren-ai release is delayed, agenthicc ships steps 1 and 2 only (nothing
   user-visible) and does not carry a private copy of the transport.

## 14. Security and operational considerations

- **A refresh token on disk is a 30-day bearer credential and the agent can reach it.** There
  is no home-directory sandbox that I found (§2.1). Mitigations in this PRD: `0700`/`0600`, a location
  outside every workspace root, redaction of token shapes in all agent-visible and exported
  output, and the exec environment scrub. What it does **not** solve: an approved shell command
  such as `cat ~/.agenthicc/providers/chatgpt/accounts/*.json`. A path deny-list for the exec
  tool is the right follow-up and is listed as a separate decision, because it changes the
  exec contract for every provider (§15).
- **Prompt injection toward the login flow.** The callback listener accepts exactly one
  matching `state`, on `127.0.0.1`, for a bounded time, and closes.
- **Consent is a security control.** The background-use guard exists so that an unattended
  run cannot spend a plan the user never agreed to expose.
- **Vulnerabilities.** The terms require contacting OpenAI promptly about a breach or
  vulnerability; the docs name the contact path.
- **Revocation is user-side too.** OpenAI does not tell an app when a user disconnects it; the
  first failing request or refresh reveals it and the app stops, without wiping credentials on
  transient failures.

## 15. Evidence and limitations

**Verified in this session.** The code citations in §2.1 and §2.2 (read from the tree at
`8670579` and from lauren-ai 1.6.2); that `LLMConfig` accepts `provider="chatgpt"`; that
`_build_transport` returns an override unchanged; that an async callable `api_key`
supplies a fresh bearer token to every request, in the OpenAI SDK alone and through
lauren-ai's `OpenAITransport`; that lauren-ai's wrapped errors keep OpenAI's `error.code` in
their `__cause__` chain and are classified by agenthicc's retry code as in §2.1 (run against
a mock endpoint); that no JWT or crypto library is installed;
OpenAI's endpoints, via the live discovery document; every other external fact in §2.3, by
fetching OpenAI's pages on 2026-11-29.

**Not verified: no ChatGPT account was available, so nothing was sent to OpenAI.**

- **Q1 — Tool declaration shape.** The limitations page says function and custom tools "must be
  grouped in namespaces or passed as `additional_tools` input items". Whether plain top-level
  function tools work is unknown. agenthicc is a tool-calling agent; this is the go/no-go.
- **Q2 — Reasoning replay.** With `store: false`, whether reasoning items must be resent
  (`include: ["reasoning.encrypted_content"]`) is general Responses practice, not stated on the
  pages fetched.
- **Q3 — `reasoning.effort`** is not on the omit list but is not shown as accepted either.
- **Q4 — `earliest_refresh_at`.** Listed as a token field; its semantics are not explained.
- **Q5 — Registration.** The cookbook says open-source needs no client secret or partner key
  and points developers to the docs; whether an open-source integration should also submit the
  interest form or accept the SIWC terms is unclear.
- **Q6 — "Background use".** Not defined by OpenAI. §6.8 is a conservative reading; `--headless`
  is the doubtful case.
- **Q7 — Eligibility drift.** The Help Center (Go, Plus, Pro, Business) and the cookbook (Plus,
  Pro) disagree; agenthicc relies on the server's `user_not_eligible` answer, not a list.
- **Q8 — Terminal UI.** OpenAI's guidance is for graphical apps; the status-line text is an
  adaptation.
- **Q9 — Headless login.** Only a loopback flow is documented; the paste-the-callback fallback
  and an SSH tunnel to the loopback port are untested.
- **Q10 — `count_tokens`** has no endpoint on the pages fetched; an estimate is assumed.
- **Q11 — Keyring.** Not covered by OpenAI's pages; Windows credential-blob size limits may
  matter for three JWTs and were not measured.

- **Q12 — OpenAI SDK floors for the new transport.** A callable `api_key` first shipped in
  openai-python 1.106.0 (its CHANGELOG); the awaitable form and the Responses resource were
  verified only on 3.60.0. The upstream floor must come from a version-matrix run, not from
  this PRD.
- **Q13 — Upstream release.** A lauren-ai release is a maintainers' tag push; its timing and
  version number are not decided here, and the ordering in §12.2 depends on it.

**Other limitations.** OpenAI's docs describe a JavaScript SDK; the flow here is implemented
from the protocol description, so a divergence from the SDK's behaviour is possible. The
terms and eligibility can change; docs and code should cite the pages and be re-read at each
release. The installed `openai` and lauren-ai versions were not exercised against `/v1/responses`.

## 16. Cross-review record

- Each `file:line` in §2.1/§2.2 was read in the tree on 2026-11-29 (agenthicc at `8670579`).
- Each external row in §2.3 was fetched from the cited page on 2026-11-29; the endpoints were
  cross-checked against the live discovery document and agreed.
- Pages that conflicted: plan eligibility (cookbook versus Help Center), recorded in Q7. The
  Help Center page is newer and was preferred.
- Secondary sources (news and community write-ups) were read for leads only and are not cited
  as evidence.
- The lauren-ai facts were checked against the installed 1.6.2, which equals upstream `main`
  and the `v1.6.2` tag (`gh api`, 2026-11-29); the local checkout was not used because it is
  behind the release and holds uncommitted work.
- **Revision 2.** Corrected the statement that a one-hour token cannot be supplied per request
  (it can, §2.2), moved the transport upstream (D-3, §6.10), and re-ran the retry-classifier
  demonstration on lauren-ai's wrapped exceptions instead of raw SDK errors.

## 17. Implementation record

*(Empty until Phase 0 and each later phase land: the live probe's results, deviations, and
which §15 questions closed.)*
