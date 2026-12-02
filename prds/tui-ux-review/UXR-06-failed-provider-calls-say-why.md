---
title: "UXR-06: A failed provider call says why, how long it will keep trying, and stops when trying cannot help"
status: Implemented
version: 1.1.0
date: 2026-11-30
scope: "what the operator sees while a provider request is failing and after it has failed for good: the live retry line, the retry budget and its wall-clock bound, the treatment of rejected credentials, and the one failure notice"
related_prds: [UXR-01, UXR-02, PRD-277, TUX-08, PRD-274, PRD-267]
tags: [tui, errors, retries, providers]
---

# UXR-06: A failed provider call says why, how long it will keep trying, and stops when trying cannot help

Priority P1. Evidence: 4 VERIFIED, 3 LEAD. Extends PRD-277 (live retry line) and
TUX-08 (failure kinds); it does not replace either.

## 1. Problem and evidence

Setup: scratch `HOME`, a scripted Anthropic-compatible server that answers a
chosen prompt with HTTP 500, 401 or 429, or a base URL on a closed port;
`agenthicc --mode safe`; 110x36 tmux pane; send one prompt.

### 1.1 A server error is "failed", with no cause and no end (VERIFIED)

```text
❯ <prompt>
⟳ Request to anthropic failed · 2 quick retries · next try in 1s        (t+5 s)
⟳ Request to anthropic failed · 5 quick retries · next try in 15s       (t+20 s)
⟳ Request to anthropic failed · 8 quick retries · next try in 2m 5s     (t+138 s)
```

The server returned `500 api_error`. The line says neither `500` nor `server
error`. It never says how many tries there will be, so a user cannot tell
whether this is the third of four or the eighth of unbounded. The delay grew to
2 m 5 s. Pressing Esc at 2 m 18 s printed
`Request to anthropic failed · stopped by you after 8 quick retries`.

`retry_heading` (`tui/retry_episode.py`) can name a cause and a status
(`Rate limited by anthropic (HTTP 429)`, `Request rejected by anthropic (HTTP
401)`); the generic branch `Request to {provider} failed` is what a "quick
retry" reaches. The word "quick" is also wrong for a wait of two minutes. Policy:
`transport_max_retries = 10` with doubling delay and
`transport_retry_max_total_s = 0.0` ("0 = no cap", `config.py:1146-1148`), so the
worst case is long and is never stated.

### 1.2 An unreachable server reads the same (VERIFIED)

With `ANTHROPIC_BASE_URL` pointing at a closed port, the line was the same
generic `Request to anthropic failed · 5 quick retries · next try in 14s`, then
`7 quick retries · next try in 50s`. A refused connection, a DNS failure and a
TLS failure are the commonest first-run problems (a mistyped base URL), and the
line names none of them nor the host the request went to. TUX-08 defines a
`network` kind (`Cannot reach api.anthropic.com.`); the live line does not use it.

### 1.3 A rejected key is retried five times (VERIFIED)

A 401 response produced
`Request rejected by anthropic (HTTP 401) · attempt 4 of 5 · next try in 6s`, and
gave up after `5 attempts (32s, 6 requests)`. The credential will not fix itself in
32 seconds; `irrecoverable_error_max_retries = 5` (`config.py:1175`) is the
policy. The operator watches a countdown for a state only they can change.

### 1.4 The same failure is printed twice (VERIFIED)

After the 401 the scrollback holds, one under the other:

```text
 ⟳ Request rejected by anthropic · gave up after 5 attempts (32s, 6 requests)
 ✗ anthropic rejected the API key; gave up after 5 attempts over 32s (6 requests).
   Check the key, or run /model to switch provider.
✾ Stopped after 32s
```

The retry summary row (PRD-277) and the failure notice (TUX-08) carry the same
numbers. The action does not say which key: the first-run notice for a missing
key names `ANTHROPIC_API_KEY`; this one does not name it, the profile or the
base URL.

### 1.5 The 429 wait is not shown against the provider's own number (LEAD)

A 429 carries `retry-after`. TUX-08 reads "Wait 40 s" from it for the final
failure. Confirm that the live line during the wait shows the provider's number
and not the local back-off: script a 429 with `retry-after: 3` and watch
`next try in N s` (the scripted server in this review answers 429 on request,
`FAIL429`; the run was not completed).

### 1.6 A mid-stream failure after partial text (LEAD)

If the connection drops after half an answer, what is shown, kept and retried
is determined by `_stream_with_retry` and the step-recovery path
(`runners/agent_turn.py:3609-3665`). Confirm with a server that drops the
stream after three deltas: the partial text must survive (UXR-03) and the
retry line must say `retrying from the last complete step`.

