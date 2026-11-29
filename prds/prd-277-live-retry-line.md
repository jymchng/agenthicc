---
title: "PRD-277: Fold Provider Retries into One Live, Animated Line"
status: Proposed
version: 0.1.0
created: 2026-11-29
scope: "how the TUI shows provider and transport retries while they happen and after they end: one updating line per retry episode in place of one transcript row per attempt"
related_prds:
  - PRD-126 # Transport retry
  - PRD-182 # Provider step recovery
  - TUX-08 # Failure kinds and copy
  - TUX-10 # Live status and the retry notice
  - PRD-274 # Say why a workflow stopped
tags:
  - tui
  - retries
  - transcript
---

# PRD-277 — One live line for retries

## 1. The report

A turn that hit an OpenAI rate limit produced this in the transcript, repeated
ten times:

```
 ! Network issue · retry 7/10 in 76.8s
   Rate limit reached · HTTP 429
   You

 · ⟳ Provider step failed; retrying (1/10)…
 · ⟳ Provider step failed; retrying (2/10)…
   … eight more …
 · ⟳ Provider step failed; retrying (10/10)…
```

and then:

```
 ✗ Rate limited by openai; retried 10 times.
   Wait a moment, then send the message again.
```

That is roughly 24 lines per outer attempt including blank lines, about 240 for
the whole episode, to say one thing: "rate limited, still trying".

## 2. Why it looks like this

Two retry loops are nested, and each writes a permanent transcript row per
attempt.

| Loop | Owner | What it writes | Where |
|---|---|---|---|
| Inner: provider step retry | lauren-ai signals `AgentStepRetryScheduled` | A `system` event, "⟳ Provider step failed; retrying (k/N)…" | `runners/agent_turn.py`, the step-signal handler |
| Outer: transport retry with backoff | agenthicc | A `transport_retry` event, rendered as a three-line warning notice and a blank line | `AgentTurnRunner._emit_retry`; `_render_transport_retry` in `tui/workspace/appender.py` |

Ten outer attempts, each containing ten inner retries, is 110 events.

Four further defects are visible in the same paste:

| Defect | Evidence |
|---|---|
| A rate limit is headed "Network issue" | The renderer's default heading is the literal "Network issue"; the body then says "Rate limit reached · HTTP 429" |
| The detail line is a fragment | "You", evidently the first word of the provider's message, cut off |
| The final count is wrong by a factor of ten | "retried 10 times": only the outer counter (`_transport_retries`) feeds the final copy; about 100 provider calls were made |
| A live line already exists and does not replace the rows | `ConversationStore.retry` (a `RetryNotice`) drives "Retrying (2/5) in 8s" in the status line (TUX-10), and `begin_retry` sets it, but the permanent rows are still written beside it |

So the building block for a live line is already there. The transcript rows were
never removed when it was added.

## 3. Proposal

### 3.1 One retry episode, one line

A **retry episode** starts at the first failed attempt of a provider step and
ends when the step succeeds, fails for good, or is cancelled. While it lasts,
the transcript shows exactly one line, updated in place and animated:

```
 ⟳ Rate limited by openai (HTTP 429) · attempt 7 of 10 · next try in 1m 12s
```

- A spinner glyph animates while a request is in flight; a countdown ticks
  while waiting. Both use the frame scheduler the live region already has; no
  new timer thread.
- The inner loop is folded into the same line as a compact count:
  `· 4 quick retries` while they happen. It never produces rows of its own.
- The line lives in the live region above the composer, where the working
  indicator already is, so nothing scrolls while it updates.

### 3.2 One permanent row when the episode ends

| Outcome | Row left in the transcript |
|---|---|
| Recovered | `⟳ Rate limited by openai · recovered after 3 retries (2m 41s)` |
| Gave up | The existing failure block, with a correct count: "Rate limited by openai; gave up after 10 attempts over 17m 15s (100 requests)." and the existing advice line |
| Cancelled by the user | `⟳ Rate limited by openai · stopped by you after 4 retries` |

So an episode costs one line while live and one line after, instead of about
240.

