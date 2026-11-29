---
title: "PRD-269: Run Claude on Anthropic Profile Credentials, and State What a Claude Subscription Can and Cannot Do in agenthicc"
status: Proposed
version: 0.1.0
created: 2026-11-29
scope: "first-class support for Anthropic profile credentials (Console OAuth sign-in and Workload Identity Federation) that agenthicc's transport already accepts but its pre-flight, failure copy, model catalog and first-run guidance reject; the documented supported route for Max, Ultra and Team subscribers (monthly API credits); a visible fence around subscription tokens; and a recorded decision NOT to build a claude.ai subscription login"
related_prds:
  - PRD-162 # Provider connection profiles and OpenAI-compatible endpoints
  - PRD-198 # Bounded recovery for permanent provider errors
  - PRD-237 # Provider routing, budgets and fallback
  - PRD-266 # Endpoint-derived model autocompletion
  - PRD-268 # The ChatGPT counterpart of this PRD (shares the credential-state seam and the `provider` command group)
tags:
  - providers
  - anthropic
  - oauth
  - credentials
  - policy
  - compliance
---

# PRD-269 — Run Claude on Anthropic Profile Credentials, and State What a Claude Subscription Can and Cannot Do in agenthicc

**Related documents:** [PRD-268 — the ChatGPT counterpart](prd-268-chatgpt-plan-sign-in-provider.md) ·
[PRD index](README.md) ·
[PRD-162 — provider profiles](prd-162-provider-connection-profiles-and-modal-endpoints.md)

## 1. Summary

The request is "let agenthicc use my Claude subscription". After reading Anthropic's own
current terms, **that request cannot be met by a third-party tool**, and this PRD says so with
the evidence rather than building something that violates them.

Anthropic's Legal and compliance page states that it "does not permit third-party developers
to offer Claude.ai login into their own applications, or to route requests through Free, Pro,
Max, or Ultra plan credentials on behalf of their users", and that developers "may not
collect, store, or intermediate Claude.ai credentials or session tokens". The Agent SDK
overview says the same and tells developers to use API-key authentication. agenthicc is a
third-party application. So this PRD does **not** add a claude.ai login, accept a subscription
token, read Claude Code's credential files, or run the user's `claude` binary as a backend
(§5, D-1).

What it delivers instead is what Anthropic *does* support, and what a subscriber can
legitimately get:

1. **Anthropic profile credentials.** A user who signs in to the Claude Console with
   `ant auth login` (no API key) or who uses Workload Identity Federation gets a profile on
   disk that the Anthropic SDK reads. **agenthicc's transport already uses it**: verified by
   running the installed SDK through lauren-ai and capturing the request (§2.1). But
   agenthicc's pre-flight blocks the session with "No API key for anthropic", its failure
   copy and first-run text say "set `ANTHROPIC_API_KEY`", and its model catalog cannot
   authenticate. Closing that gap is the code change.
2. **The supported route to plan value.** Max, Ultra and Team plans include monthly API
   credits that are spent through a linked Console organization, which is exactly what (1)
   authenticates against. Pro and Enterprise are not eligible. The PRD documents this
   accurately, including what it does not cover (§2.3).
3. **A fence, not a wall.** `ANTHROPIC_AUTH_TOKEN` is accepted today, legitimately, for
   gateways and organization credentials. A subscription token pasted into it would violate
   Anthropic's terms, and agenthicc has no reliable way to tell the two apart (Console OAuth
   tokens are prefixed `sk-ant-oat01-`, §2.3, and no documented prefix separates a
   subscription token, §15). The PRD adds a visible notice
   and tests that agenthicc never touches Claude Code's credential stores.
4. **A gate for the future.** The Agent SDK note reads "Unless previously approved". If
   Anthropic grants written approval, a subscription-backed path can be specified then; until
   it exists, none is built (§6.8).

This changes how a person **authenticates**, not what they **pay**: usage on a profile is
billed to the Console organization (credits or API rates), not drawn from claude.ai plan
limits.

## 2. Evidence-backed current state

### 2.1 What agenthicc does today, verified by execution