### 1.7 Changing the model or base URL while a retry waits (LEAD)

During the 2-minute wait the state segment reads `Retrying` and the hint row
reads `Esc pause · Ctrl+C cancel`. Nothing says that the operator can fix the
cause meanwhile. Confirm: run `/model` during a retry wait and see whether the
next try uses the new model, is refused, or is ignored until the turn ends.

## 2. Goals

1. Every retry line names the cause and, where it exists, the status.
2. The line states the bound: `attempt N of M` and, with a wall-clock cap, the
   latest give-up time.
3. A failure that only the operator can fix stops retrying early.
4. One failure, one notice, with the next step.

## 3. Non-goals

- Changing which errors are retryable at the transport layer (`runners/retry.py`)
  beyond the credential case below.
- Provider fallbacks or automatic model switching.

## 4. Product contract

Live line (one row, as PRD-277):

```text
⟳ Server error from anthropic (HTTP 500) · attempt 3 of 10 · next try in 4s · Esc stops
⟳ Cannot connect to 127.0.0.1:9 (connection refused) · attempt 5 of 10 · next try in 14s · Esc stops
```

The cause comes from the TUX-08 kind. The host is shown without user
information, path or query. `attempt N of M` is the turn-level counter; the
provider-step "quick retries" are shown as part of the same attempt (`2 quick
retries inside attempt 3`) and the word `quick` is dropped when the wait
exceeds 10 s.

A rejected credential (401, 403) is retried at most once (setting
`irrecoverable_error_max_retries` default `1`, still configurable), and the
final notice is the only failure row:

```text
 ✗ anthropic rejected the API key (ANTHROPIC_API_KEY, profile default).
   Set a valid key, or run /model to use another provider.
```

The retry summary row is folded into the notice for a failure that ends in
`give up`; it remains for a retry that recovered (PRD-277).

## 5. Functional requirements

- FR-1. `RetryEpisode` carries the failure kind and status for the
  provider-step retries too; the generic `Request to X failed` branch of
  `retry_heading` is reachable only for `internal`.
- FR-2. The live line's bound: `attempt N of M` from
  `transport_max_retries`; when `transport_retry_max_total_s > 0`, `gives up in
  Xm`.
- FR-3. `transport_retry_max_total_s` default becomes 600 (ten minutes) and the
  line says `gives up in 8m` once the cap is known. `0` still disables the cap
  and the line then says `no time limit`. (Owner decision, section 11.)
- FR-4. `irrecoverable_error_max_retries` default `1`; the key name and profile
  come from the provider configuration and appear in the notice (`failure_kinds`
  `action`).
- FR-5. The failure row replaces the summary row when a retry episode ends in a
  failure; `summary_text` is for recovered episodes only.
- FR-6. The live line shows `Esc stops` while retrying; the hint row from UXR-04
  says `Esc stop` (a retrying turn has nothing to pause).
- FR-7. The base URL host is redacted of credentials before display
  (`security.redact` or the existing `_provider_failure_metadata` path).

## 6. Non-functional requirements

- **First-prompt module budget.** `retry_episode.py` and `failure_kinds.py` are
  already loaded when the first turn fails, not at the first prompt; no new
  import on the first-prompt path (`tui.first_prompt.modules`, 400, tolerance 0).
- **Redaction.** No provider text, header or URL beyond scheme-less host is
  displayed or logged (TUX-08 §1.2 stays true).
- **Types.** No `Any`; the cause is the existing `RetryCause`.
- **Replay.** The retry and failure events replay as they are written; the new
  fields are optional and ignored by older readers.

## 7. Acceptance criteria

1. With a server that always returns 500 the first retry line contains
   `HTTP 500` and `attempt 1 of 10`.
2. With a closed port the line contains `connection refused` and the host.
3. With a server that always returns 401 the run ends after at most 2 requests
   (default) and the scrollback has one failure row naming the key variable.
4. After a retry that recovers, the summary row is present; after one that fails
   it is not.
5. With `transport_retry_max_total_s = 30` the line states `gives up in` and the
   turn ends at about 30 s.
6. Redaction: a base URL `http://user:secret@host:9/v1` never shows `secret`.

## 8. Test plan

- Unit: `retry_heading`/`retry_state_text` table for every cause (extends
  `tests/unit/test_retry_episode.py`); `failure_kinds` action text with and
  without a profile.
- Integration: `MockTransport` raising 500, `ConnectionError`, 401 through
  `run_with_transport_retry` with a fake clock; assert request count and rows.
- E2E: pyte harness; scripted server variant for the 3 steps in section 1 (the
  scripted server used in this review is a 40-line aiohttp script and can live
  under `tests/support/`).