### 3.3 Say what it is

The heading comes from the failure kind (`runners/failure_kinds.py`), which
already distinguishes a rate limit, a network error, a timeout, an overloaded
provider and a rejected request. "Network issue" is used only for a network
error.

The provider's message is shown whole or not at all: bounded to one line with an
ellipsis, never cut to a single word.

### 3.4 Details on demand

Every attempt is still recorded: the events keep being written to the session
log and the kernel event stream (`TransportRetryScheduled`,
`ProviderRecoveryRetryScheduled`), so debugging, the session export and the
agents hub lose nothing. What changes is rendering:

- The scroll buffer renders an episode as its summary row.
- Expanding the row (the existing details toggle, `/details`) lists each
  attempt with its time, status and delay.
- A replay of the session shows the summary row, not the animation.

### 3.5 Every surface that shows retries

| Surface | Change |
|---|---|
| Scroll buffer (`tui/workspace/appender.py`) | Summary row per episode; attempts on expansion |
| Live region (`tui/workspace/components.py`) | The one animated line, replacing today's short "Retrying (2/5) in 8s" |
| Agents hub detail and peek | The same summary row; a running session's row shows the live state |
| Fullscreen transcript view | The same summary row |
| Headless and background output | Unchanged: they emit the events as JSON and have no animation |
| Subagent workers | A worker's retries appear on its own panel row, not in the parent's transcript |

### 3.6 No colour, no animation, narrow terminals

- Without animation (a non-interactive terminal, reduced-motion setting): the
  line updates only when the attempt number changes; no spinner.
- Without Unicode: an ASCII marker.
- Narrow terminals drop fields from the right: the countdown stays, the provider
  name goes first.

## 4. What does not change

- Retry behaviour: how many attempts, the backoff, what is retryable.
- The events and their payloads.
- The final failure's advice text.

## 5. Acceptance criteria

1. The episode in section 1, replayed from its recorded events, renders as one
   summary row plus the failure block. No "Provider step failed" rows and no
   repeated notices.
2. While an episode is live, the transcript does not grow; one line updates.
3. A 429 is headed as a rate limit on every surface. "Network issue" appears
   only for a network error.
4. The final count states attempts and total requests, and both match the
   events.
5. No provider message is truncated to a fragment.
6. Expanding the summary row lists every attempt.
7. The session log, the kernel events and the session export contain every
   attempt, exactly as today.
8. With animation unavailable, the line still updates per attempt and stays one
   line.
9. Cancelling during a wait leaves the "stopped by you" row.
10. A subagent worker's retries do not add rows to the parent's transcript.

## 6. Decisions for the owner

| Decision | Options | Recommendation |
|---|---|---|
| Where the live line sits | Live region above the composer; or a transcript row rewritten in place | Live region. Rewriting scrollback is fragile across terminals |
| Keep a row for a retry that recovers at once? | Always; or only when the episode lasted more than a few seconds or more than one attempt | Only then. A single instant retry is noise |
| Show the inner quick-retry count? | Show; or hide entirely | Show as a small count; it explains why an attempt takes long |
| Apply the same folding to other repeated notices (for example compaction status)? | Now; or retries first | Retries first; the same component can be reused after |

## 7. Risks

| Risk | Mitigation |
|---|---|
| A long silent wait looks like a hang | The countdown and spinner move; the line names the wait |
| Losing per-attempt detail that helped debugging | Events unchanged; expansion and the session log keep every attempt |
| Old sessions replay with the old rows | Folding is done at render time from the events, so old logs fold too |
| Two episodes at once (main agent and a worker) | One line per owner; workers render on their panel row |

## 8. Not verified

- The numbers in section 1 are counted from the pasted transcript, which starts
  at attempt 7; "about 240 lines" assumes the first six attempts looked the same.
- Why the detail was cut to "You" was not traced; the cause is inferred from the
  text.
- That the inner retries are lauren-ai's and number ten per outer attempt is read
  from the signal handler and the paste, not from a run.
- No prototype was built, and nothing was measured for render cost.