I ran the installed stack (`anthropic` 0.125.0 through lauren-ai 1.6.2) against a temporary
`ANTHROPIC_CONFIG_DIR` holding a fake `user_oauth` profile (`configs/default.json` and a
`0600` `credentials/default.json`) with no `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or
`ANTHROPIC_PROFILE` set:

- `build_llm_config(ExecutionSettings(provider="anthropic"))` produces `api_key=None`
  (`config.py:3288`, `effective_api_key` at `:1214`); lauren-ai then passes no key
  (`lauren_ai/_transport/_anthropic.py:572`), so the SDK's own discovery takes over and the
  client holds a `CredentialsFile` credentials provider.
- A real outgoing request, captured with an in-process mock HTTP transport, carried
  `Authorization: Bearer sk-ant-oat01-…` and `anthropic-beta: oauth-2025-04-20`.
- **agenthicc then refuses the same environment.** `check_credentials` returned a *blocking*
  `PreflightIssue(message='No API key for anthropic.', fix='Set ANTHROPIC_API_KEY, or run
  /model to pick another provider.')`.

So the transport works; the surrounding agenthicc code does not know profiles exist.

Where credential knowledge is hard-coded to environment variables:

- `credential_variable` (`runners/preflight.py:124-165`) and `_TOKEN_ENVVARS`
  (`:39`, only `ANTHROPIC_AUTH_TOKEN` besides the key). The `/model` picker asks the same
  question (`runners/model_switch.py:103`), so a signed-in user is shown `anthropic` as
  unavailable.
- Failure copy: `MISSING_CREDENTIALS` ("No API key for …", `runners/failure_kinds.py:336`) and `REJECTED_CREDENTIALS` ("rejected the API key", `:344`).
- First-run and fallback strings: `tui/workspace/notice.py:5`, `runners/agent_turn.py:1097`,
  `runners/headless.py:349`.
- The model catalog authenticates with a bearer built from `effective_api_key`
  (`runners/model_catalog.py:255-320`); a profile has no key, so it reports `no_credential`.
- `[providers.*.client_options]` is a closed allow-list (`config.py:350`) with no `profile`,
  so a named profile cannot be selected from configuration (the SDK accepts `profile=`).
- `pyproject.toml` allows `anthropic>=0.35,<1`, but profiles and Workload Identity Federation
  first shipped in **0.98.0** (2026-05-04: "add Workload Identity Federation, interactive
  OAuth, and auth profiles", from the SDK's CHANGELOG), so a resolver may pick a release
  that cannot do it.
- Detached workers inherit the supervisor's environment and build their own session
  (`background/supervisor.py:515`, `background/worker.py:1942`); a profile on disk is
  visible to them without any change, but pre-flight there has the same blind spot.

Existing behaviour that already helps: the exec tool scrubs environment variables ending in
`_TOKEN`, `_SECRET`, `API_KEY` and similar (`tools/exec/child.py:62`), so
`ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_IDENTITY_TOKEN` do not reach
tool subprocesses. A client-side credential failure (a bare `AnthropicError`, or `WorkloadIdentityError`)
carries no HTTP status, so it is neither a transient network error nor a 4xx under
`_is_irrecoverable_provider_error` (`runners/agent_turn.py:513-527`) and propagates at once.
Verified by execution: both classifiers return `False` for it, whereas an API 401 or 403
is `irrecoverable=True` (PRD-198's budget) and a 429 or 503 is `transient=True`. A missing
profile raised through lauren-ai's `AnthropicTransport` gives the same `False`/`False`.

### 2.2 The Anthropic SDK (0.125.0 installed)

- Resolution order, from the client's own docstring (`anthropic/_client.py:186-199`):
  explicit `api_key`/`auth_token`/`credentials`/`config`/`profile` arguments (and then
  environment credentials are *not* consulted); `ANTHROPIC_API_KEY`/`ANTHROPIC_AUTH_TOKEN`;
  `ANTHROPIC_PROFILE`; Workload Identity Federation environment variables; the active profile
  on disk.
- `CredentialsFile` (`lib/credentials/_providers.py`) implements `user_oauth` (refresh-token
  grants, atomic write-back, rotation) and `oidc_federation`; the constant
  `OAUTH_API_BETA_HEADER = "oauth-2025-04-20"` is `anthropic/lib/credentials/_constants.py:21`.
- Errors (verified): `AuthenticationError → APIStatusError → APIError → AnthropicError`, but
  `WorkloadIdentityError → AnthropicError` (not an `APIError`), and a missing or invalid profile
  raises a bare `AnthropicError` **when the client is constructed** ("Config file not found
  at …"). A client-side problem is therefore `AnthropicError` and not `APIError`. Through
  lauren-ai's `AnthropicTransport` a missing profile reaches the caller as that same
  unwrapped `AnthropicError` (cause `FileNotFoundError`), verified. A failure raised later,
  during a request (a refresh, say), may arrive wrapped in lauren-ai's transport errors; that
  was not exercised, so the classification inspects the whole `__cause__` chain (§6.5).
- Profile names are validated against path traversal
  (`anthropic/lib/credentials/_constants.py:135`).

### 2.3 External evidence (primary sources, fetched 2026-11-29)

| Fact | Source |
|---|---|
| "**OAuth authentication** is intended exclusively for purchasers of Claude Free, Pro, Max, Ultra, Team, and Enterprise subscription plans and is designed to support ordinary use of Claude Code and other native Anthropic applications." | [Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance) |
| "Developers building products or services that interact with Claude's capabilities, including those using the Agent SDK, should use API key authentication through Claude Console or a supported cloud provider. Anthropic does not permit third-party developers to offer Claude.ai login into their own applications, or to route requests through Free, Pro, Max, or Ultra plan credentials on behalf of their users. Moreover, developers may not collect, store, or intermediate Claude.ai credentials or session tokens — sign-in to a Claude account must complete through Anthropic's own flow." "Anthropic reserves the right to take measures to enforce these restrictions and may do so without prior notice." | same |
| The restriction "does not restrict how customers provision and manage their own API keys or third-party inference provider credentials", nor "prevent an end user from signing in to the unmodified Claude Code binary with their own Claude subscription". Running Claude Code *inside your product* requires the Commercial Terms and conditions (unmodified binary; each end user authenticates with their own credentials). | same |
| "Unless previously approved, Anthropic does not allow third party developers to offer claude.ai login or rate limits for their products, including agents built on the Claude Agent SDK. Use the API key authentication methods…"; branding: products must not be named or styled "Claude Code". | [Agent SDK overview](https://code.claude.com/docs/en/agent-sdk/overview) |
| Consumer Terms §3 item 7: "Except when you are accessing our Services via an Anthropic API Key or where we otherwise explicitly permit it, to access the Services through automated or non-human means, whether through a bot, script, or otherwise." §2: "You may not share your Account login information, Anthropic API key, or Account credentials with anyone else". Effective Oct 8, 2025. | [Consumer Terms](https://www.anthropic.com/legal/consumer-terms) |
| Claude Code's credential precedence: cloud provider; `ANTHROPIC_AUTH_TOKEN` (sent as `Authorization: Bearer`, "for an LLM gateway or proxy"); `ANTHROPIC_API_KEY`; `apiKeyHelper`; `CLAUDE_CODE_OAUTH_TOKEN` (a long-lived subscription token from `claude setup-token`, "authenticates with your Claude subscription"); Anthropic profile and federation credentials; subscription OAuth from `/login`. Claude Code stores its login in `~/.claude/.credentials.json` (`0600`) or the macOS Keychain. | [Authentication](https://code.claude.com/docs/en/authentication) |
| Signing in to the Console "without an API key" stores an **Anthropic profile**; it "creates no API key", the profile refreshes automatically, and expiry produces an "expired profile login" error. That sign-in also "signs you out of any claude.ai login stored on the machine" (Claude Code). | same |
| `ant auth login` "opens a browser-based OAuth flow against the Claude Console", needs no API key, supports `--no-browser` (paste the returned code), binds the token to one workspace, writes `credentials/<profile>.json` and `configs/<profile>.json`, and "is intended for local development and scripting on your own machine"; non-interactive workloads use Workload Identity Federation. Install: Homebrew, a release binary, or `go install`. | [CLI authentication](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/authentication), [quickstart](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart) |
| Profile layout: config directory `$ANTHROPIC_CONFIG_DIR`, else `~/.config/anthropic`, else `%APPDATA%\Anthropic`; `configs/<profile>.json` is non-secret, `credentials/<profile>.json` is secret and written `0600`; active profile from `$ANTHROPIC_PROFILE`, then `active_config`, then `default`; precedence as in §2.2. The minted access token is "prefixed `sk-ant-oat01-…`" and sent as `Authorization: Bearer`; scopes `workspace:developer` and `workspace:inference` cover Messages and Models. "Claude Code and the Claude Agent SDK honor this same resolution order." | [WIF reference](https://platform.claude.com/docs/en/manage-claude/wif-reference) |
| Max ($100/month), Ultra ($200/month) and Team (up to $500 pooled) plans include monthly **API credits**, claimed by linking a Console organization; they cover the Claude API, Managed Agents, the Agent SDK and the playground, and **not** Claude Code or extra usage in the Claude apps. Free, Pro and Enterprise are not eligible. Credits expire each cycle with no rollover; each plan links one organization that the subscriber cannot change; "Credits don't change your usage limits in Claude or Claude Code." When exhausted, API requests stop. | [API credits for subscribers](https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers) |

**Secondary and dated.** The Register (2026-02-20) reported Anthropic's February 2026
wording change ("Using OAuth tokens obtained through Claude Free, Pro, or Max accounts in any
other product, tool, or service … is not permitted"), an Anthropic engineer's statement that
tools "spoofing the Claude Code harness" are prohibited, and OpenCode removing subscription
support. **The current legal page's wording is different and more detailed** (above), which
shows the text has moved at least once. Policy drift is a risk this PRD handles in §6.8 and
§13.

## 3. Problem

1. **The literal request is not permitted**, and without a written decision it will be
   re-requested, or implemented by accident through `ANTHROPIC_AUTH_TOKEN`.
2. **A signed-in user cannot start agenthicc.** A Console OAuth or federation credential
   works at the wire level but pre-flight blocks it and the message tells the user to find an
   API key.
3. **Subscribers do not know the supported route.** A Max or Ultra subscriber has API credits
   waiting and no guidance connecting them to agenthicc.
4. **`ANTHROPIC_AUTH_TOKEN` is accepted without comment**, and agenthicc cannot reliably tell a
   subscription token from a Console OAuth token (Anthropic documents the Console token's
   `sk-ant-oat01-` prefix and no distinguishing one for a subscription token, §15).
5. **Failure copy misdiagnoses credential problems** as a missing or rejected "API key", and
   a client-side profile error reaches the user as an unclassified exception.
6. **A named profile cannot be chosen from configuration**, so two organizations cannot be
   used side by side.
7. **The declared SDK floor is below the release that has the feature.**
8. **The model catalog cannot authenticate** with profile credentials.

## 4. Goals

1. agenthicc starts, runs and resumes with a Console OAuth profile or a federation credential
   and no API key, in the TUI, headless, detached workers and schedules.
2. Every place that asks "is there a credential?" answers from one function that understands
   keys, bearer tokens, profiles and federation.
3. A user can select a profile per provider profile in `agenthicc.toml`.
4. Credential problems are classified and explained accurately, with the action
   (`ant auth login`), and are never retried.
5. The documentation states plainly what a Claude subscription can and cannot do here, with
   the evidence and a last-verified date.
6. agenthicc never reads, stores or relays a claude.ai credential, and a test enforces it.
7. A subscription-token paste is made visible without pretending to detect it.

## 5. Non-goals

- **A claude.ai or "Sign in with Claude" login**, in any form (D-1).
- **Reading Claude Code's credentials**: `~/.claude/.credentials.json`, the macOS Keychain
  entry, `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CONFIG_DIR`.
- **Running the user's `claude` binary as a backend** (headless `claude -p`, or the Agent
  SDK). It would replace agenthicc's loop, tools and approvals, and the legal page makes
  running Claude Code inside another product conditional on the Commercial Terms.
- **Implementing the Console OAuth login inside agenthicc.** `ant auth login` is Anthropic's
  own flow and the SDK reads its output; agenthicc minting tokens would mean holding an
  OAuth client that belongs to Anthropic's CLI.
- **Storing any Anthropic credential.** The SDK owns the profile files; agenthicc opens only
  the non-secret `configs/` file and checks that a credentials file exists.
- **Bedrock, Vertex or Foundry** (a separate PRD; `litellm` may already cover some).
- **Claiming API credits** or any billing UI.
- **Detecting subscription tokens** (not possible reliably, §2.3).

## 6. Product contract

### 6.1 Options considered

| # | Option | Verdict |
|---|---|---|
| A | API key (`ANTHROPIC_API_KEY`) | Exists; unchanged |
| B | **Console OAuth profile** (`ant auth login`; `claude` Console sign-in) | **This PRD**: billed to the Console organization |
| C | **Workload Identity Federation** for unattended runs | **This PRD**: works through the same SDK path |
| D | Subscription OAuth token in `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN` | **Not supported**; notice only (§6.6) |
| E | Read `~/.claude/.credentials.json` or the Keychain | **Rejected**: "collect, store, or intermediate Claude.ai credentials" |
| F | agenthicc runs its own claude.ai OAuth login | **Rejected**: "offer Claude.ai login into their own applications" |
| G | Spawn the user's `claude` binary headless as the model | **Rejected for now**: replaces the agent loop; conditions in §2.3; revisit only with approval (§6.8) |
| H | Ask Anthropic for written approval ("Unless previously approved") | **Action item** for the maintainers, not engineering (§6.8) |

### 6.2 Credential state

One function, shared with PRD-268, replaces `credential_variable`:

```text
credential_state(config, provider, profile_name, env) -> CredentialState
  kind:   api_key | bearer_token | anthropic_profile | federation | keyless | missing
  source: a label that names where it came from, never the secret
  fix:    the one command or variable that resolves "missing"
```

`keyless` is explicit (`ollama`); an unknown provider is `missing`, never `keyless`. For
`anthropic` it mirrors the SDK's order (§2.2), evaluated from the configuration and the
environment, **never from secrets**:

1. a literal key or `SecretReference` in the provider profile or `[execution]` (existing
   rules), or a `profile` client option (§6.3) naming a profile whose files exist;
2. `ANTHROPIC_API_KEY`; then `ANTHROPIC_AUTH_TOKEN` (`bearer_token`);
3. `ANTHROPIC_PROFILE` naming a profile whose `configs/<name>.json` exists;
4. `ANTHROPIC_FEDERATION_RULE_ID` and `ANTHROPIC_ORGANIZATION_ID` and one of
   `ANTHROPIC_IDENTITY_TOKEN[_FILE]` set (`federation`);
5. the active profile (`<config dir>/active_config`, else `default`) whose
   `configs/<name>.json` exists.

The configuration directory is `$ANTHROPIC_CONFIG_DIR`, else `~/.config/anthropic` (Linux,
macOS), else `%APPDATA%\Anthropic`. Detection reads `configs/<name>.json` (non-secret) for
the authentication type, organization and workspace, and only tests that
`credentials/<name>.json` **exists**. It never opens it. Profile names are validated with the
SDK's own rule before touching the filesystem. An empty environment variable counts as unset.
The SDK does the same for `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN`
(`anthropic/_client.py:223-224`, `… or None`); for the profile and federation variables
Anthropic's WIF reference warns that an empty value can occupy a precedence slot, so the
documentation tells users to `unset` a variable rather than blank it (§15).

### 6.3 Choosing a profile

`profile` becomes an allowed `client_options` key (`config.py:350`, `:429`), valid only for
`provider = "anthropic"` and only as a name (a string passing the SDK rule):

```toml
[providers.work]
provider = "anthropic"
[providers.work.client_options]
profile = "work"
```

lauren-ai passes `client_options` straight into `AsyncAnthropic(**kwargs)`
(`lauren_ai/_transport/_anthropic.py:569`), and the SDK treats an explicit `profile=` as total (environment
credentials are then not consulted), which is the isolation a per-profile selection wants.
`--set providers.work.client_options.profile=work` works through the existing override path.

### 6.4 Status command

`agenthicc provider status [anthropic]` (the `provider` group is shared with PRD-268) prints
the credential kind and source, the profile name and authentication type
(`user_oauth` / `oidc_federation`), organization and workspace ids from the non-secret
config, the configuration directory, whether the credentials file exists, and
"Billing: your Claude Console organization (not your claude.ai plan)". No token, no expiry
(it would require opening the secret file). `/status` shows one line from the same data.

### 6.5 Failure classification and copy

A new `FailureKind.PROFILE_CREDENTIALS` is chosen when the exception **or any exception in its
`__cause__` chain** is an `AnthropicError` that is not an `APIError`, or a
`WorkloadIdentityError` (§2.2). Copy: "Anthropic profile `work` cannot
sign in: <the SDK's message, bounded to 200 characters>. Run `ant auth login`." Properties:

- Never retried (it carries no HTTP status, so both retry classifiers already skip it; a test
  pins that).
- `MISSING_CREDENTIALS` stops saying only "No API key" when a profile or federation is
  configured but unusable, and its fix lists the three ways to sign in.
- `REJECTED_CREDENTIALS` says "credential", not "API key", for a bearer or profile source.
- A 401 from the API with a profile source reuses `REJECTED_CREDENTIALS` and keeps
  PRD-198's existing handling (a 4xx, one of the five bounded recoveries).

### 6.6 The fence around subscription tokens

- When the active credential is `bearer_token` from `ANTHROPIC_AUTH_TOKEN` **and** no
  `base_url` is configured (traffic goes to Anthropic directly), agenthicc prints one notice
  per session: "`ANTHROPIC_AUTH_TOKEN` is for gateways and Claude Console credentials. A
  Claude subscription token (`claude setup-token`, `CLAUDE_CODE_OAUTH_TOKEN`) must not be
  used here: Anthropic does not permit it." It is **informational and never blocks**, because
  no documented property separates a Console OAuth token from a subscription token (§15);
  a block on the Console token's own prefix would break the supported case.
- agenthicc never reads `~/.claude/.credentials.json`, the macOS Keychain item Claude Code
  uses, `CLAUDE_CODE_OAUTH_TOKEN` or `CLAUDE_CONFIG_DIR`. A test scans the source tree for
  those strings outside this PRD's own fence code and fails on a new occurrence.
- `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_IDENTITY_TOKEN` stay scrubbed from child
  processes (`tools/exec/child.py:62`); a test pins both names.

### 6.7 What a subscriber should be told

The new guide section, `docs/reference/cli.md` and README carry a short decision tree, each
branch with the evidence link and the last-verified date:

- *I have an API key* → set it (unchanged).
- *I have a Claude Console account* → `ant auth login`, then `agenthicc provider status`.
- *I subscribe to Max, Ultra or Team* → link a Console organization to claim the monthly API
  credits, then sign in as above; credits cover the API and the Agent SDK, not Claude Code;
  Pro and Enterprise are not eligible; unused credits expire each cycle.
- *I run unattended* → Workload Identity Federation.
- *I want to use my claude.ai subscription directly* → **not supported by Anthropic for
  third-party tools**, with the quotation and the link; Claude Code itself remains the
  supported way to use a subscription.
- A warning that `claude` Console sign-in "signs you out of any claude.ai login stored on the
  machine"; prefer `ant auth login` to keep Claude Code's login intact.

### 6.8 The approval gate

No subscription-backed code path is specified or built unless **all** hold, and the PRD is
amended in the same change: (1) written approval from Anthropic naming agenthicc or this use
case ("Unless previously approved"); (2) the approval's scope, flow and any telemetry or
branding conditions recorded in §17; (3) the terms re-read and quoted with the date.
Contacting Anthropic's sales team is the route the legal page names. Until then H stays open
and nothing else changes.

### 6.9 Upstream (lauren-ai): no change required

lauren-ai is changeable (PRD-268 §6.10 adds a transport there), so the question is whether
Claude needs anything from it. It does not:

- lauren-ai omits `api_key` when it is `None` and passes `client_options` straight into
  `AsyncAnthropic(**kwargs)` (`lauren_ai/_transport/_anthropic.py:569-580`), so the SDK's own
  discovery, `profile=` and `credentials=` already work (§2.1, verified on the wire).
- Typed `LLMConfig.profile` or `credentials` fields would duplicate SDK arguments and move
  validation out of agenthicc's own `client_options` allow-list (§6.3). Rejected.
- lauren-ai's `anthropic>=0.35` floor stays: only agenthicc relies on profiles, so the `>=0.98`
  floor belongs in agenthicc (FR-8), not in a library that does not use them.
- An optional upstream docs note that a profile works without a key may be offered later; it
  is not part of this PRD.

## 7. Functional requirements

- **FR-1 — Credential-state seam.** §6.2. Replace `credential_variable`; update every
  caller (`runners/preflight.py`, `runners/model_switch.py:103`, `runners/model_catalog.py:276-295`,
  `failure_kinds.py`); no new module on the first-prompt path (§8, NFR-1). Introduced by
  whichever of PRD-268 and PRD-269 lands first, with this signature.
- **FR-2 — Profile selection.** §6.3, with validation and a test that `profile` is rejected
  for other providers.
- **FR-3 — Classification and copy.** §6.5, plus updated strings at `tui/workspace/notice.py:5`,
  `runners/agent_turn.py:1097` and `runners/headless.py:349` that offer `ant auth login` beside the key.
- **FR-4 — Status.** §6.4.
- **FR-5 — Fence.** §6.6, including the source-scan test.
- **FR-6 — Background parity.** `BackgroundSupervisor.preflight_launch`
  (`background/supervisor.py:511`) uses the seam, so a detached run, schedule or `agents
  resume` fails early with the right fix; an expired profile after a resume is
  `PROFILE_CREDENTIALS`, not a retry loop.
- **FR-7 — Model catalog.** With a profile or federation source the catalog does not send a
  key it does not have: it reports one note ("model list unavailable with profile
  credentials") and the built-in list is used. An SDK-backed list is a later enhancement
  (§15).
- **FR-8 — SDK floor.** `anthropic>=0.98,<1` in `pyproject.toml` and the lock, and a test
  that `anthropic.lib.credentials` imports.
- **FR-9 — Documentation.** §6.7, `llms-full.txt`, README, and a "policy last verified"
  line that a release checklist item re-checks.
- **FR-10 — Wire regression test.** A test that builds the transport against a fixture
  profile directory with an in-process HTTP transport and asserts the request carries a
  bearer token and `anthropic-beta: oauth-2025-04-20` (the probe in §2.1, made permanent).

## 8. Non-functional requirements

- **NFR-1 No startup cost.** Detection is plain `os`/`json`/`pathlib` inside
  `runners/preflight.py` (already loaded at first prompt); no SDK import, no network, no new
  module. `tui.first_prompt.modules`, `cli.help.modules` and `cli.agents_json.modules` stay
  where they are (zero-tolerance ratchets); the `provider` command registers through the
  manifest stub.
- **NFR-2 No secrets read.** Detection opens only `configs/*.json` and `active_config`; the
  credentials file is existence-checked. A test uses a credentials file that raises on read.
- **NFR-3 Bounded output.** Every message is one line plus one action; SDK text is truncated
  to 200 characters and has the home directory abbreviated.
- **NFR-4 Determinism.** `credential_state` is a pure function of the configuration, an
  environment mapping and a filesystem view, so it is testable without a real home.
- **NFR-5 Same answer everywhere.** Pre-flight, `/model`, `provider status`, the catalog and
  workers cannot disagree, because they call one function.

## 9. Decisions taken

- **D-1 — Do not build a subscription path.** Anthropic's current published terms forbid
  routing third-party requests through Free, Pro, Max or Ultra credentials and forbid
  collecting, storing or intermediating claude.ai credentials. Building around that (a
  `claude`-spoofing client, token reuse) is a breach and, per the legal page and press
  reports, one Anthropic enforces. The cost of this decision is that a Pro subscriber gets no
  plan value in agenthicc; the benefit is a feature that cannot be pulled out from under users.
- **D-2 — The SDK resolves credentials; agenthicc only describes them.** The SDK already
  implements the order, refresh, rotation and file handling, and Anthropic documents that its
  tools "honor this same resolution order". Re-implementing it would duplicate security
  logic and drift.
- **D-3 — `profile` as a client option, not a new config field.** It is exactly an SDK
  constructor argument, validated by the SDK, and costs one allow-list entry.
- **D-4 — The fence is a notice, not a block.** The supported Console OAuth token has a
  documented prefix and nothing documented distinguishes a subscription token (§15); a block
  on that prefix would break the supported case and a heuristic would give false assurance.
- **D-5 — Degrade the model catalog instead of re-implementing authentication for it.**
  The catalog is a convenience (PRD-266); a profile source costs one note.
- **D-6 — Floor `anthropic>=0.98,<1`.** The first release with the feature, within the
  project's existing `<1` cap.
- **D-7 — No `agenthicc` wrapper for `ant auth login`.** Anthropic's CLI is the documented,
  supported tool; shelling out to it would put agenthicc in the middle of a login it does not
  need to touch.
- **D-8 — No upstream change in lauren-ai.** Everything this PRD needs is already reachable
  through the SDK arguments lauren-ai passes through (§6.9); changing the library would add a
  release dependency for no capability.

## 10. Acceptance criteria

1. With a fixture `user_oauth` profile and no key, `check_credentials` returns no issue,
   `/model` lists `anthropic` as available, and a turn sends a request with a bearer token
   and `anthropic-beta: oauth-2025-04-20`.
2. The same with `ANTHROPIC_PROFILE=work` naming a non-default profile, and with the
   federation variables set.
3. With nothing configured, pre-flight still blocks and the fix mentions the key **and**
   `ant auth login`.
4. A configured-but-broken profile (missing config, invalid JSON, unreadable credentials)
   produces `PROFILE_CREDENTIALS` with a bounded, home-abbreviated message, and the provider
   sees no retry.
5. `[providers.work.client_options] profile = "work"` selects that profile and ignores
   environment credentials; the same key is rejected for `openai`.
6. `agenthicc provider status anthropic` shows kind, source, profile, authentication type,
   organization and workspace and the billing line, and no secret; it works with a
   credentials file that raises on read.
7. A detached run and a schedule without any credential fail at pre-flight with the fix.
8. `ANTHROPIC_AUTH_TOKEN` with no `base_url` prints the notice once per session; with a
   `base_url` it prints nothing; neither blocks.
9. A scan of `src/` finds no reference to `.credentials.json`, `CLAUDE_CODE_OAUTH_TOKEN`,
   `CLAUDE_CONFIG_DIR` or Claude Code's keychain service name outside the fence code.
10. The model catalog with a profile source reports its note and falls back to the built-in
    list without a request.
11. Startup module counts are unchanged (help, agents JSON, first prompt).
12. The docs contain the decision tree, the legal quotations, the credits facts and the
    last-verified date; the policy line is covered by the docs test.

## 11. Test plan

### Unit

- `credential_state` over a table: every provider; key, `SecretReference`, `api_key_env`;
  bearer; each of the five profile/federation steps; empty-string variables; a profile name
  that fails validation; Windows and `ANTHROPIC_CONFIG_DIR` directory resolution via an
  injected filesystem view.
- A credentials file whose `open()` raises, to prove it is never read.
- Failure classification for each SDK exception in §2.2, including that a plain `APIError`
  does **not** become `PROFILE_CREDENTIALS`.
- `client_options.profile` validation and the openai rejection.
- The fence notice conditions; the source-scan test; the scrub test.

### Integration

- The wire test of FR-10 with an in-process `httpx.MockTransport` and a fixture profile.
- Pre-flight, `/model`, `provider status` and a detached-launch refusal sharing one fixture.
- A refresh round trip against an in-process token endpoint using a `user_oauth` profile
  with a `client_id`, asserting the credentials file is rewritten atomically with `0600`.

### End to end

- A scripted TUI start with only a profile on disk: no pre-flight block, a mocked turn
  completes.

### Traceability

| FR | AC | Named tests (proposed) | File |
|---|---|---|---|
| FR-1 | 1, 2, 3, 6 | `test_prd269_credential_state_table`; `test_prd269_credentials_file_is_never_read` | `tests/unit/test_credential_state.py` |
| FR-2 | 5 | `test_prd269_profile_client_option_selects_profile_and_is_anthropic_only` | `tests/unit/test_config.py` |
| FR-3 | 4 | `test_prd269_client_side_credential_errors_are_classified_and_not_retried`; `test_prd269_wrapped_credential_errors_are_found_in_the_cause_chain` | `tests/unit/test_failure_kinds.py` |
| FR-4 | 6 | `test_prd269_provider_status_shows_source_and_no_secret` | `tests/unit/test_provider_status.py` |
| FR-5 | 8, 9 | `test_prd269_auth_token_notice_conditions`; `test_prd269_no_claude_code_credential_access_in_source` | `tests/unit/test_anthropic_fence.py` |
| FR-6 | 7 | `test_prd269_detached_launch_refuses_without_any_credential` | `tests/unit/test_launch_spec.py` |
| FR-7 | 10 | `test_prd269_catalog_degrades_for_profile_credentials` | `tests/unit/test_model_catalog.py` |
| FR-8 | 11 | `test_prd269_sdk_credentials_module_importable` | `tests/unit/test_dependencies.py` |
| FR-9 | 12 | `test_prd269_docs_state_the_policy_and_the_supported_route` | `tests/unit/test_docs_references.py` |
| FR-10 | 1 | `test_prd269_profile_credentials_reach_the_wire_as_bearer_with_oauth_beta` | `tests/integration/test_anthropic_profile_wire.py` |

## 12. Recommended implementation shape

Names are recommendations; §6 and §7 bind.

- `credential_state` and `CredentialState` live in `runners/preflight.py` (no new module).
- `cli/commands/provider.py` (shared with PRD-268) holds `provider status`.
- The failure kind and copy go in `runners/failure_kinds.py`; the classification beside the
  existing one in `runners/agent_turn.py`.
- Order of work: (1) the seam and its callers with no behaviour change for existing
  providers; (2) detection and the wire test; (3) `profile` option and classification;
  (4) status, strings, fence; (5) catalog degrade, floor, docs.

## 13. Rollout and compatibility

1. Existing configurations, keys and `ANTHROPIC_AUTH_TOKEN` setups behave as before; the only
   new output is the one-line notice (§6.6) and better failure text.
2. `ollama` remains keyless on purpose; every other provider without a credential remains
   blocking.
3. The floor change is the only dependency change and is within the existing cap.
4. **Policy drift.** The wording of Anthropic's page has already changed (§2.3). The docs
   record the verified date, the release checklist re-reads the page, and a change that
   permits more is handled through §6.8, never assumed.

## 14. Security and operational considerations

- **agenthicc never holds an Anthropic credential.** The SDK reads the profile in-process;
  agenthicc reads only the non-secret config file. That is also the compliance posture: it
  does not "collect, store, or intermediate" anything.
- **Profile files are reachable by agent shell commands** in the user's home. That is true of
  every credential file today (no home-directory sandbox was found, PRD-268 §2.1) and is not made
  worse; a path deny-list for the exec tool is the right fix and is a separate decision.
- **Federation tokens.** `ANTHROPIC_IDENTITY_TOKEN` matches the exec scrub pattern;
  `ANTHROPIC_IDENTITY_TOKEN_FILE` is a path and need not.
- **Messages from the SDK can contain file paths**; they are abbreviated and bounded.
- **No silent fallback.** An expired profile never causes a switch to another credential or
  provider (PRD-237 fallbacks must exclude it unless the user configured one).

## 15. Evidence and limitations

**Verified in this session.** The code citations in §2.1 (agenthicc at `8670579`); the SDK
facts in §2.2 by reading the installed 0.125.0 source and by execution (resolution to a
`CredentialsFile` provider; the captured request headers; the exception hierarchy; the
pre-flight result); every external fact in §2.3 by fetching Anthropic's pages on 2026-11-29;
the 0.98.0 introduction from the SDK's published CHANGELOG; and that a missing profile
reaches agenthicc from lauren-ai's `AnthropicTransport` as the SDK's own `AnthropicError`,
which both retry classifiers leave alone.

**Not verified.**

- **No real Anthropic account was used.** No `ant auth login`, no real refresh against
  Anthropic's token endpoint, no real `/v1/messages` call with a profile. The wire evidence is
  an in-process mock with a fixture profile.
- **Whether Anthropic regards a third-party tool using a user's own Console OAuth profile as
  permitted** is an interpretation: the restriction in the legal page targets claude.ai login
  and Free/Pro/Max/Ultra plan credentials, while the profile mechanism is Anthropic's own
  documented SDK feature billed to a Console organization. This is not legal advice; §6.8's
  approval route is the way to remove doubt.
- **Whether API credits apply to a given request** is decided by Anthropic's billing, not by
  agenthicc; the documentation describes the program as published.
- **Empty `ANTHROPIC_PROFILE` or federation variables.** The SDK treats an empty
  `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` as unset (read from its source), but the
  WIF reference warns that other credential variables set to an empty string "can occupy"
  their precedence slot, and this was not exercised. Detection treating empty as unset can
  disagree with the SDK in that corner; a test should pin the chosen behaviour and the docs
  say to `unset` rather than blank.
- **The SDK-backed model list** is deferred; whether `workspace:inference` tokens can list
  models was taken from the WIF reference, not exercised.
- **Token prefixes.** Anthropic documents that a minted Console/federation access token is
  "prefixed `sk-ant-oat01-…`" (WIF reference) and `ant auth status` shows the same shape for a
  `user_oauth` profile. I found no Anthropic page that states a different prefix for a
  `claude setup-token` subscription token, and reports that it is the same were not verified
  here. The design therefore does not depend on either answer: it never inspects a prefix.
- **Press reports** of enforcement timing beyond what The Register's article states were not
  relied on.

## 16. Cross-review record

- Each `file:line` in §2.1 was read in the tree on 2026-11-29.
- The §2.1 probes were run twice (once to show discovery, once with a captured request) and
  the output is quoted from those runs.
- The legal page was fetched in full and its quotations are verbatim; the Consumer Terms
  quotations are from the fetch's extraction of §2 and §3 and should be re-read against the
  live page at implementation time.
- The wording difference between the February 2026 report and the current page is recorded
  rather than reconciled.
- **Revision 2.** The failure classification now inspects the `__cause__` chain, because
  lauren-ai wraps SDK errors raised during a request; §6.9 and D-8 record why no lauren-ai
  change is needed.

## 17. Implementation record

*(Empty until each phase lands: deviations, the Anthropic approval status for §6.8, and the
date the policy was last re-verified.)*