- Config: validation tests for the new defaults (`tests/unit/test_config*.py`).

## 9. Rollout and compatibility

Two defaults change (`irrecoverable_error_max_retries`, `transport_retry_max_total_s`);
both are documented in `docs/guides/configuration.md` and in the release notes
since a user who relied on endless retries must set `0`. Existing logs replay
unchanged.

## 10. Files to change

`src/agenthicc/tui/retry_episode.py`, `runners/retry.py`,
`runners/agent_turn.py`, `runners/failure_kinds.py`, `config.py`,
`tui/workspace/running_rows.py`, `tui/workspace/appender.py`,
`docs/guides/tui.md` (Retries, Turn failures), `docs/guides/configuration.md`.

## 11. Decisions for the owner

Both decided by the owner (2026-12-02), as recommended:

1. **Decided: yes.** A ten-minute default wall-clock cap on retries
   (`transport_retry_max_total_s = 600`; `0` still means no cap).
2. **Decided: one retry.** Rejected credentials get one retry
   (`irrecoverable_error_max_retries = 1`), because a token refresh is the only
   recoverable case.

## 12. Traceability

PRD-277 (live retry line: this adds cause and bound), TUX-08 (failure kinds:
this routes them into the live line), PRD-274 (workflow attempt exhaustion, the
sibling case for phases). Neither PRD names the cause in the quick-retry line or
folds the summary row into the failure notice.

## 13. Implementation record

Implemented 2026-12-02. Where the code audit contradicted the text above, the
audit was followed; the deviations come first.

### Deviations from the text above

1. **The episode clock is the failure's, not the turn's.** The ten-minute cap is
   counted by `RetryWindow` from the episode's first failure (either loop) and
   closes when the provider answers, so a long answer before a later failure
   never uses it up. lauren-ai's own `transport_retry_max_total_s` is per step;
   the provider-step loop is now given only the time the episode has left.
2. **`attempt N of M` is the try that is running.** Provider-step retries after
   transport retry *k* belong to attempt *k + 1*, and the first request's quick
   retries are attempt 1. Quick retries are shown as `(K quick retries)` on the
   same line, not `K quick retries inside attempt N`.
3. **FR-1 reaches the quick retries through a probe, not the signal.** lauren-ai's
   step-retry signals carry only the exception type name, so `FailureProbe` wraps
   the transport and records the last request failure (status, host, network
   reason); `retry_heading` still names `Request to X failed` for a failure
   agenthicc could not classify, not only for `internal`.
4. **FR-5 is stricter than the text.** An episode that gave up leaves no row at all
   (`worth_a_row` is false), so the failure block is the only notice, and it
   states `gave up after N attempts over T (R requests)`. Recovered, ended and
   stopped-by-you episodes keep their row.
5. **FR-6.** The hint row was not changed; the live line itself says `Esc stops`
   (`Esc pause run` in a workflow run), and it is the first field a narrow
   terminal drops.
6. **New optional event fields.** Retry events also record `cause`, `host`,
   `network` (and `status_code` on the provider-step `system` event). A log
   written earlier lacks them and replays as before.
7. **Defaults.** Both section 11 decisions are in `config.py`. This is a breaking
   change for anyone who relied on retries that never stopped: set
   `transport_retry_max_total_s = 0`.

### LEAD items 1.5 to 1.7

- **1.5 (confirmed by test, not by a live run).** The outer loop read
  `retry_after` from the exception only. It now also reads the response's
  `Retry-After` header along the exception chain, and when the provider's number
  is at least the back-off the wait is exactly that number (no jitter), so
  `next try in 3s` shows the provider's `3`.
  `tests/unit/test_retry_causes_uxr06.py` covers it.
- **1.6 (read in code; wording not implemented).** A stream that drops after
  partial text keeps the text as an `assistant_partial` record and the next
  request restarts the step (`_record_partial_fragment`, UXR-03's streaming
  tests). The text `retrying from the last complete step` is not shown: no
  signal separates a request that failed before its first byte from one that
  failed in the stream, and the line says no more than it knows.
- **1.7 (confirmed in code).** `/model` typed during a retry wait is queued
  behind the turn; the next try uses the old model. The user guide now says so:
  press Esc, then `/model`.

### Tests

`tests/unit/test_retry_causes_uxr06.py` (every cause, the bound, degradation,
redaction, the probe, the window, the defaults) and
`tests/integration/test_retry_uxr06.py` (acceptance 1 to 6 through lauren-ai's
real Anthropic transport and a scripted loopback provider,
`tests/scripted_provider.py`).
