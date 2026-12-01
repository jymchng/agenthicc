# Use your ChatGPT subscription on a machine with no browser

> **Status: unofficial, and only partly verified.** This sign-in uses Codex's public
> client registration, which OpenAI has not offered to other programs, and it sends
> requests to the route Codex uses, not to OpenAI's documented public API. The sign-in and
> one streaming request were checked on a real account by the repository owner on
> 2026-12-01; the rest of the agent loop has been run only against a fake server. Read
> [what is unofficial and what is not verified](#what-is-unofficial-and-what-is-not-verified)
> before you rely on it.

This guide is for you if agenthicc runs somewhere with no web browser and you want it to use
your own ChatGPT plan instead of an API key: a VPS you reach over SSH, a container, a build
or CI box, a remote development machine. You sign in once with a short one-time code that you
type on a phone or laptop; the machine itself never opens a browser.

If you work on a computer with a browser, use the normal sign-in instead:
[Use your ChatGPT plan](chatgpt-plan.md).

## What you need

- A ChatGPT plan that includes Codex usage (the plan's own eligibility rules apply; if
  OpenAI says your plan is not eligible, agenthicc cannot change that).
- Your **own** account. Do not sign in with an account that is not yours.
- Any device with a browser and an internet connection, to type the code on (your phone is
  enough). It does not need to be on the same network as the machine you sign in on.
- agenthicc installed on the machine, and outbound HTTPS to `auth.openai.com` and
  `chatgpt.com`.

## Step by step

### 1. Start the sign-in on the machine

```bash
agenthicc provider login chatgpt --device-code
```

If you will want detached agents, schedules or `agenthicc --headless` to use your plan, add
`--allow-background` now (see [background use](#background-and-headless-use)). In a terminal the
command otherwise asks you (default: no); without a terminal the answer is no unless you pass
the flag.

The command asks OpenAI for a one-time code and prints something like:

```text
Sign in to ChatGPT from any device with a browser:
  1. Open https://auth.openai.com/codex/device
  2. Enter this one-time code: ABCD-1234   (expires in 15 minutes)
Continue only if you started this sign-in; if anyone else gave you the code, stop.
This sign-in uses Codex's public client registration, which OpenAI has not offered to other programs. ...
```

Then it waits. Leave it running.

### 2. Approve it on another device

On your phone or laptop, open the printed page (`https://auth.openai.com/codex/device`), sign
in to ChatGPT if it asks, type the code exactly as printed and approve.

- The code is good for **15 minutes**. If it runs out, the command stops with a message and
  stores nothing; run it again for a new code.
- **Only enter a code that you started.** If someone else sends you a code and asks you to
  enter it, they are asking you to sign their session in to your account. Stop.

### 3. What success looks like

When you approve, the waiting command finishes on its own:

```text
Signed in to ChatGPT as you@example.com (device code).
Background use: off.
Models on your plan:
  gpt-6.1-sol  (GPT-6.1 Sol)
  gpt-6.1-luna  (GPT-6.1 Luna)
Select it with /model, or in the configuration: [execution] provider = "chatgpt" and model = "<slug from the list above>".
```

(Your model names will differ: the list is your account's.) The command verifies the sign-in
token before it stores anything, and it never prints a token.

If the model list cannot be fetched you will see one line instead, for example
`Could not list your ChatGPT models (the endpoint refused the request (400)); run /model later to retry.`
That is not a failed sign-in. You can still name a model yourself, as the next step shows.

### 4. Choose the provider and a model

The command never writes your configuration. Put this in `agenthicc.toml` (the project's, or
`~/.agenthicc/agenthicc.toml` for every project):

```toml
[execution]
provider = "chatgpt"
model = "gpt-6.1-sol"     # a slug from your list; there is no default model
```

Or pick one inside the TUI with `/model` (`/model chatgpt` opens your account's list).

`chatgpt` has no default model because the list belongs to your account. If you do not set a
model, the first prompt stops and tells you to run `/model`.

You cannot set `base_url` or an `Authorization` header for this provider: agenthicc refuses
them instead of ignoring them, so your token can never be redirected to another host.

### 5. Run it

```bash
agenthicc                         # the terminal UI, over SSH
agenthicc --headless              # stdin to JSON lines, for scripts and pipes
```

A device-code account sends its requests to `https://chatgpt.com/backend-api/codex`, with
your token and the account id that Codex sends; a normal (browser) sign-in sends them to
`https://api.openai.com/v1`. You do not configure this: agenthicc picks the route from the kind
of sign-in.

## Check, refresh, sign in again, sign out

```bash
agenthicc provider status chatgpt
```

prints the state (`signed in`, `signed out`, `plan usage disabled` or
`reauthentication required`), the account, `Sign-in: device code (Codex's client registration; unofficial)`,
whether background use is allowed, and the link where you manage your usage
(`https://chatgpt.com/settings/usage`). It prints no token.

**Refresh happens by itself.** Access tokens are short-lived. agenthicc refreshes the token
shortly before it expires, under a lock so several agenthicc processes on the machine share one
refresh. You do nothing.

**When to sign in again.** Run `agenthicc provider login chatgpt --device-code` again when
agenthicc says your session expired or was disconnected, when `provider status` says
`reauthentication required`, or when you removed agenthicc's access in ChatGPT's settings. A
refresh token that OpenAI has expired or revoked cannot be revived.

**Sign out:**

```bash
agenthicc provider logout chatgpt
```

This asks OpenAI to revoke the refresh token, then clears your tokens on the machine whatever
the answer. If OpenAI did not confirm the revocation the command says so; then also disconnect
the app in ChatGPT under Settings, then Security and login.

## Background and headless use

OpenAI's terms need your express consent before an application uses your plan for background
work. The sign-in asks once (default: no). With `--allow-background` you say yes up front. Without
it, detached agents (`--detach`, `/background`), schedules, `/loop` and `agenthicc --headless` refuse
to run and name the command that grants it:

```bash
agenthicc provider login chatgpt --device-code --allow-background
```

Signing in again with the flag replaces the account and records the new answer. Foreground work
you drive yourself needs no consent.

## Where the credentials are stored

Under `~/.agenthicc/providers/chatgpt/` on the machine you signed in on:

| Path | Contents |
|---|---|
| `accounts/<client_id>.json` | The credential record (tokens), mode `0600`. For a device-code account `<client_id>` is Codex's client id. |
| `accounts/<client_id>.lock` | The lock that serializes a refresh |
| `active` | Which account agenthicc uses |
| `host.json` | One id per installation |

The directories are `0700`. **Copying this directory to another machine is not a supported way
to sign in.** Refresh tokens rotate: the first machine to refresh invalidates the copy on the
other, and one of the two ends up signed out. Sign in on each machine with its own code. A
refresh token on disk is a bearer credential for about 30 days, and any command you approve
can read it, so treat shell approvals on that machine accordingly.

## Troubleshooting

| What you see | What it means | What to do |
|---|---|---|
| `The device code expired before it was approved. Run the command again.` | Nobody approved within 15 minutes | Run the command again and approve promptly |
| The command keeps waiting after you approved | The page may have shown an error, or you typed the code wrongly | While waiting, `403` and `404` from OpenAI are normal ("not approved yet"). Wait for the 15 minutes to end, run it again, and type the code exactly |
| `Device-code sign-in is not enabled for this client (HTTP 404).` (code `device_not_enabled`) | OpenAI does not allow this sign-in right now | Nothing to fix locally. Use the browser sign-in on a machine that has one, or an API key |
| `Could not reach ChatGPT to sign in. Run the command again.` | No route to `auth.openai.com` | Check outbound HTTPS and any proxy, then run it again |
| `Could not list your ChatGPT models (...)` | The model list request failed; the sign-in is fine | Set `model = "<slug>"` in the configuration yourself, or run `/model` later. The list endpoint needs a client version that agenthicc guesses; this is a known unverified point |
| `Your ChatGPT plan usage limit was reached.` (`usage_limit_exceeded`) | Your plan's allowance is used up | Wait or manage usage at `https://chatgpt.com/settings/usage`. agenthicc never switches to another provider on its own |
| `Your ChatGPT session expired or was disconnected. Run: agenthicc provider login chatgpt --device-code` | The refresh token is no longer valid | Sign in again (step 1) |
| `This ChatGPT sign-in has no account id, so it cannot be used. Sign in again: ...` | The saved record lacks the account id the route needs | Sign in again |
| `This ChatGPT account is not eligible for plan usage in other apps.` | Your ChatGPT plan does not include it, or your region or workspace policy forbids it | Check the plan with OpenAI; use an API key meanwhile |
| `Background use of your ChatGPT plan is off` | You did not consent at sign-in | Sign in again with `--allow-background` |
| The provider stops working after a time | OpenAI changed or withdrew this unofficial route | See below; use the API-key provider |

## What is unofficial and what is not verified

**Unofficial.**

- The sign-in uses **Codex's public client registration** (client id
  `app_EMoamEEZ73f0CkXaXp7hrann`). OpenAI has not offered that client to other programs. It may
  stop working at any time, and your account stays subject to OpenAI's terms. Use only your own
  account. The repository owner chose this for machines with no browser; the normal
  browser sign-in uses OpenAI's published Sign in with ChatGPT and is the better choice when you
  have a browser.
- Requests go to `https://chatgpt.com/backend-api/codex`. That is the route Codex uses, **not**
  OpenAI's documented public API for third-party programs. The owner's live test found that the
  device-code token is refused by `api.openai.com/v1` (missing scopes) and accepted only here.
- The API-key provider (`OPENAI_API_KEY`) remains the supported route. Nothing switches between
  your plan and an API key for you.

**What was checked on a real account** (the owner's probe, 2026-12-01): the device-code
sign-in completes, and one small streaming request to `chatgpt.com/backend-api/codex/responses`
with the token, the account id and `originator: agenthicc` answered `200` and ended with
`response.completed`.

**What was exercised only against a fake server** (`tests/chatgpt_fake_server.py`, which encodes
what the probe and Codex's source say, not a recording): the full agent loop on this route
(several turns, tool calls and their results, compaction, subagents), the token refresh,
the model list request and its handling, and the rules that `max_output_tokens` and
`temperature` are never sent.

**Not verified at all:** what the codex model list answers (the probe's request failed for want of a
`client_version` parameter; agenthicc sends `1.0.0`, a guess, and reads the answer tolerantly);
whether this route accepts the exact request body agenthicc builds (the owner's probe sent a
hand-written message in Codex's typed form; agenthicc sends the plain `{role, content}` form and
`strict: false` tools, which the browser sign-in's route accepted); whether this route really rejects `max_output_tokens` (agenthicc never sends it, from Codex's
source and community reports); how long refresh tokens last on this client; and any behaviour
under long sessions. If something fails on your account, `/logs` has the diagnostics and the
request id; report it with the failure kind.
