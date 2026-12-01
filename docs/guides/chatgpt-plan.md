# Use your ChatGPT plan (PRD-268)

> **Status: supported, a preview on OpenAI's side.** `agenthicc provider login chatgpt`
> signs in with ChatGPT, and `chatgpt` is a model provider that runs turns, tools,
> subagents and compaction on your plan. The live Phase 0 probe (2026-11-30, recorded in
> PRD-268 section 17.5) proved the request shapes; the full agent loop has been exercised
> only against a fake server, so see [what is not verified](#what-is-not-verified).
> No browser on the machine? See
> [Use your ChatGPT subscription on a machine with no browser](chatgpt-headless-login.md).

agenthicc reaches OpenAI with an API key (`OPENAI_API_KEY`). OpenAI also offers
**Sign in with ChatGPT (SIWC) plan usage**: an open-source application runs a loopback
OAuth flow, then calls the public Responses API with your access token, and the usage is
charged to your ChatGPT plan (including its Codex allowance). agenthicc adds that as a
separate `chatgpt` provider. OpenAI marks the feature as a **preview**, gives no stability
commitment, and may **suspend** an integration; the API-key provider remains the supported
route and is always your explicit choice.

## Quick start

```bash
agenthicc provider login chatgpt         # browser sign-in, then your models are listed
agenthicc                                # then /model, and pick one of your models
```

`login` ends by printing the models your account lists (slug and display name) and the one
line that selects the provider. It never writes configuration. To select it permanently:

```toml
[execution]
provider = "chatgpt"
model = "gpt-6.1-sol"        # a slug from the list; there is no default model
```

`chatgpt` has no default model because the list belongs to your account. With no model set,
pre-flight stops the first prompt and says to run `/model`. `/model` lists the account's
models (fetched from your account's model list endpoint, `GET /v1/models` for a browser sign-in and
`GET https://chatgpt.com/backend-api/codex/models` for a device-code one, cached for 24 hours per account) with their display
names, context windows and supported reasoning levels; `/model chatgpt` opens that list.

## On a machine with no browser (a VPS)

OpenAI's Sign in with ChatGPT is a loopback flow, so `provider login chatgpt` needs a
browser that can reach `127.0.0.1` on the machine you sign in on. On a server, use
`--no-browser` (it prints the address and accepts the final callback address pasted back).

Codex has a **device-code** flow instead: you open a page on any device and type a short
code. agenthicc can run it:

```bash
agenthicc provider login chatgpt --device-code     # prints a page and a one-time code
```

Open the printed page (`https://auth.openai.com/codex/device`) on your phone or laptop,
enter the code (it expires after 15 minutes) and approve; the command waits, verifies the ID
token (signature, issuer, expiry and the audience, which is Codex's client id) and stores the
account. Run it only if you started it: if someone else gave you the code, stop.

**This is an unofficial use of Codex's client registration.** OpenAI's SIWC pages do not
offer a device flow and have not offered Codex's client id to other programs; PRD-268 D-1
ruled it out, and the repository owner overrode that for this flow only. OpenAI may refuse it
or stop it working, and your account stays subject to OpenAI's terms. Use your own account.

**It runs sessions, on Codex's route.** The token a device-code sign-in issues belongs to Codex's
client. The owner's live probe (2026-12-01) found that it is refused by `api.openai.com/v1` (missing
scopes `api.model.read` and `api.responses.write`) and accepted only by
`https://chatgpt.com/backend-api/codex`. So a device-code account sends its turns there, with your
token plus the `chatgpt-account-id` (from your ID token) and `originator: agenthicc` headers Codex
sends, and never sends `max_output_tokens` (Codex does not, and that backend is reported to reject it).
A browser sign-in is unchanged: `https://api.openai.com/v1`, the bearer alone. The choice is made from
the kind of sign-in; there is nothing to configure. The login ends by listing your models and the
line that selects the provider, exactly like the browser sign-in, and `provider status chatgpt` shows
the account as signed in.

The codex route is Codex's own, **not** OpenAI's documented public API for third parties, and only a
sign-in and one streaming request were seen working on a real account; see
[what is not verified](#what-is-not-verified). The full walk-through, with troubleshooting, is in
[Use your ChatGPT subscription on a machine with no browser](chatgpt-headless-login.md).

To re-check the route against your own account, run the probe from an agenthicc checkout; it uses the
product's own route constants, keeps its tokens in memory, sends one small request to each endpoint
and prints a redacted table of what OpenAI answered (it also asks for the codex model list):

```bash
uv run python scripts/chatgpt_device_probe.py
```

A device-code account lives beside any SIWC account in the same store (it is the record whose
client id is Codex's), and signing in with the loopback flow does not touch it. The most
recent sign-in, of either kind, is the active account.

## What agenthicc does not do

- It never reads the Codex CLI's `~/.codex/auth.json`. Apart from the opt-in
  `--device-code` sign-in above (and the probe), it never uses the Codex OAuth client, and it
  calls ChatGPT's `backend-api` only for a device-code account: a browser sign-in's requests go to
  `https://api.openai.com/v1`.
- It never switches silently between your plan and an API key, never rotates or pools
  accounts, and never falls back to another provider when the plan runs out. agenthicc has no
  provider fallback at all, so `chatgpt` can be neither a fallback source nor a target. When a
  limit is reached the turn stops and you may choose another provider with `/model` yourself.
- It never sends your plan token anywhere else: a `base_url` or an `Authorization` header in
  the configuration is refused for this provider rather than ignored.
- It never stores a token in `agenthicc.toml`, the conversation journal, the kernel event
  log, a cassette, `config show` or an export; JWT-shaped and bearer values are redacted
  wherever they appear.

## Commands

`provider` is a separate group; the top-level `login`, `logout` and `whoami` remain the
agenthicc.ai account commands.

```text
agenthicc provider login chatgpt [--no-browser] [--new-account] [--allow-background]
agenthicc provider login chatgpt --device-code [--allow-background]
agenthicc provider logout chatgpt [--all]
agenthicc provider status [PROVIDER]
```

- `login` runs the loopback PKCE flow with dynamic client registration (no secret, no
  form). It binds a listener on `127.0.0.1` (never `localhost`) before it opens the browser;
  the redirect is `http://127.0.0.1:<port>/auth/callback`. `--no-browser` prints the URL and
  also accepts the final callback address pasted back (an agenthicc addition that OpenAI's
  pages do not describe, and not yet tried on a real account). `--new-account` registers a
  new client instead of reauthorizing the saved one. The ID token is verified against
  OpenAI's published signing keys (PyJWT, installed with agenthicc); a token that does not verify fails closed. A sign-in that did
  not grant plan usage is reported and leaves plan usage off.
- `login --device-code` runs Codex's device-code flow described above. It cannot be combined
  with `--no-browser` or `--new-account`, ends by listing models and printing the select line like
  the loopback login, and records the background-use answer like it. Its refresh is
  Codex's: a JSON request to `https://auth.openai.com/oauth/token` with only the client id,
  `grant_type` and the refresh token (no `resource`), and an HTTP 401 from it, like
  `refresh_token_expired`, `refresh_token_reused` and `refresh_token_invalidated`, means
  signing in again.
- `logout` posts the refresh token to the revocation endpoint, retries with bounded
  backoff, then clears the access, refresh and ID tokens locally whatever the answer. The
  issued client id and the host id are kept. When OpenAI did not confirm the revocation
  the command says so and points you to ChatGPT, Settings, Security and login, where you
  can disconnect the app yourself.
- `status chatgpt` shows the state (`signed out`, `signed in`, `plan usage disabled`,
  `reauthentication required`), the account, whether it is a device-code sign-in, the
  background-use answer and `https://chatgpt.com/settings/usage`.

## In the session

- The status line shows **Using ChatGPT plan** beside the model, as OpenAI's UI guidance
  asks. `/status` shows the account, the issued client id's last characters, whether
  background use is allowed, and `Manage usage: https://chatgpt.com/settings/usage`.
- The first successful plan-enabled sign-in prints OpenAI's notice: "You're using your
  ChatGPT plan. Eligible usage in agenthicc uses your ChatGPT plan. Manage usage in your
  ChatGPT settings."
- `/model` shows `chatgpt` as unavailable, with the login command, while you are signed out.

### Reasoning effort

The plan route accepts `low`, `medium`, `high`, `xhigh` and (by its own error text) `max`,
and **refuses `none` and `minimal`**. agenthicc never coerces a rung it knows the route
refuses: `/effort none` and `/effort minimal` print the supported list and leave the value
in force unchanged; `/model` to `chatgpt` is refused while one of them is set; `--effort` or
`[execution] effort` with the provider is a blocking pre-flight finding; a detached launch
or resume with one is refused before a worker starts; and a subagent asked for one fails at
once with the same reason. `custom:<string>` is sent as written and the route decides.

### Sampling settings

The route rejects `temperature` (and OpenAI lists `top_p` and other fields as rejected), so
agenthicc never sends them; a configured `temperature` or `top_p` gets one non-blocking
pre-flight note. The output limit **is** sent (`max_output_tokens` was found accepted).
Reasoning items are not replayed and no `include` is requested: a tool result round-trips
without them.

### Errors

Each failure has one message and one action, is sent once, and is never retried unless it is
an infrastructure failure:

| What happened | agenthicc says | Retried |
|---|---|---|
| Not signed in, or plan usage off | Run `agenthicc provider login chatgpt` (or enable plan usage at sign-in) | No |
| `401`, `invalid_user`, a terminal refresh answer, a removed connection | Your session expired or the connection was removed; sign in again | No |
| `403` before a stream | Plan usage isn't permitted here (region or policy) | No |
| `user_not_eligible` | The account is not eligible for plan usage in other apps | No |
| `usage_limit_exceeded` (`429`) | Usage limit reached; Manage usage link; nothing was switched | No |
| `unsupported_capability`, or a `400` naming a parameter | Names the parameter; the request is not sent again | No |
| `usage_unavailable`, `user_unavailable`, `503`, a plain rate limit, a dropped connection | Overloaded or unreachable; credentials are kept | Yes, with the existing bounded backoff |
| `route_not_supported`, `chatpass_*` | A failure to report; log the request id | No |

PRD-198's extra retry budget for permanent `4xx` errors never applies to this provider.

## What is stored

Under `~/.agenthicc/providers/chatgpt/`, never under a workspace root (see
[storage](../reference/storage.md)):

| File | Contents |
|---|---|
| `host.json` | One `ext_agent_host_id` (`urn:uuid:...`) per installation |
| `accounts/<client_id>.json` | The credential record, mode `0600`, replaced atomically |
| `accounts/<client_id>.lock` | The inter-process lock that serializes a refresh |
| `active` | The issued client id this machine uses |

The directories are `0700`. On Windows the files inherit the profile's access controls.
No keyring is used. A refresh token on disk is a 30-day bearer credential, and a shell
command you approve can read it: treat approvals accordingly. A deny-list for credential
files in the exec tool is a separate decision (PRD-268 section 14).

## Refresh

Refresh tokens rotate on every refresh and agenthicc runs many processes against one
account (the TUI, detached workers, schedules, subagent pools). The session hands lauren-ai
`ChatGPTCredentials.access_token`, which lauren-ai asks for before **every** request, so a
token that rotates mid-session is always current. A token within five minutes of expiry
(and past `earliest_refresh_at`, an integer of epoch seconds) is refreshed under the
account's lock: the process that gets the lock re-reads the record first, so two processes
perform one refresh and the loser uses the winner's result. The new access, refresh and ID
tokens replace the old ones in one atomic write. If that write fails after a successful
rotation the error is shown, the process refuses to reuse the old refresh token, and you
sign in again. A terminal refresh answer (`invalid_grant`, `invalid_refresh_token`,
`token_expired`, `refresh_token_expired`, `refresh_token_invalidated`,
`refresh_token_reused`) clears the tokens and asks for a new sign-in; a network or `5xx`
failure keeps your credentials.

## Background use needs your consent

OpenAI's terms require express consent before an application uses your plan for background
work. `login` asks once whether agenthicc may do that; the default is **no**, and without a
terminal the answer is no unless you pass `--allow-background`. The answer is recorded in the
credential record, and these paths read it and refuse, with the command that grants it
(`agenthicc provider login chatgpt --allow-background`), when it is no:

- detached runs (`--detach`, `/background`, goal runs), `agents resume` and `agents retry`;
- schedules, when one is created for a `chatgpt` profile and when an occurrence is dispatched;
- `/loop`, when it is created and each time an iteration is dispatched;
- `--headless`, which is not the interactive session you are driving.

Foreground subagent pools are part of your own turn and need no consent.

## Local runtime only

OpenAI's terms require that requests come from your own runtime and that another person's
activity never triggers requests on your account. `agenthicc session serve` therefore refuses
a non-loopback `--host` while the active provider is `chatgpt`. No agenthicc code path
exposes the plan as a general-purpose API.

## Pre-flight

`runners.preflight.credential_state` knows `chatgpt`: it is never keyless and needs no
environment variable. It is usable only while signed in with plan usage enabled; signed
out, plan usage off and re-authentication required are each a blocking finding with the
login command as the fix. A missing model and an unsupported effort are blocking too.

## What is not verified

No real account was available to the implementer, so these are unproven on the wire (the
full list is PRD-268 section 17.7). For a **device-code** account only a sign-in and one small
streaming request were seen working (PRD-268 section 17.10); its model list shape and
`client_version` value, the refresh against the real endpoint and the whole agent loop on the codex
route are unverified. For every account: the **usage-limit body** (built from the documented code,
never observed), the `strict: false` field lauren-ai puts on each function tool, a tool
exchange as lauren-ai assembles it (the probe's was hand-built), `max_output_tokens` at
agenthicc's default size, the shape of each model's `supported_reasoning_levels`, the
`--no-browser` paste flow, and a long agent loop on the real route. If something fails on a
real account, `/logs` has the diagnostics and the request id; report it with the failure
kind.

## The live probe (Phase 0)

`scripts/chatgpt_plan_probe.py` is how the request shapes were measured. Its docstring says
exactly how to run it (`login`, `models`, `run --model SLUG --out report.json`), and PRD-268
section 17.5 holds the 2026-11-30 results. Run it again if OpenAI changes the route.
`providers/chatgpt/gate.PHASE_0_GATE_PASSED` is the one switch that closes `login` again.
